"""OAuth plumbing shared by the connectors.

Extracted per issue #9 so the QuickBooks and Gmail connectors encrypt, store
and expire credentials through exactly one implementation.  What lives here is
provider-agnostic: Fernet encryption at rest, the short-lived CSRF state store,
and access-token expiry.  Anything provider-shaped — which fields a token
response must carry, what a scope means — stays in the connector that owns it.

Credentials never leave this module in a response, log line or audit event;
only their ciphertext is persisted.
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
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken

OAUTH_STATE_TTL = timedelta(minutes=10)
# Refresh a little before the real expiry so a token cannot lapse mid-request.
TOKEN_EXPIRY_SKEW = timedelta(minutes=1)


class OAuthConfigurationError(RuntimeError):
    """Raised when a connector has not been safely configured."""


class OAuthRequestError(RuntimeError):
    """Raised when a provider rejects or cannot complete a token request."""


def encryption() -> Fernet:
    """Return the app's Fernet cipher, failing closed when it is unconfigured."""

    key = os.environ.get("APP_ENCRYPTION_KEY")
    if not key:
        raise OAuthConfigurationError("APP_ENCRYPTION_KEY is required")
    try:
        return Fernet(key.encode())
    except (TypeError, ValueError) as exc:
        raise OAuthConfigurationError("APP_ENCRYPTION_KEY is not a valid Fernet key") from exc


def encrypt_tokens(tokens: Mapping[str, Any]) -> bytes:
    """Serialise and encrypt a token set for storage in `integrations`."""

    return encryption().encrypt(json.dumps(tokens, separators=(",", ":")).encode())


def decrypt_tokens(blob: bytes, provider: str) -> dict[str, Any]:
    """Reverse `encrypt_tokens`, raising a provider-named error on any damage."""

    try:
        payload = json.loads(encryption().decrypt(blob))
    except (InvalidToken, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise OAuthRequestError(
            f"Stored {provider} credentials could not be decrypted"
        ) from exc
    if not isinstance(payload, dict):
        raise OAuthRequestError(f"Stored {provider} credentials are invalid")
    return payload


def seconds(value: object, default: int) -> int:
    """Coerce a provider's lifetime field to a non-negative int, or the default."""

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


def expires_at(payload: Mapping[str, Any], now: datetime, default: int = 3600) -> str:
    """Absolute ISO expiry from a relative `expires_in`."""

    return (now + timedelta(seconds=seconds(payload.get("expires_in"), default))).isoformat()


def access_token_expired(payload: Mapping[str, Any]) -> bool:
    """Whether a stored token is at or near expiry. Unreadable expiry = expired."""

    value = payload.get("expires_at")
    if not isinstance(value, str):
        return True
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return True
    if moment.tzinfo is None:
        return True
    return moment <= datetime.now(UTC) + TOKEN_EXPIRY_SKEW


@dataclass(frozen=True)
class OAuthState:
    tenant_id: UUID
    user_id: UUID
    created_at: datetime


class OAuthStateStore:
    """Single-use, TTL-bounded CSRF states for one connector.

    In-process by design: an OAuth round trip is seconds long and the state is
    consumed by the same api process that minted it.  A multi-process deployment
    replaces this with shared storage; the interface is the seam for that.
    """

    def __init__(self, ttl: timedelta = OAUTH_STATE_TTL) -> None:
        self._ttl = ttl
        self._lock = threading.Lock()
        self._states: dict[str, OAuthState] = {}

    def remember(self, tenant_id: UUID, user_id: UUID) -> str:
        now = datetime.now(UTC)
        state = secrets.token_urlsafe(32)
        with self._lock:
            for key in [
                key
                for key, value in self._states.items()
                if now - value.created_at > self._ttl
            ]:
                del self._states[key]
            self._states[state] = OAuthState(tenant_id, user_id, now)
        return state

    def take(self, state: str) -> OAuthState | None:
        """Consume a state. Returns None if unknown, already used, or expired."""

        now = datetime.now(UTC)
        with self._lock:
            saved = self._states.pop(state, None)
        if saved is None or now - saved.created_at > self._ttl:
            return None
        return saved
