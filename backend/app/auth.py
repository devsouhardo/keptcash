"""Clerk session JWT verification and local tenant/user mirror provisioning."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import httpx
import psycopg
from fastapi import Cookie, Depends, Header, HTTPException, Request
from jose import JWTError, jwt
from psycopg.types.json import Jsonb

from .tenancy import admin_connection, tenant_connection

DEFAULT_CLERK_API_URL = "https://api.clerk.com"
DEFAULT_JWKS_CACHE_TTL_SECONDS = 3600
DEFAULT_MFA_GRACE_DAYS = 7
# httpx + python-jose keeps the verification path explicit and lightweight; the
# Clerk SDK would add implicit configuration and network behavior to this boundary.


@dataclass(frozen=True)
class CurrentUser:
    """The verified Clerk identity and its local, tenant-scoped mirror."""

    id: UUID
    tenant_id: UUID
    clerk_user_id: str
    email: str
    clerk_role: str


class _JwksCache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jwks: dict[str, Any] | None = None
        self._fetched_at = 0.0
        self._url: str | None = None

    def get(self, url: str, *, force_refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        ttl = _jwks_cache_ttl()
        if (
            not force_refresh
            and self._jwks is not None
            and self._url == url
            and now - self._fetched_at < ttl
        ):
            return self._jwks

        with self._lock:
            now = time.monotonic()
            if (
                not force_refresh
                and self._jwks is not None
                and self._url == url
                and now - self._fetched_at < ttl
            ):
                return self._jwks
            try:
                response = httpx.get(url, timeout=5.0)
                response.raise_for_status()
                payload = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise AuthenticationError("Unable to fetch Clerk signing keys") from exc
            if not isinstance(payload, dict) or not isinstance(payload.get("keys"), list):
                raise AuthenticationError("Invalid Clerk signing key response")
            self._jwks = payload
            self._fetched_at = now
            self._url = url
            return payload

    def clear(self) -> None:
        with self._lock:
            self._jwks = None
            self._fetched_at = 0.0
            self._url = None


class AuthenticationError(ValueError):
    """Raised for any untrusted or unverifiable Clerk identity input."""


_jwks_cache = _JwksCache()


def reset_auth_caches() -> None:
    """Clear process-local auth caches; useful for tests and key rotation."""

    _jwks_cache.clear()


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Unauthorized",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _issuer() -> str:
    value = (
        os.environ.get("CLERK_FRONTEND_API_URL")
        or os.environ.get("CLERK_JWT_ISSUER")
        or os.environ.get("CLERK_ISSUER")
    )
    if not value:
        raise AuthenticationError("CLERK_FRONTEND_API_URL is not configured")
    return value.rstrip("/")


def _authorized_parties(issuer: str) -> set[str]:
    configured = os.environ.get("CLERK_AUTHORIZED_PARTIES", "")
    parties = {party.strip().rstrip("/") for party in configured.split(",") if party.strip()}
    # The issuer is a safe default for a single-origin deployment, while an explicit
    # allow-list supports Clerk's azp claim for local and multi-origin frontends.
    return parties or {issuer}


def _jwks_cache_ttl() -> float:
    raw = os.environ.get("CLERK_JWKS_CACHE_TTL_SECONDS", str(DEFAULT_JWKS_CACHE_TTL_SECONDS))
    try:
        return max(1.0, float(raw))
    except ValueError:
        return float(DEFAULT_JWKS_CACHE_TTL_SECONDS)


def _jwks_url(issuer: str) -> str:
    return os.environ.get("CLERK_JWKS_URL", f"{issuer}/.well-known/jwks.json")


def _signing_key(token: str, issuer: str) -> dict[str, Any]:
    try:
        header = jwt.get_unverified_header(token)
    except JWTError as exc:
        raise AuthenticationError("Invalid JWT header") from exc
    if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
        raise AuthenticationError("Unsupported JWT signing algorithm")

    key_id = header["kid"]
    url = _jwks_url(issuer)
    jwks = _jwks_cache.get(url)
    key = _find_jwks_key(jwks, key_id)
    if key is None:
        # Clerk rotates signing keys; refresh once for an unseen key id, then fail.
        key = _find_jwks_key(_jwks_cache.get(url, force_refresh=True), key_id)
    if key is None:
        raise AuthenticationError("Unknown JWT signing key")
    return key


def _find_jwks_key(jwks: Mapping[str, Any], key_id: str) -> dict[str, Any] | None:
    keys = jwks.get("keys")
    if not isinstance(keys, list):
        return None
    for key in keys:
        if isinstance(key, dict) and key.get("kid") == key_id and key.get("kty") == "RSA":
            return key
    return None


def _verify_session_token(token: str) -> dict[str, Any]:
    if not token:
        raise AuthenticationError("Missing session token")
    issuer = _issuer()
    key = _signing_key(token, issuer)
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            issuer=issuer,
            options={
                "verify_aud": False,
                "require_sub": True,
                "require_exp": True,
                "require_iss": True,
            },
        )
    except JWTError as exc:
        raise AuthenticationError("Invalid Clerk session token") from exc

    if not isinstance(claims, dict):
        raise AuthenticationError("Invalid Clerk session claims")
    subject = claims.get("sub")
    # Clerk's real, current default session token nests org claims under a compact
    # "o": {"id", "rol"} object with an unprefixed role, rather than flat org_id/
    # org_role claims. Prefer the nested shape; fall back to flat claims for any
    # instance configured with a custom session token template that still emits them.
    org_claim = claims.get("o")
    if isinstance(org_claim, dict):
        org_id = org_claim.get("id")
        org_role = org_claim.get("rol")
    else:
        org_id = claims.get("org_id")
        org_role = claims.get("org_role")
    if isinstance(org_role, str) and org_role:
        org_role = normalize_clerk_role(org_role)
    azp = claims.get("azp")
    if not all(isinstance(value, str) and value for value in (subject, org_id, org_role, azp)):
        raise AuthenticationError("Missing required Clerk session claims")
    if azp.rstrip("/") not in _authorized_parties(issuer):
        raise AuthenticationError("Unauthorized Clerk session origin")
    claims["org_id"] = org_id
    claims["org_role"] = org_role
    return claims


def _session_token(authorization: str | None, session_cookie: str | None) -> str | None:
    if authorization is not None:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            return None
        return token.strip() or None
    return session_cookie


def _clerk_get(path: str, expected_id: str, what: str) -> Mapping[str, Any]:
    """GET a Clerk Backend API object and insist its id matches the session claim."""
    secret_key = os.environ.get("CLERK_SECRET_KEY")
    if not secret_key:
        raise AuthenticationError("CLERK_SECRET_KEY is not configured")
    api_url = os.environ.get("CLERK_API_URL", DEFAULT_CLERK_API_URL).rstrip("/")
    try:
        response = httpx.get(
            f"{api_url}{path}",
            headers={"Authorization": f"Bearer {secret_key}"},
            timeout=5.0,
        )
        response.raise_for_status()
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise AuthenticationError(f"Unable to fetch Clerk {what}") from exc
    if not isinstance(body, dict):
        raise AuthenticationError(f"Invalid Clerk {what} response")
    if body.get("id") != expected_id:
        raise AuthenticationError(f"Clerk {what} response does not match session")
    return body


def _fetch_clerk_user(clerk_user_id: str) -> Mapping[str, Any]:
    return _clerk_get(f"/v1/users/{clerk_user_id}", clerk_user_id, "user")


def _profile_email(profile: Mapping[str, Any]) -> str:
    addresses = profile.get("email_addresses")
    if not isinstance(addresses, list):
        raise AuthenticationError("Clerk user has no email address")
    primary_id = profile.get("primary_email_address_id")
    candidates = [item for item in addresses if isinstance(item, dict)]
    for address in candidates:
        if address.get("id") == primary_id and isinstance(address.get("email_address"), str):
            return address["email_address"]
    for address in candidates:
        if isinstance(address.get("email_address"), str) and address["email_address"]:
            return address["email_address"]
    raise AuthenticationError("Clerk user has no email address")


def _tenant_id_for_org(org_id: str) -> UUID:
    # The verified organization claim is the only lookup input. ``tenants`` is the
    # identity map; all business-row reads/writes below use tenant_connection.
    with admin_connection() as conn:
        row = conn.execute("select id from tenants where clerk_org_id = %s", (org_id,)).fetchone()
    if row is not None:
        return row[0]
    # The claim verified against OUR instance's JWKS, so the organization is ours;
    # it has no tenant row only because it predates the webhook or the webhook never
    # fired. Confirm it with Clerk (an id Clerk does not know stays a 401), then
    # provision it here. The webhook remains the update path.
    org = _clerk_get(f"/v1/organizations/{org_id}", org_id, "organization")
    name = org.get("name") if isinstance(org.get("name"), str) and org.get("name") else org_id
    return _provision_tenant(org_id, name)


def _provision_tenant(org_id: str, name: str) -> UUID:
    """Idempotent tenant + role mirror for a verified organization (same shape the
    organization.created webhook writes), plus a system audit row."""
    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (clerk_org_id, name) values (%s, %s) on conflict do nothing",
            (org_id, name),
        )
        tenant_id = cast(
            UUID,
            conn.execute("select id from tenants where clerk_org_id = %s", (org_id,)).fetchone()[0],
        )
    with tenant_connection(tenant_id) as conn:
        for role_name, rank in ROLE_RANKS.items():
            conn.execute(
                """
                insert into roles (tenant_id, clerk_role, name, rank)
                values (%s, %s, %s, %s)
                on conflict (tenant_id, name) do nothing
                """,
                (tenant_id, f"org:{role_name}", role_name, rank),
            )
        conn.execute(
            """
            insert into audit_log
              (tenant_id, actor_type, action, entity_type, entity_id, before, after)
            values (%s, 'system', 'tenant_provisioned', 'tenant', %s, %s, %s)
            """,
            (tenant_id, tenant_id, None, Jsonb({"clerk_org_id": org_id, "name": name})),
        )
    return tenant_id


def _existing_user(
    conn: psycopg.Connection[Any], tenant_id: UUID, clerk_user_id: str
) -> tuple[Any, ...] | None:
    return conn.execute(
        """
        select u.id, u.tenant_id, u.clerk_user_id, u.email, r.clerk_role,
               u.mfa_enrolled, u.created_at
        from users u
        join roles r on r.id = u.role_id and r.tenant_id = u.tenant_id
        where u.tenant_id = %s and u.clerk_user_id = %s
        """,
        (tenant_id, clerk_user_id),
    ).fetchone()


def _mfa_grace_days(tenant_settings: Mapping[str, Any]) -> int:
    """Tenant setting, else the deploy-wide MFA_GRACE_DAYS env, else 7."""
    env = os.environ.get("MFA_GRACE_DAYS", "")
    default = int(env) if env.isdigit() else DEFAULT_MFA_GRACE_DAYS
    value = tenant_settings.get("mfa_grace_days", default)
    return value if isinstance(value, int) and value >= 0 else default


def _enforce_mfa_policy(
    conn: psycopg.Connection[Any], tenant_id: UUID, mfa_enrolled: bool, created_at: datetime
) -> None:
    """Raise 403 `mfa_required` once the tenant's grace period has elapsed.

    Grace is measured from user-mirror creation so onboarding is not bricked
    before Clerk's enrollment flow (or the #43 webhook mirroring it) runs.
    """

    if mfa_enrolled:
        return
    settings_row = conn.execute(
        "select settings from tenants where id = %s", (tenant_id,)
    ).fetchone()
    settings = settings_row[0] if settings_row and isinstance(settings_row[0], dict) else {}
    deadline = created_at + timedelta(days=_mfa_grace_days(settings))
    if datetime.now(UTC) < deadline:
        return
    raise HTTPException(
        status_code=403,
        detail={"code": "mfa_required", "deadline": deadline.isoformat()},
    )


def _mirror_user(
    tenant_id: UUID,
    clerk_user_id: str,
    org_role: str,
) -> CurrentUser:
    with tenant_connection(tenant_id) as conn:
        row = _existing_user(conn, tenant_id, clerk_user_id)
        if row is None:
            profile = _fetch_clerk_user(clerk_user_id)
            email = _profile_email(profile)
            role_row = conn.execute(
                "select id from roles where tenant_id = %s and clerk_role = %s",
                (tenant_id, org_role),
            ).fetchone()
            if role_row is None:
                raise AuthenticationError("Unknown Clerk organization role")

            inserted = conn.execute(
                """
                insert into users (tenant_id, clerk_user_id, email, role_id)
                values (%s, %s, %s, %s)
                on conflict (clerk_user_id) do nothing
                returning id
                """,
                (tenant_id, clerk_user_id, email, role_row[0]),
            ).fetchone()
            if inserted is not None:
                conn.execute(
                    """
                    insert into audit_log
                      (tenant_id, actor_type, action, entity_type, entity_id, before, after)
                    values (%s, 'system', %s, 'user', %s, %s, %s)
                    """,
                    (
                        tenant_id,
                        "user_mirror_provisioned",
                        inserted[0],
                        None,
                        Jsonb(
                            {
                                "tenant_id": str(tenant_id),
                                "clerk_user_id": clerk_user_id,
                                "email": email,
                                "clerk_role": org_role,
                            }
                        ),
                    ),
                )
            # Re-fetch either way, normalizing to the same row shape as the
            # existing-user branch below (also covers the on-conflict race).
            row = _existing_user(conn, tenant_id, clerk_user_id)
            if row is None:
                raise AuthenticationError("Unable to provision Clerk user mirror")
        elif row[4] != org_role:
            raise AuthenticationError("Clerk organization role does not match user mirror")

        _enforce_mfa_policy(conn, tenant_id, row[5], row[6])
        return CurrentUser(
            id=row[0],
            tenant_id=row[1],
            clerk_user_id=row[2],
            email=row[3],
            clerk_role=row[4],
        )


def current_user(
    request: Request,
    authorization: str | None = Header(default=None),
    session_cookie: str | None = Cookie(default=None, alias="__session"),
) -> CurrentUser:
    """Verify the Clerk session and resolve its local user mirror."""

    token = _session_token(authorization, session_cookie)
    try:
        claims = _verify_session_token(token or "")
        tenant_id = _tenant_id_for_org(claims["org_id"])
        user = _mirror_user(tenant_id, claims["sub"], claims["org_role"])
    except (AuthenticationError, JWTError, KeyError, TypeError, ValueError, psycopg.Error) as exc:
        raise _unauthorized() from exc
    request.state.tenant_id = user.tenant_id
    return user


def require_mfa(user: CurrentUser = Depends(current_user)) -> CurrentUser:  # noqa: B008
    """The MFA policy gate, in name, for every route except the Clerk webhook.

    `current_user` is the one dependency every non-webhook route already
    resolves (directly, or via `require_role`), so it enforces the grace/403
    check itself before returning — see `_enforce_mfa_policy`. This wrapper
    gives that enforcement an explicit, importable name without needing a
    per-route `dependencies=[...]` edit anywhere else. The Clerk webhook route
    never depends on `current_user`, so it is exempt without special-casing.
    """

    return user


ROLE_RANKS = {"staff": 10, "manager": 20, "admin": 30}

# Clerk's built-in `org:member` (the only non-admin role a production instance
# has without the paid custom-roles add-on) is our staff rank. Dev instances
# still issue the custom org:staff/org:manager/org:admin, which pass through.
CLERK_ROLE_ALIASES = {"org:member": "org:staff"}


def normalize_clerk_role(role: str) -> str:
    """Prefixed, aliased Clerk org role: "member" / "org:member" -> "org:staff"."""
    prefixed = role if role.startswith("org:") else f"org:{role}"
    return CLERK_ROLE_ALIASES.get(prefixed, prefixed)


def require_role(required_role: str) -> Callable[..., CurrentUser]:
    """Return a dependency that requires the user's mirrored minimum role."""

    role_name = required_role.removeprefix("org:")
    required_rank = ROLE_RANKS.get(role_name)
    if required_rank is None:
        raise ValueError(f"Unknown role: {required_role}")

    def role_dependency(user: CurrentUser = Depends(current_user)) -> CurrentUser:  # noqa: B008
        with tenant_connection(user.tenant_id) as conn:
            row = conn.execute(
                """
                select r.rank
                from users u
                join roles r on r.id = u.role_id and r.tenant_id = u.tenant_id
                where u.tenant_id = %s and u.id = %s
                """,
                (user.tenant_id, user.id),
            ).fetchone()
        if row is None or row[0] < required_rank:
            raise HTTPException(status_code=403, detail="Forbidden")
        return user

    return role_dependency
