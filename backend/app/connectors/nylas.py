"""Nylas mail provider (#140): a tenant's own Gmail/Outlook, or a hosted mailbox.

Two ways a tenant gets a Nylas *grant*, stored once per tenant in
`integrations` (provider `nylas`, Fernet-encrypted like every credential):

- **connected**: the tenant's existing Google or Microsoft mailbox through
  Nylas hosted OAuth (`/v3/connect/auth` → `/v3/connect/token`). Nylas owns
  token refresh; we only keep the `grant_id`.
- **agent**: a Nylas-hosted mailbox on our registered domain
  (`NYLAS_AGENT_DOMAIN`), created with one API call and no OAuth at all.

Both kinds answer the same message API, so sending (`send_via_nylas`, called
by the `send_email` job) and receiving (`nylas_poll`, plus the webhook that
wakes it early) are written once. Inbound mail lands through
`connectors.inbound.store_inbound`, the same path Gmail uses.

Threading: a send returns `thread_id`, kept on the communication; replies
carry the same `thread_id`, which is how a reply finds its case. The API key
authenticates every server call; it never appears in a response or log.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

import httpx
import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from ..audit import audit
from ..auth import CurrentUser, require_role
from ..queue import Job, enqueue
from ..tenancy import admin_connection, tenant_connection
from .inbound import already_stored, store_inbound
from .oauth import (
    OAuthConfigurationError,
    OAuthRequestError,
    OAuthStateStore,
    decrypt_tokens,
    encrypt_tokens,
)

logger = logging.getLogger(__name__)

PROVIDER = "nylas"
DEFAULT_API_URI = "https://api.us.nylas.com"
DEFAULT_REDIRECT_URI = "http://localhost:8000/integrations/nylas/callback"
CONNECTED_PROVIDERS = ("google", "microsoft")

# Tests replace this with httpx.MockTransport; production uses one explicit,
# auditable HTTP path (mirrors gmail_send.py / qbo_sync.py).
_http_transport: httpx.BaseTransport | None = None
_states = OAuthStateStore()

router = APIRouter()


class NylasConfigurationError(OAuthConfigurationError):
    """A required NYLAS_* setting is missing."""


class NylasRequestError(OAuthRequestError):
    """Nylas answered with an error or an unexpected payload."""


# ------------------------------------------------------------- configuration


def _api_uri() -> str:
    return os.environ.get("NYLAS_API_URI", DEFAULT_API_URI).rstrip("/")


def _api_key() -> str:
    key = os.environ.get("NYLAS_API_KEY")
    if not key:
        raise NylasConfigurationError("NYLAS_API_KEY is not configured")
    return key


def _client_id() -> str:
    value = os.environ.get("NYLAS_CLIENT_ID")
    if not value:
        raise NylasConfigurationError("NYLAS_CLIENT_ID is not configured")
    return value


def _redirect_uri() -> str:
    return os.environ.get("NYLAS_REDIRECT_URI", DEFAULT_REDIRECT_URI)


def _agent_domain() -> str:
    value = os.environ.get("NYLAS_AGENT_DOMAIN")
    if not value:
        raise NylasConfigurationError("NYLAS_AGENT_DOMAIN is not configured")
    return value


def _client(timeout: float = 15.0) -> httpx.Client:
    return httpx.Client(
        base_url=_api_uri(),
        transport=_http_transport,
        timeout=timeout,
        headers={"Authorization": f"Bearer {_api_key()}", "Accept": "application/json"},
    )


def _error_detail(response: httpx.Response) -> str:
    # Nylas explains 4xx in `error.message` (plan limits, bad settings);
    # repeat it so the UI shows the reason, not just a status.
    try:
        message = response.json().get("error", {}).get("message")
    except ValueError:
        message = None
    return f": {message}" if isinstance(message, str) and message else ""


def _data(response: httpx.Response, operation: str) -> dict[str, Any]:
    """Unwrap Nylas's `{"request_id", "data": {...}}` envelope or raise."""

    if response.status_code >= 400:
        raise NylasRequestError(
            f"Nylas {operation} failed (status {response.status_code}){_error_detail(response)}"
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise NylasRequestError(f"Nylas {operation} returned invalid JSON") from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise NylasRequestError(f"Nylas {operation} returned an invalid payload")
    return data


def _list_data(response: httpx.Response, operation: str) -> list[dict[str, Any]]:
    """Unwrap Nylas's `{"request_id", "data": [...]}` list envelope or raise.

    List endpoints (e.g. `GET /v3/grants`) use the same envelope as every
    other v3 call, but `data` is an array rather than a single object.
    """

    if response.status_code >= 400:
        raise NylasRequestError(
            f"Nylas {operation} failed (status {response.status_code}){_error_detail(response)}"
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise NylasRequestError(f"Nylas {operation} returned invalid JSON") from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise NylasRequestError(f"Nylas {operation} returned an invalid payload")
    return data


# ------------------------------------------------------------------- grants


def _save_grant(tenant_id: UUID, user_id: UUID, grant: Mapping[str, Any], *, action: str) -> None:
    """Persist the encrypted grant and audit it in one transaction."""

    encrypted = encrypt_tokens(grant)
    health = {
        "last_connect_at": datetime.now(UTC).isoformat(),
        "last_error": None,
        "kind": grant["kind"],
        "email": grant["email"],
        "mail_provider": grant["provider"],
    }
    with tenant_connection(tenant_id) as conn:
        previous = conn.execute(
            "select id, status from integrations"
            " where tenant_id = %s and provider = 'nylas' for update",
            (tenant_id,),
        ).fetchone()
        integration_id = conn.execute(
            """
            insert into integrations (tenant_id, provider, oauth_tokens, status, sync_health)
            values (%s, 'nylas', %s, 'connected', %s::jsonb)
            on conflict (tenant_id, provider) do update
              set oauth_tokens = excluded.oauth_tokens,
                  status = 'connected',
                  sync_health = coalesce(integrations.sync_health, '{}'::jsonb)
                                || excluded.sync_health
            returning id
            """,
            (tenant_id, encrypted, Jsonb(health)),
        ).fetchone()[0]
        audit(
            conn,
            "user",
            user_id,
            action,
            "integration",
            integration_id,
            before={"provider": PROVIDER, "status": previous[1]} if previous else None,
            after={
                "provider": PROVIDER,
                "status": "connected",
                "kind": grant["kind"],
                "email": grant["email"],
            },
        )


def nylas_grant(conn: psycopg.Connection[Any], tenant_id: UUID) -> dict[str, Any] | None:
    """The tenant's connected Nylas grant, or None when Nylas is not in use."""

    row = conn.execute(
        "select oauth_tokens from integrations"
        " where tenant_id = %s and provider = 'nylas' and status = 'connected'",
        (tenant_id,),
    ).fetchone()
    if row is None:
        return None
    grant = decrypt_tokens(bytes(row[0]), PROVIDER)
    if not isinstance(grant.get("grant_id"), str):
        raise NylasRequestError("Stored Nylas grant has no grant_id")
    return grant


# --------------------------------------------------------------------- auth


class ConnectBody(BaseModel):
    provider: str = Field(pattern="^(google|microsoft)$")


@router.post("/integrations/nylas/connect")
def connect_nylas(
    body: ConnectBody,
    user: CurrentUser = Depends(require_role("manager")),  # noqa: B008
) -> dict[str, str]:
    """Start Nylas hosted OAuth for the tenant's own Google or Microsoft mailbox."""

    try:
        client_id = _client_id()
    except OAuthConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    state = _states.remember(user.tenant_id, user.id)
    authorize_url = f"{_api_uri()}/v3/connect/auth?" + urlencode(
        {
            "client_id": client_id,
            "redirect_uri": _redirect_uri(),
            "response_type": "code",
            "access_type": "online",  # Nylas keeps the provider refresh token, not us
            "provider": body.provider,
            "state": state,
        }
    )
    return {"authorize_url": authorize_url, "state": state}


@router.get("/integrations/nylas/callback")
def nylas_callback(
    code: str | None = None, state: str | None = None, error: str | None = None
) -> dict[str, Any]:
    """Exchange the one-time code for a grant and store it."""

    if error or not code or not state:
        raise HTTPException(status_code=400, detail="Invalid Nylas OAuth callback")
    saved = _states.take(state)
    if saved is None:
        raise HTTPException(status_code=400, detail="Invalid or expired Nylas OAuth state")
    try:
        with _client() as client:
            data = _data(
                client.post(
                    "/v3/connect/token",
                    json={
                        "client_id": _client_id(),
                        "client_secret": _api_key(),
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": _redirect_uri(),
                    },
                ),
                "token exchange",
            )
    except OAuthConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (OAuthRequestError, httpx.HTTPError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    grant_id, email = data.get("grant_id"), data.get("email")
    if not isinstance(grant_id, str) or not isinstance(email, str):
        raise HTTPException(status_code=502, detail="Nylas token exchange omitted the grant")
    _save_grant(
        saved.tenant_id,
        saved.user_id,
        {
            "grant_id": grant_id,
            "email": email,
            "kind": "connected",
            "provider": str(data.get("provider") or "unknown"),
        },
        action="nylas_connected",
    )
    return {"provider": PROVIDER, "status": "connected", "kind": "connected", "email": email}


class AgentAccountBody(BaseModel):
    local_part: str = Field(pattern=r"^[a-z0-9](?:[a-z0-9._-]{0,62}[a-z0-9])?$")
    name: str | None = Field(default=None, max_length=80)


def _existing_grant(client: httpx.Client, email: str) -> str | None:
    """The grant_id of an already-provisioned Nylas grant for `email`, if any.

    `POST /v3/connect/custom` is NOT idempotent: three sandbox CI runs against
    the same fixed address each consumed a fresh grant and exhausted the org's
    quota (#190). `email` and `grant_status` are real server-side filters on
    `GET /v3/grants` (confirmed live against the sandbox org), so this is a
    narrow lookup rather than a full list-and-filter.
    """

    grants = _list_data(
        client.get("/v3/grants", params={"email": email, "grant_status": "valid", "limit": 1}),
        "grant lookup",
    )
    for grant in grants:
        grant_id = grant.get("id") or grant.get("grant_id")
        if isinstance(grant_id, str):
            return grant_id
    return None


@router.post("/integrations/nylas/agent-account")
def create_agent_account(
    body: AgentAccountBody,
    user: CurrentUser = Depends(require_role("manager")),  # noqa: B008
) -> dict[str, Any]:
    """Create a Nylas-hosted mailbox for the tenant on our registered domain."""

    try:
        email = f"{body.local_part}@{_agent_domain()}"
        # Find before create. Provisioning can take a while, and a timeout here
        # leaves the grant live on Nylas's side but unsaved on ours; POSTing
        # again then burns a second grant rather than returning the first. The
        # e2e suite hits this endpoint on every run against a fixed address, so
        # without the lookup it consumed the org's whole quota (#190) and then
        # passed on the error branch, silently retiring the success path.
        with _client(timeout=60.0) as client:
            grant_id: str | None = _existing_grant(client, email)
            if grant_id is None:
                data = _data(
                    client.post(
                        "/v3/connect/custom",
                        json={
                            "provider": "nylas",
                            "name": body.name or "Accounts receivable",
                            "settings": {"email": email},
                        },
                    ),
                    "agent account creation",
                )
                grant_id = data.get("id") or data.get("grant_id")
    except OAuthConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (OAuthRequestError, httpx.HTTPError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if not isinstance(grant_id, str):
        raise HTTPException(status_code=502, detail="Nylas agent account response omitted an id")
    _save_grant(
        user.tenant_id,
        user.id,
        {"grant_id": grant_id, "email": email, "kind": "agent", "provider": "nylas"},
        action="nylas_agent_account_created",
    )
    return {"provider": PROVIDER, "status": "connected", "kind": "agent", "email": email}


# --------------------------------------------------------------------- send


def send_via_nylas(
    grant: Mapping[str, Any], *, to: str, subject: str, body: str
) -> tuple[str, str | None]:
    """Send one message as the grant's mailbox; returns (message_id, thread_id)."""

    with _client() as client:
        data = _data(
            client.post(
                f"/v3/grants/{grant['grant_id']}/messages/send",
                json={"to": [{"email": to}], "subject": subject, "body": body},
            ),
            "send",
        )
    message_id, thread_id = data.get("id"), data.get("thread_id")
    if not isinstance(message_id, str) or not message_id:
        raise NylasRequestError("Nylas send response omitted a message id")
    return message_id, thread_id if isinstance(thread_id, str) else None


# ------------------------------------------------------------------ receive


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def _html_to_text(html: str) -> str:
    extractor = _TextExtractor()
    extractor.feed(html)
    return re.sub(r"\n{3,}", "\n\n", "".join(extractor.parts)).strip()


def _owned_threads(conn: psycopg.Connection[Any], tenant_id: UUID) -> list[tuple[str, UUID]]:
    rows = conn.execute(
        """
        select thread_id, case_id
        from communications
        where tenant_id = %s and direction = 'outbound' and thread_id is not null
          and mail_provider = 'nylas'
        """,
        (tenant_id,),
    ).fetchall()
    return [(row[0], row[1]) for row in rows]


def _fetch_attachment(
    client: httpx.Client, grant_id: str, message_id: str, attachment_id: str
) -> bytes | None:
    try:
        response = client.get(
            f"/v3/grants/{grant_id}/attachments/{attachment_id}/download",
            params={"message_id": message_id},
        )
    except httpx.HTTPError:
        return None
    return response.content if response.status_code == 200 else None


def nylas_poll(conn: psycopg.Connection[Any], job: Job) -> None:
    """Store every new reply on the threads this tenant sent through Nylas."""

    tenant_id = job.tenant_id
    grant = nylas_grant(conn, tenant_id)
    if grant is None:
        return
    owned = _owned_threads(conn, tenant_id)
    if not owned:
        return
    own_address = str(grant.get("email", "")).lower()

    with _client() as client:
        for thread_id, case_id in owned:
            response = client.get(
                f"/v3/grants/{grant['grant_id']}/messages",
                params={"thread_id": thread_id, "limit": 50},
            )
            if response.status_code == 404:
                continue
            if response.status_code >= 400:
                raise NylasRequestError(
                    f"Nylas message list failed (status {response.status_code})"
                )
            payload = response.json()
            messages = payload.get("data") if isinstance(payload, dict) else None
            for message in messages or []:
                if not isinstance(message, Mapping):
                    continue
                message_id = message.get("id")
                if not isinstance(message_id, str) or not message_id:
                    continue
                senders = message.get("from") or []
                if any(
                    isinstance(s, Mapping) and str(s.get("email", "")).lower() == own_address
                    for s in senders
                ):
                    continue  # our own send shows up in its thread too
                if already_stored(conn, tenant_id, message_id):
                    continue
                attachments = [
                    (
                        str(att.get("filename") or "attachment"),
                        _fetch_attachment(client, grant["grant_id"], message_id, str(att["id"])),
                    )
                    for att in message.get("attachments") or []
                    if isinstance(att, Mapping) and att.get("id")
                ]
                store_inbound(
                    conn,
                    tenant_id,
                    case_id,
                    message_id=message_id,
                    body=_html_to_text(str(message.get("body") or message.get("snippet") or "")),
                    attachments=attachments,
                    thread_id=thread_id,
                )


# ------------------------------------------------------------------ webhook


def _valid_signature(raw: bytes, signature: str | None) -> bool:
    secret = os.environ.get("NYLAS_WEBHOOK_SECRET", "")
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


@router.get("/webhooks/nylas")
def nylas_webhook_challenge(challenge: str | None = None) -> Response:
    """Nylas verifies a webhook URL by expecting its challenge echoed back."""

    if not challenge:
        raise HTTPException(status_code=400, detail="missing challenge")
    return Response(content=challenge, media_type="text/plain")


@router.post("/webhooks/nylas", status_code=204)
async def nylas_webhook(request: Request) -> Response:
    """`message.created` for a known grant wakes that tenant's poll now.

    The payload is only a hint: the poll re-reads the thread from the API, so
    a forged or replayed event can at most trigger an extra read.
    """

    raw = await request.body()
    if not _valid_signature(raw, request.headers.get("X-Nylas-Signature")):
        raise HTTPException(status_code=401, detail="bad signature")
    try:
        event = request_json(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid JSON") from exc
    if not str(event.get("type", "")).startswith("message.created"):
        return Response(status_code=204)
    obj = (event.get("data") or {}).get("object") or {}
    grant_id = obj.get("grant_id") if isinstance(obj, Mapping) else None
    if isinstance(grant_id, str):
        tenant_id = _tenant_for_grant(grant_id)
        if tenant_id is not None:
            with tenant_connection(tenant_id) as conn:
                enqueue(conn, "nylas_poll", {"grant_id": grant_id}, tenant_id)
    return Response(status_code=204)


def request_json(raw: bytes) -> dict[str, Any]:
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("not an object")
    return payload


def _tenant_for_grant(grant_id: str) -> UUID | None:
    """Find which tenant a grant belongs to; grants are encrypted, so scan them.

    # ponytail: linear scan over connected Nylas rows; store a grant hash
    # column when tenants number in the thousands.
    """

    with admin_connection() as conn:
        rows = conn.execute(
            "select tenant_id, oauth_tokens from integrations"
            " where provider = 'nylas' and status = 'connected'"
        ).fetchall()
    for tenant_id, blob in rows:
        try:
            if decrypt_tokens(bytes(blob), PROVIDER).get("grant_id") == grant_id:
                return tenant_id
        except OAuthRequestError:
            continue
    return None
