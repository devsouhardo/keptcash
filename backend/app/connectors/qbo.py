"""QuickBooks Online OAuth2 connector.

The connector owns the OAuth authorization-code exchange and central token
refresh.  Access and refresh credentials never leave this module in a response,
log message, or audit event; only their Fernet-encrypted blob is stored.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

import httpx
import psycopg
from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Query

from ..audit import audit
from ..auth import CurrentUser, current_user, require_role
from ..queue import enqueue
from ..tenancy import tenant_connection

QBO_AUTHORIZE_URL = "https://appcenter.intuit.com/connect/oauth2"
QBO_TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
QBO_SANDBOX_API_URL = "https://sandbox-quickbooks.api.intuit.com"
QBO_PRODUCTION_API_URL = "https://quickbooks.api.intuit.com"
QBO_SCOPE = "com.intuit.quickbooks.accounting"
OAUTH_STATE_TTL = timedelta(minutes=10)
TOKEN_EXPIRY_SKEW = timedelta(minutes=1)

# Tests replace this with httpx.MockTransport.  Keeping the transport seam here
# also means all production requests use one explicit, auditable HTTP path.
_http_transport: httpx.BaseTransport | None = None


class QBOConfigurationError(RuntimeError):
    """Raised when the connector has not been safely configured."""


class QBORequestError(RuntimeError):
    """Raised when Intuit rejects or cannot complete a token request."""


@dataclass(frozen=True)
class _OAuthState:
    tenant_id: UUID
    user_id: UUID
    created_at: datetime


_state_lock = threading.Lock()
_oauth_states: dict[str, _OAuthState] = {}


def _environment() -> str:
    environment = os.environ.get("QBO_ENVIRONMENT", "sandbox").strip().lower() or "sandbox"
    if environment not in {"sandbox", "production"}:
        raise QBOConfigurationError("QBO_ENVIRONMENT must be sandbox or production")
    if environment == "production" and os.environ.get("ALLOW_PRODUCTION_QBO") != "1":
        raise QBOConfigurationError("Production QuickBooks access is disabled")
    return environment


def _credentials() -> tuple[str, str]:
    # Validate the environment before reading or using credentials.  This keeps
    # an accidental production configuration fail-closed.
    _environment()
    client_id = os.environ.get("QBO_CLIENT_ID")
    client_secret = os.environ.get("QBO_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise QBOConfigurationError("QBO_CLIENT_ID and QBO_CLIENT_SECRET are required")
    return client_id, client_secret


def _redirect_uri() -> str:
    configured = os.environ.get("QBO_REDIRECT_URI")
    if configured:
        return configured
    api_url = os.environ.get("API_URL", "http://localhost:8000").rstrip("/")
    return f"{api_url}/integrations/qbo/callback"


def _encryption() -> Fernet:
    key = os.environ.get("APP_ENCRYPTION_KEY")
    if not key:
        raise QBOConfigurationError("APP_ENCRYPTION_KEY is required")
    try:
        return Fernet(key.encode())
    except (TypeError, ValueError) as exc:
        raise QBOConfigurationError("APP_ENCRYPTION_KEY is not a valid Fernet key") from exc


def _remember_state(tenant_id: UUID, user_id: UUID) -> str:
    now = datetime.now(UTC)
    state = secrets.token_urlsafe(32)
    with _state_lock:
        expired = [
            key
            for key, value in _oauth_states.items()
            if now - value.created_at > OAUTH_STATE_TTL
        ]
        for key in expired:
            del _oauth_states[key]
        _oauth_states[state] = _OAuthState(tenant_id, user_id, now)
    return state


def _take_state(state: str) -> _OAuthState | None:
    now = datetime.now(UTC)
    with _state_lock:
        saved = _oauth_states.pop(state, None)
    if saved is None or now - saved.created_at > OAUTH_STATE_TTL:
        return None
    return saved


def _token_response(response: httpx.Response, operation: str) -> dict[str, Any]:
    try:
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise QBORequestError(f"QBO token {operation} failed") from exc
    if not isinstance(payload, dict):
        raise QBORequestError(f"QBO token {operation} returned invalid data")
    access_token = payload.get("access_token")
    refresh_token = payload.get("refresh_token")
    if not isinstance(access_token, str) or not access_token:
        raise QBORequestError(f"QBO token {operation} omitted access_token")
    if refresh_token is not None and (
        not isinstance(refresh_token, str) or not refresh_token
    ):
        raise QBORequestError(f"QBO token {operation} returned invalid refresh_token")
    return payload


def _request_tokens(data: Mapping[str, str], operation: str) -> dict[str, Any]:
    client_id, client_secret = _credentials()
    try:
        with httpx.Client(transport=_http_transport, timeout=10.0) as client:
            response = client.post(
                QBO_TOKEN_URL,
                data=data,
                auth=(client_id, client_secret),
                headers={"Accept": "application/json"},
            )
    except httpx.HTTPError as exc:
        raise QBORequestError(f"QBO token {operation} request failed") from exc
    return _token_response(response, operation)


def _seconds(value: object, default: int) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, str):
        try:
            return max(0, int(value))
        except ValueError:
            return default
    return default


def _token_expiry(payload: Mapping[str, Any], now: datetime) -> str:
    expires_in = _seconds(payload.get("expires_in"), 3600)
    return (now + timedelta(seconds=expires_in)).isoformat()


def _encrypted_tokens(payload: Mapping[str, Any], *, realm_id: str | None = None) -> bytes:
    refresh_token = payload.get("refresh_token")
    if not isinstance(refresh_token, str) or not refresh_token:
        raise QBORequestError("QBO token response omitted refresh_token")
    now = datetime.now(UTC)
    tokens: dict[str, Any] = {
        "access_token": payload["access_token"],
        "refresh_token": refresh_token,
        "token_type": payload.get("token_type", "bearer"),
        "expires_at": _token_expiry(payload, now),
        "refresh_token_expires_at": (
            now
            + timedelta(seconds=_seconds(payload.get("x_refresh_token_expires_in"), 86400))
        ).isoformat(),
    }
    if realm_id:
        tokens["realm_id"] = realm_id
    return _encryption().encrypt(json.dumps(tokens, separators=(",", ":")).encode())


def _decrypt_tokens(blob: bytes) -> dict[str, Any]:
    try:
        decoded = _encryption().decrypt(blob)
        payload = json.loads(decoded)
    except (InvalidToken, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise QBORequestError("Stored QBO credentials could not be decrypted") from exc
    if not isinstance(payload, dict):
        raise QBORequestError("Stored QBO credentials are invalid")
    access_token = payload.get("access_token")
    refresh_token = payload.get("refresh_token")
    if not isinstance(access_token, str) or not isinstance(refresh_token, str):
        raise QBORequestError("Stored QBO credentials are incomplete")
    return payload


def _access_token_expired(payload: Mapping[str, Any]) -> bool:
    value = payload.get("expires_at")
    if not isinstance(value, str):
        return True
    try:
        expires_at = datetime.fromisoformat(value)
    except ValueError:
        return True
    if expires_at.tzinfo is None:
        return True
    return expires_at <= datetime.now(UTC) + TOKEN_EXPIRY_SKEW


def _refresh_payload(old: Mapping[str, Any]) -> dict[str, Any]:
    payload = _request_tokens(
        {"grant_type": "refresh_token", "refresh_token": old["refresh_token"]},
        "refresh",
    )
    # Intuit rotates refresh tokens, but preserving the old value protects a
    # valid session if an otherwise successful response omits the optional field.
    if not payload.get("refresh_token"):
        payload = {**payload, "refresh_token": old["refresh_token"]}
    return payload


router = APIRouter()


@router.post("/integrations/qbo/connect")
def connect_qbo(user: CurrentUser = Depends(require_role("admin"))) -> dict[str, str]:  # noqa: B008
    """Start the QBO authorization-code flow for the current tenant."""

    try:
        client_id, _ = _credentials()
    except QBOConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    state = _remember_state(user.tenant_id, user.id)
    authorize_url = QBO_AUTHORIZE_URL + "?" + urlencode(
        {
            "client_id": client_id,
            "response_type": "code",
            "scope": QBO_SCOPE,
            "redirect_uri": _redirect_uri(),
            "state": state,
        }
    )
    return {"authorize_url": authorize_url, "state": state}


@router.get("/integrations/qbo/callback")
def qbo_callback(
    code: str | None = None,
    state: str | None = None,
    realm_id: str | None = Query(default=None, alias="realmId"),
    error: str | None = None,
) -> dict[str, str]:
    """Complete QBO OAuth and persist the encrypted token set."""

    if error or not code or not state:
        raise HTTPException(status_code=400, detail="Invalid QBO OAuth callback")
    saved_state = _take_state(state)
    if saved_state is None:
        raise HTTPException(status_code=400, detail="Invalid or expired QBO OAuth state")

    try:
        payload = _request_tokens(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": _redirect_uri(),
            },
            "exchange",
        )
        encrypted = _encrypted_tokens(payload, realm_id=realm_id)
    except (QBOConfigurationError, QBORequestError) as exc:
        status_code = 503 if isinstance(exc, QBOConfigurationError) else 502
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc

    try:
        with tenant_connection(saved_state.tenant_id) as conn:
            previous = conn.execute(
                """
                select id, status
                from integrations
                where tenant_id = %s and provider = 'qbo'
                for update
                """,
                (saved_state.tenant_id,),
            ).fetchone()
            integration_id = conn.execute(
                """
                insert into integrations (tenant_id, provider, oauth_tokens, status)
                values (%s, 'qbo', %s, 'connected')
                on conflict (tenant_id, provider) do update
                  set oauth_tokens = excluded.oauth_tokens, status = 'connected'
                returning id
                """,
                (saved_state.tenant_id, encrypted),
            ).fetchone()[0]
            before = {"provider": "qbo", "status": previous[1]} if previous else None
            audit(
                conn,
                "user",
                saved_state.user_id,
                "qbo_connected",
                "integration",
                integration_id,
                before=before,
                after={"provider": "qbo", "status": "connected"},
            )
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail="Unable to save QBO connection") from exc

    return {"provider": "qbo", "status": "connected"}


@router.post("/integrations/qbo/sync", status_code=202)
def trigger_qbo_sync(
    user: CurrentUser = Depends(require_role("manager")),  # noqa: B008
) -> dict[str, str]:
    """Enqueue an immediate QBO sync for the caller's tenant (manager+)."""

    with tenant_connection(user.tenant_id) as conn:
        connected = conn.execute(
            """
            select 1
            from integrations
            where tenant_id = %s and provider = 'qbo' and status = 'connected'
            limit 1
            """,
            (user.tenant_id,),
        ).fetchone()
        if connected is None:
            raise HTTPException(status_code=409, detail="QuickBooks is not connected")
        enqueue(conn, "qbo_sync", {}, user.tenant_id)
    return {"status": "queued"}


@router.get("/integrations")
def list_integrations(
    user: CurrentUser = Depends(current_user),  # noqa: B008
) -> dict[str, list[dict[str, object]]]:
    """Return connection state and sync health without exposing credentials."""

    with tenant_connection(user.tenant_id) as conn:
        rows = conn.execute(
            """
            select provider, status, last_sync_at, sync_health
            from integrations
            where tenant_id = %s
            order by provider
            """,
            (user.tenant_id,),
        ).fetchall()
    items: list[dict[str, object]] = []
    for provider, status, last_sync_at, sync_health in rows:
        items.append(
            {
                "provider": provider,
                "status": status,
                "last_sync_at": last_sync_at.isoformat() if last_sync_at else None,
                "sync_health": sync_health,
            }
        )
    return {"items": items}


def qbo_access_token(tenant_id: UUID | str) -> str:
    """Return a valid tenant's access token, refreshing it centrally if needed."""

    with tenant_connection(tenant_id) as conn:
        row = conn.execute(
            """
            select id, oauth_tokens, status
            from integrations
            where tenant_id = %s and provider = 'qbo'
            for update
            """,
            (tenant_id,),
        ).fetchone()
        if row is None:
            raise QBORequestError("QBO is not connected")
        integration_id, encrypted, status = row
        if status != "connected":
            raise QBORequestError("QBO connection is not active")
        tokens = _decrypt_tokens(encrypted)
        if not _access_token_expired(tokens):
            return tokens["access_token"]

        refreshed = _refresh_payload(tokens)
        refreshed_blob = _encrypted_tokens(
            refreshed,
            realm_id=tokens.get("realm_id"),
        )
        conn.execute(
            """
            update integrations
            set oauth_tokens = %s, status = 'connected'
            where tenant_id = %s and id = %s and provider = 'qbo'
            """,
            (refreshed_blob, tenant_id, integration_id),
        )
        audit(
            conn,
            "system",
            None,
            "qbo_token_refreshed",
            "integration",
            integration_id,
            before={"provider": "qbo", "status": status},
            after={"provider": "qbo", "status": "connected"},
        )
        return refreshed["access_token"]


def qbo_api_base_url() -> str:
    """Return the guarded API base URL for future QBO data operations."""

    return QBO_PRODUCTION_API_URL if _environment() == "production" else QBO_SANDBOX_API_URL
