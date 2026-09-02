"""Idempotently seed a Clerk development organization and its local mirrors."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import cast
from uuid import UUID

import httpx

from .audit import audit
from .tenancy import admin_connection, tenant_connection

DEV_ORGANIZATION_NAME = "Dev Tenant"
DEV_USERS = {
    "admin": "admin@dev.example.com",
    "manager": "manager@dev.example.com",
    "staff": "staff@dev.example.com",
}
ROLE_RANKS = {"staff": 10, "manager": 20, "admin": 30}
# DEV_USERS is keyed by role, so a second staff account (#47's grace-expired e2e
# fixture) needs its own constant rather than a restructure of that dict.
MFA_EXPIRED_USER_EMAIL = "mfa-expired@dev.example.com"
MFA_EXPIRED_GRACE_DAYS_PAST = 30


def _records(payload: object, *, resource: str) -> list[Mapping[str, object]]:
    if isinstance(payload, list):
        records = payload
    elif isinstance(payload, Mapping):
        records = payload.get("data")
    else:
        records = None
    if not isinstance(records, list) or not all(isinstance(item, Mapping) for item in records):
        raise RuntimeError(f"Clerk returned an invalid {resource} list")
    return [cast(Mapping[str, object], item) for item in records]


def _required_string(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise RuntimeError(f"Clerk response has no {label}")
    return value


def _object_response(payload: object, *, resource: str) -> Mapping[str, object]:
    if not isinstance(payload, Mapping):
        raise RuntimeError(f"Clerk returned an invalid {resource} response")
    return cast(Mapping[str, object], payload)


class ClerkApi:
    """Small typed wrapper for the Clerk Backend API endpoints used by the seed."""

    def __init__(self, secret_key: str) -> None:
        api_url = os.environ.get("CLERK_API_URL", "https://api.clerk.com").rstrip("/")
        if not api_url.endswith("/v1"):
            api_url = f"{api_url}/v1"
        self.client = httpx.Client(
            base_url=api_url,
            headers={"Authorization": f"Bearer {secret_key}"},
            timeout=15.0,
        )

    def close(self) -> None:
        self.client.close()

    def _request(self, method: str, path: str, **kwargs: object) -> object:
        try:
            response = self.client.request(method, path, **kwargs)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RuntimeError(f"Clerk API request failed: {method} {path}") from exc
        return payload

    def find_user(self, email: str) -> Mapping[str, object] | None:
        payload = self._request("GET", "/users", params={"email_address": email, "limit": 100})
        for user in _records(payload, resource="user"):
            addresses = user.get("email_addresses")
            if isinstance(addresses, list):
                for address in addresses:
                    if isinstance(address, Mapping) and address.get("email_address") == email:
                        return user
        return None

    def ensure_user(self, email: str, password: str) -> Mapping[str, object]:
        user = self.find_user(email)
        if user is not None:
            return user
        return _object_response(
            self._request(
                "POST",
                "/users",
                json={
                    "email_address": [email],
                    "password": password,
                    "skip_password_checks": True,
                },
            ),
            resource="user",
        )

    def find_organization(self, name: str) -> Mapping[str, object] | None:
        payload = self._request("GET", "/organizations", params={"query": name, "limit": 100})
        for organization in _records(payload, resource="organization"):
            if organization.get("name") == name:
                return organization
        return None

    def ensure_organization(self, name: str, created_by: str) -> Mapping[str, object]:
        organization = self.find_organization(name)
        if organization is not None:
            return organization
        return _object_response(
            self._request(
                "POST", "/organizations", json={"name": name, "created_by": created_by}
            ),
            resource="organization",
        )

    def memberships(self, organization_id: str) -> list[Mapping[str, object]]:
        payload = self._request(
            "GET", f"/organizations/{organization_id}/memberships", params={"limit": 500}
        )
        return _records(payload, resource="organization membership")

    @staticmethod
    def membership_user_id(membership: Mapping[str, object]) -> str | None:
        public_user_data = membership.get("public_user_data")
        if isinstance(public_user_data, Mapping):
            user_id = public_user_data.get("user_id")
            if isinstance(user_id, str) and user_id:
                return user_id
        user_id = membership.get("user_id")
        return user_id if isinstance(user_id, str) and user_id else None

    def ensure_membership(self, organization_id: str, user_id: str, role: str) -> None:
        existing = next(
            (
                membership
                for membership in self.memberships(organization_id)
                if self.membership_user_id(membership) == user_id
            ),
            None,
        )
        if existing is None:
            self._request(
                "POST",
                f"/organizations/{organization_id}/memberships",
                json={"user_id": user_id, "role": role},
            )
            return
        if existing.get("role") != role:
            self._request(
                "PATCH",
                f"/organizations/{organization_id}/memberships/{user_id}",
                json={"role": role},
            )


def _local_mirror(
    organization: Mapping[str, object], users: Mapping[str, Mapping[str, object]]
) -> UUID:
    clerk_org_id = _required_string(organization.get("id"), label="organization id")
    organization_name = _required_string(organization.get("name"), label="organization name")
    with admin_connection() as conn:
        existing = conn.execute(
            "select id from tenants where clerk_org_id = %s", (clerk_org_id,)
        ).fetchone()
        if existing is None:
            tenant_id = cast(UUID, conn.execute(
                """
                insert into tenants (clerk_org_id, name)
                values (%s, %s)
                returning id
                """,
                (clerk_org_id, organization_name),
            ).fetchone()[0])
        else:
            tenant_id = cast(UUID, existing[0])

    with tenant_connection(tenant_id) as conn:
        role_ids: dict[str, object] = {}
        for role_name, rank in ROLE_RANKS.items():
            role_row = conn.execute(
                """
                insert into roles (tenant_id, clerk_role, name, rank)
                values (%s, %s, %s, %s)
                on conflict (tenant_id, name) do update
                set clerk_role = excluded.clerk_role, rank = excluded.rank
                returning id
                """,
                (tenant_id, f"org:{role_name}", role_name, rank),
            ).fetchone()
            role_ids[role_name] = role_row[0]

        for role_name, user in users.items():
            clerk_user_id = _required_string(user.get("id"), label="user id")
            email = DEV_USERS[role_name]
            role_id = role_ids[role_name]
            row = conn.execute(
                "select id from users where tenant_id = %s and clerk_user_id = %s",
                (tenant_id, clerk_user_id),
            ).fetchone()
            if row is None:
                inserted = conn.execute(
                    """
                    insert into users (tenant_id, clerk_user_id, email, role_id)
                    values (%s, %s, %s, %s)
                    on conflict (clerk_user_id) do nothing
                    returning id
                    """,
                    (tenant_id, clerk_user_id, email, role_id),
                ).fetchone()
                if inserted is None:
                    raise RuntimeError("Clerk user already belongs to another local tenant")
            else:
                conn.execute(
                    """
                    update users set email = %s, role_id = %s
                    where tenant_id = %s and clerk_user_id = %s
                    """,
                    (email, role_id, tenant_id, clerk_user_id),
                )

        audit(
            conn,
            "system",
            None,
            "dev_seed",
            "tenant",
            tenant_id,
            after={"clerk_org_id": clerk_org_id, "name": organization_name},
        )
    return tenant_id


def _mirror_mfa_expired_user(tenant_id: UUID, clerk_user_id: str) -> None:
    """Mirror one extra staff user whose local `created_at` is already past the
    default MFA grace window, so #47's e2e banner spec has a real fixture to
    prove `require_mfa`'s 403 — without touching the three role users' grace.

    Idempotent by design: once inserted, the backdated `created_at` is never
    revisited, so re-running the seed (routine, including in CI) is a no-op
    for this row.
    """

    with tenant_connection(tenant_id) as conn:
        existing = conn.execute(
            "select id from users where tenant_id = %s and clerk_user_id = %s",
            (tenant_id, clerk_user_id),
        ).fetchone()
        if existing is not None:
            return
        role_row = conn.execute(
            "select id from roles where tenant_id = %s and clerk_role = 'org:staff'",
            (tenant_id,),
        ).fetchone()
        if role_row is None:
            raise RuntimeError("staff role is not seeded yet")
        conn.execute(
            """
            insert into users (tenant_id, clerk_user_id, email, role_id, created_at)
            values (%s, %s, %s, %s, now() - make_interval(days => %s))
            on conflict (clerk_user_id) do nothing
            """,
            (
                tenant_id,
                clerk_user_id,
                MFA_EXPIRED_USER_EMAIL,
                role_row[0],
                MFA_EXPIRED_GRACE_DAYS_PAST,
            ),
        )


def seed_dev() -> UUID:
    if os.environ.get("QBO_ENVIRONMENT") == "production":
        raise SystemExit("Refusing to seed while QBO_ENVIRONMENT=production")
    secret_key = os.environ.get("CLERK_SECRET_KEY")
    if not secret_key:
        raise SystemExit("CLERK_SECRET_KEY is required")
    password = os.environ.get("SEED_ADMIN_PASSWORD")
    if not password:
        raise SystemExit("SEED_ADMIN_PASSWORD is required")

    api = ClerkApi(secret_key)
    try:
        users: dict[str, Mapping[str, object]] = {}
        for role_name, email in DEV_USERS.items():
            users[role_name] = api.ensure_user(email, password)
        admin_id = _required_string(users["admin"].get("id"), label="admin user id")
        organization = api.ensure_organization(DEV_ORGANIZATION_NAME, admin_id)
        organization_id = _required_string(organization.get("id"), label="organization id")
        for role_name, user in users.items():
            user_id = _required_string(user.get("id"), label=f"{role_name} user id")
            api.ensure_membership(organization_id, user_id, f"org:{role_name}")

        mfa_expired_user = api.ensure_user(MFA_EXPIRED_USER_EMAIL, password)
        mfa_expired_user_id = _required_string(
            mfa_expired_user.get("id"), label="mfa-expired user id"
        )
        api.ensure_membership(organization_id, mfa_expired_user_id, "org:staff")
    finally:
        api.close()

    tenant_id = _local_mirror(organization, users)
    _mirror_mfa_expired_user(tenant_id, mfa_expired_user_id)
    print(f"Seeded {DEV_ORGANIZATION_NAME} ({organization_id}); local tenant {tenant_id}")
    return tenant_id


def main() -> None:
    seed_dev()


if __name__ == "__main__":
    main()
