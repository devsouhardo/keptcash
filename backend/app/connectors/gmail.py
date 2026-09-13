"""Gmail OAuth2 connector.

Collection email sends from the tenant's own mailbox (planning pack §2.2), so
the tenant grants us a scoped, offline-capable token set for it.  This module
owns the authorization-code exchange and central refresh; the Fernet, state and
expiry plumbing is shared with the QuickBooks connector via `oauth.py`.

Scope discipline: exactly three scopes, never `mail.google.com`.  If the tenant
returns a narrower grant than we asked for, the integration is stored as
`error` with a message naming what is missing, rather than silently pretending
to be connected and failing later at send time.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

import httpx
import psycopg
from fastapi import APIRouter, Depends, HTTPException
from psycopg.types.json import Jsonb

from ..audit import audit
from ..auth import CurrentUser, require_role
from ..notifications import notify
from ..tenancy import tenant_connection
from .oauth import (
    OAuthConfigurationError,
    OAuthRequestError,
    OAuthStateStore,
    access_token_expired,
    decrypt_tokens,
    encrypt_tokens,
    expires_at,
)

GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"

# The only three scopes this product may request (issue #9).  readonly reads
# reply threads, send delivers approved drafts, modify labels a thread as
# handled.  Broadening this tuple is a policy change, not an implementation
# detail.
GMAIL_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.modify",
)

PROVIDER = "gmail"

# Tests replace this with httpx.MockTransport; it also keeps every production
# request on one explicit, auditable HTTP path.
_http_transport: httpx.BaseTransport | None = None

_states = OAuthStateStore()


class GmailConfigurationError(OAuthConfigurationError):
    """Raised when the Gmail connector has not been safely configured."""


class GmailRequestError(OAuthRequestError):
    """Raised when Google rejects or cannot complete a token request."""


def _credentials() -> tuple[str, str]:
    client_id = os.environ.get("GOOGLE_CLIENT_ID")
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise GmailConfigurationError(
            "GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are required"
        )
    return client_id, client_secret


def _redirect_uri() -> str:
    configured = os.environ.get("GMAIL_REDIRECT_URI")
    if configured:
        return configured
    api_url = os.environ.get("API_URL", "http://localhost:8000").rstrip("/")
    return f"{api_url}/integrations/gmail/callback"


def _token_response(response: httpx.Response, operation: str) -> dict[str, Any]:
    try:
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise GmailRequestError(f"Gmail token {operation} failed") from exc
    if not isinstance(payload, dict):
        raise GmailRequestError(f"Gmail token {operation} returned invalid data")
    access_token = payload.get("access_token")
    if not isinstance(access_token, str) or not access_token:
        raise GmailRequestError(f"Gmail token {operation} omitted access_token")
    return payload


def _request_tokens(data: Mapping[str, str], operation: str) -> dict[str, Any]:
    """Post to Google's token endpoint.

    Google takes the client credentials as form fields rather than basic auth,
    which is where this differs from Intuit.
    """

    client_id, client_secret = _credentials()
    body = {**data, "client_id": client_id, "client_secret": client_secret}
    try:
        with httpx.Client(transport=_http_transport, timeout=10.0) as client:
            response = client.post(
                GOOGLE_TOKEN_URL, data=body, headers={"Accept": "application/json"}
            )
    except httpx.HTTPError as exc:
        raise GmailRequestError(f"Gmail token {operation} request failed") from exc
    return _token_response(response, operation)


def _granted_scopes(payload: Mapping[str, Any]) -> set[str]:
    """Scopes Google actually granted, which can be narrower than requested."""

    scope = payload.get("scope")
    if not isinstance(scope, str):
        return set()
    return {part for part in scope.split(" ") if part}


def missing_scopes(payload: Mapping[str, Any]) -> list[str]:
    """Required scopes absent from the grant, in the order we request them."""

    granted = _granted_scopes(payload)
    return [scope for scope in GMAIL_SCOPES if scope not in granted]


def _tokens_to_store(
    payload: Mapping[str, Any], *, previous: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Build the token set to encrypt.

    Google only returns `refresh_token` on the first consent, so a refresh
    response must inherit the stored one or the connection would become
    single-use.
    """

    refresh_token = payload.get("refresh_token")
    if not isinstance(refresh_token, str) or not refresh_token:
        refresh_token = (previous or {}).get("refresh_token")
    if not isinstance(refresh_token, str) or not refresh_token:
        raise GmailRequestError(
            "Gmail token response omitted refresh_token; reconnect with offline access"
        )
    now = datetime.now(UTC)
    return {
        "access_token": payload["access_token"],
        "refresh_token": refresh_token,
        "token_type": payload.get("token_type", "Bearer"),
        "expires_at": expires_at(payload, now),
        "scope": payload.get("scope", (previous or {}).get("scope", "")),
    }


def _save(
    tenant_id: UUID,
    user_id: UUID,
    encrypted: bytes,
    *,
    status: str,
    error: str | None,
) -> None:
    """Persist the integration row and audit the change in one transaction."""

    health: dict[str, Any] = {
        "last_connect_at": datetime.now(UTC).isoformat(),
        "last_error": error,
    }
    try:
        with tenant_connection(tenant_id) as conn:
            previous = conn.execute(
                "select id, status from integrations "
                "where tenant_id = %s and provider = 'gmail' for update",
                (tenant_id,),
            ).fetchone()
            integration_id = conn.execute(
                """
                insert into integrations (tenant_id, provider, oauth_tokens, status, sync_health)
                values (%s, 'gmail', %s, %s, %s::jsonb)
                on conflict (tenant_id, provider) do update
                  set oauth_tokens = excluded.oauth_tokens,
                      status = excluded.status,
                      sync_health = coalesce(integrations.sync_health, '{}'::jsonb)
                                    || excluded.sync_health
                returning id
                """,
                (tenant_id, encrypted, status, Jsonb(health)),
            ).fetchone()[0]
            audit(
                conn,
                "user",
                user_id,
                "gmail_connected",
                "integration",
                integration_id,
                before={"provider": "gmail", "status": previous[1]} if previous else None,
                after={"provider": "gmail", "status": status},
            )
    except psycopg.Error as exc:
        raise HTTPException(
            status_code=503, detail="Unable to save Gmail connection"
        ) from exc


router = APIRouter()


@router.post("/integrations/gmail/connect")
def connect_gmail(
    user: CurrentUser = Depends(require_role("admin")),  # noqa: B008
) -> dict[str, str]:
    """Start the Gmail authorization-code flow for the current tenant."""

    try:
        client_id, _ = _credentials()
    except OAuthConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    state = _states.remember(user.tenant_id, user.id)
    authorize_url = GOOGLE_AUTHORIZE_URL + "?" + urlencode(
        {
            "client_id": client_id,
            "response_type": "code",
            "scope": " ".join(GMAIL_SCOPES),
            "redirect_uri": _redirect_uri(),
            "state": state,
            # offline yields a refresh token; consent forces Google to reissue
            # one even when the tenant has approved this app before.
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "false",
        }
    )
    return {"authorize_url": authorize_url, "state": state}


@router.get("/integrations/gmail/callback")
def gmail_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    """Complete Gmail OAuth and persist the encrypted token set.

    A grant narrower than the three required scopes is stored as `status =
    'error'` rather than raising: the tenant did consent, the credential is
    real, and the sync-health screen (#14) needs the row to explain what to fix.
    The response says so explicitly so the caller is never misled.
    """

    if error or not code or not state:
        raise HTTPException(status_code=400, detail="Invalid Gmail OAuth callback")
    saved_state = _states.take(state)
    if saved_state is None:
        raise HTTPException(status_code=400, detail="Invalid or expired Gmail OAuth state")

    try:
        payload = _request_tokens(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": _redirect_uri(),
            },
            "exchange",
        )
        tokens = _tokens_to_store(payload)
        encrypted = encrypt_tokens(tokens)
    except OAuthConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except OAuthRequestError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    absent = missing_scopes(payload)
    if absent:
        message = (
            "Gmail grant is missing required scope(s): "
            + ", ".join(absent)
            + ". Reconnect and approve every requested permission."
        )
        _save(
            saved_state.tenant_id,
            saved_state.user_id,
            encrypted,
            status="error",
            error=message,
        )
        return {
            "provider": PROVIDER,
            "status": "error",
            "missing_scopes": absent,
            "detail": message,
        }

    _save(
        saved_state.tenant_id,
        saved_state.user_id,
        encrypted,
        status="connected",
        error=None,
    )
    return {"provider": PROVIDER, "status": "connected"}


def _mark_refresh_failed(
    tenant_id: UUID | str, integration_id: object, previous_status: str, message: str
) -> None:
    """Record a broken grant so the sync-health screen (#14) stops saying OK.

    Deliberately its own transaction: the caller's `for update` lock on this row
    is released before we get here, and a failed refresh must be persisted even
    though the caller goes on to raise.
    """

    with tenant_connection(tenant_id) as conn:
        conn.execute(
            """
            update integrations
            set status = 'error',
                sync_health = coalesce(sync_health, '{}'::jsonb) || %s::jsonb
            where tenant_id = %s and id = %s and provider = 'gmail'
            """,
            (
                Jsonb({"last_error": message, "last_error_at": datetime.now(UTC).isoformat()}),
                tenant_id,
                integration_id,
            ),
        )
        audit(
            conn,
            "system",
            None,
            "gmail_token_refresh_failed",
            "integration",
            integration_id,
            before={"provider": "gmail", "status": previous_status},
            after={"provider": "gmail", "status": "error"},
        )
        notify(conn, tenant_id, "sync_error", {"provider": "gmail", "message": message})


def gmail_access_token(tenant_id: UUID | str) -> str:
    """Return the tenant's valid Gmail access token, refreshing when stale.

    A refresh that Google rejects — a revoked grant, or the 7-day expiry that
    Testing-mode consent screens impose — flips the integration to `error`
    rather than leaving a dead connection reporting itself as healthy.
    """

    failure: str | None = None
    integration_id: object = None
    previous_status = ""

    with tenant_connection(tenant_id) as conn:
        row = conn.execute(
            """
            select id, oauth_tokens, status
            from integrations
            where tenant_id = %s and provider = 'gmail'
            for update
            """,
            (tenant_id,),
        ).fetchone()
        if row is None:
            raise GmailRequestError("Gmail is not connected")
        integration_id, encrypted, previous_status = row
        if previous_status != "connected":
            raise GmailRequestError("Gmail connection is not active")

        tokens = decrypt_tokens(bytes(encrypted), PROVIDER)
        if not access_token_expired(tokens):
            return tokens["access_token"]

        try:
            refreshed = _request_tokens(
                {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]},
                "refresh",
            )
            updated = _tokens_to_store(refreshed, previous=tokens)
        except OAuthRequestError as exc:
            # Captured, not raised here: raising inside the transaction would
            # roll back and the row would keep claiming to be connected.
            failure = str(exc)
        else:
            conn.execute(
                """
                update integrations
                set oauth_tokens = %s, status = 'connected'
                where tenant_id = %s and id = %s and provider = 'gmail'
                """,
                (encrypt_tokens(updated), tenant_id, integration_id),
            )
            audit(
                conn,
                "system",
                None,
                "gmail_token_refreshed",
                "integration",
                integration_id,
                before={"provider": "gmail", "status": previous_status},
                after={"provider": "gmail", "status": "connected"},
            )
            return updated["access_token"]

    message = f"{failure}. Reconnect Gmail to restore access."
    _mark_refresh_failed(tenant_id, integration_id, previous_status, message)
    raise GmailRequestError(message)
