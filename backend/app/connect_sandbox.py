"""Connect the dev tenant's QBO + Gmail + Nylas integrations from sandbox creds.

DEVELOPMENT ONLY. The OAuth callbacks in `connectors/qbo.py` and
`connectors/gmail.py`, and the agent-account endpoint in `connectors/nylas.py`,
are the real way a tenant connects, and OAuth needs a human to click through a
consent screen. That is fine once — but `dev-local.sh db-reset` drops
`integrations`, and every live e2e spec (`qbo-sync.spec.ts`, `email-loop.spec.ts`,
`nylas-loop.spec.ts`, `acceptance.spec.ts`) then skips until a human repeats the
round trip. On a fresh machine nothing live has ever run at all.

Doppler already holds long-lived refresh tokens for exactly those sandbox
accounts, minted for the same OAuth clients the callbacks use
(`E2E_QBO_REFRESH_TOKEN` for the sandbox company, `E2E_GMAIL_TEST_REFRESH_TOKEN`
for the test mailbox, which `docs/TESTING.md` designates as the tenant mailbox).
Exchanging those for the stored connection is the same grant the callback would
persist, minus the browser. Nylas's agent-account mailbox needs no OAuth at all
(`NYLAS_API_KEY` + `NYLAS_AGENT_DOMAIN` are enough), so that one is just the
same API call the endpoint makes, direct.

Every token shape here comes from the connectors themselves rather than being
restated: the callback and this script must never drift apart on what a stored
credential looks like, so this deliberately reuses their private builders.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from psycopg.types.json import Jsonb

from app.audit import audit
from app.connectors import gmail, nylas, qbo
from app.connectors.oauth import OAuthConfigurationError, OAuthRequestError, encrypt_tokens
from app.seed_dev import DEV_ORGANIZATION_NAME
from app.tenancy import admin_connection, tenant_connection


class SandboxConnectError(RuntimeError):
    """A credential is missing, refused, or the grant is too narrow to store."""


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SandboxConnectError(
            f"{name} is required — it lives in Doppler (project keptcash, config dev). "
            "Run through `doppler run --`, or see docs/TESTING.md to mint it."
        )
    return value


def _dev_tenant() -> UUID:
    """The seeded dev tenant, refusing to guess when the box has several."""

    with admin_connection() as conn:
        rows = conn.execute(
            "select id from tenants where name = %s", (DEV_ORGANIZATION_NAME,)
        ).fetchall()
    if not rows:
        raise SandboxConnectError(
            f"no tenant named {DEV_ORGANIZATION_NAME!r} — run `scripts/dev-local.sh seed` first"
        )
    if len(rows) > 1:
        raise SandboxConnectError(
            f"{len(rows)} tenants named {DEV_ORGANIZATION_NAME!r}; refusing to guess"
        )
    return rows[0][0]


def _store(
    tenant_id: UUID,
    provider: str,
    encrypted: bytes,
    *,
    extra_health: Mapping[str, Any] | None = None,
) -> None:
    """Upsert the connection exactly as the OAuth callback does, and audit it."""

    health: dict[str, Any] = {
        "last_connect_at": datetime.now(UTC).isoformat(),
        "last_error": None,
        **(extra_health or {}),
    }
    with tenant_connection(tenant_id) as conn:
        previous = conn.execute(
            "select id, status from integrations "
            "where tenant_id = %s and provider = %s for update",
            (tenant_id, provider),
        ).fetchone()
        integration_id = conn.execute(
            """
            insert into integrations (tenant_id, provider, oauth_tokens, status, sync_health)
            values (%s, %s, %s, 'connected', %s::jsonb)
            on conflict (tenant_id, provider) do update
              set oauth_tokens = excluded.oauth_tokens,
                  status = 'connected',
                  sync_health = coalesce(integrations.sync_health, '{}'::jsonb)
                                || excluded.sync_health
            returning id
            """,
            (tenant_id, provider, encrypted, Jsonb(health)),
        ).fetchone()[0]
        audit(
            conn,
            "system",
            None,
            f"{provider}_connected",
            "integration",
            integration_id,
            before={"provider": provider, "status": previous[1]} if previous else None,
            after={"provider": provider, "status": "connected", "source": "connect_sandbox"},
        )


def connect_qbo(tenant_id: UUID) -> str:
    """Store the sandbox company's connection. Returns the realm it connected."""

    refresh_token = _require("E2E_QBO_REFRESH_TOKEN")
    realm_id = _require("E2E_QBO_SANDBOX_REALM_ID")
    payload: dict[str, Any] = qbo._request_tokens(
        {"grant_type": "refresh_token", "refresh_token": refresh_token}, "refresh"
    )
    _store(tenant_id, "qbo", qbo._encrypted_tokens(payload, realm_id=realm_id))
    return realm_id


def connect_gmail(tenant_id: UUID) -> str:
    """Store the test mailbox's connection. Returns the scopes it was granted."""

    refresh_token = _require("E2E_GMAIL_TEST_REFRESH_TOKEN")
    address = _require("E2E_GMAIL_TEST_ADDRESS")
    payload = gmail._request_tokens(
        {"grant_type": "refresh_token", "refresh_token": refresh_token}, "refresh"
    )
    # A too-narrow grant is stored as `status = 'error'` by the callback so the
    # sync-health screen can explain it. Here it is a hard stop instead: the
    # point of this script is a connection the live specs can actually use, and
    # a half-connected row would make them fail confusingly rather than skip.
    absent = gmail.missing_scopes(payload)
    if absent:
        raise SandboxConnectError(
            f"the {address} grant is missing required scope(s): {', '.join(absent)}. "
            "Re-mint E2E_GMAIL_TEST_REFRESH_TOKEN approving every requested permission."
        )
    # Google returns no refresh_token on a refresh, only on first consent.
    tokens = gmail._tokens_to_store(payload, previous={"refresh_token": refresh_token})
    _store(tenant_id, "gmail", encrypt_tokens(tokens))
    return str(payload.get("scope", ""))


def _probe_qbo() -> str:
    payload = qbo._request_tokens(
        {"grant_type": "refresh_token", "refresh_token": _require("E2E_QBO_REFRESH_TOKEN")},
        "refresh",
    )
    # Intuit is the only one of the two that says how long the grant has left,
    # in seconds. That number is what the sandbox-grants loop watches.
    days = int(payload.get("x_refresh_token_expires_in", 0)) // 86_400
    return f"grant live, {days} days left"


def _probe_gmail() -> str:
    payload = gmail._request_tokens(
        {
            "grant_type": "refresh_token",
            "refresh_token": _require("E2E_GMAIL_TEST_REFRESH_TOKEN"),
        },
        "refresh",
    )
    absent = gmail.missing_scopes(payload)
    if absent:
        raise SandboxConnectError(f"missing scope(s): {', '.join(absent)}")
    # Google reports no expiry for a refresh token, only for the access token it
    # just minted, so a clean exchange with the full scope set is the whole answer.
    return "grant live, scopes complete"


def check_grants() -> int:
    """Report each sandbox grant's health without touching the database.

    The failure issue #171 was filed for is silent: a refresh token sits in
    Doppler and in the GH secret long after the provider stops honouring it, and
    the first anyone hears of it is a red `services.spec.ts` plus two live specs
    that quietly self-skip. Asking the provider is the only way to know, so this
    exchanges each token and reports every provider even when an earlier one is
    already dead. Returns a process exit code.
    """

    failures = 0
    for provider, probe in (("qbo", _probe_qbo), ("gmail", _probe_gmail)):
        try:
            print(f"+ {provider:6} {probe()}")
        except Exception as exc:  # noqa: BLE001 - one dead grant must not hide the rest
            failures += 1
            print(f"! {provider:6} grant DEAD — {exc}")
    return 1 if failures else 0


def _existing_nylas_grant(client: httpx.Client, email: str) -> str | None:
    """The grant_id of an already-provisioned Nylas grant for `email`, if any.

    `create_agent_account`'s own comment (`connectors/nylas.py`) called
    `/v3/connect/custom` "idempotent on retry", but three separate sandbox CI
    runs with the same fixed `E2E_NYLAS_LOCAL_PART` each consumed a fresh
    grant and hit the org's quota (#190) — that claim doesn't hold in
    practice, so this looks the grant up first instead of trusting a repeat
    POST to dedupe it. `email` and `grant_status` are both real server-side
    filters on `GET /v3/grants` (confirmed live against the sandbox org),
    so this is a narrow, cheap lookup rather than a full-list-and-filter.
    """

    grants = nylas._list_data(
        client.get(
            "/v3/grants", params={"email": email, "grant_status": "valid", "limit": 1}
        ),
        "grant lookup",
    )
    for grant in grants:
        grant_id = grant.get("id") or grant.get("grant_id")
        if isinstance(grant_id, str):
            return grant_id
    return None


def connect_nylas(tenant_id: UUID) -> str:
    """Reuse the sandbox's Nylas-hosted agent mailbox grant, creating it only
    if none exists yet. Returns the email connected.
    """

    local_part = os.environ.get("E2E_NYLAS_LOCAL_PART", "keptcash-e2e")
    email = f"{local_part}@{nylas._agent_domain()}"
    try:
        with nylas._client(timeout=60.0) as client:
            grant_id = _existing_nylas_grant(client, email)
            if grant_id is None:
                data = nylas._data(
                    client.post(
                        "/v3/connect/custom",
                        json={
                            "provider": "nylas",
                            "name": "Accounts receivable",
                            "settings": {"email": email},
                        },
                    ),
                    "agent account creation",
                )
                grant_id = data.get("id") or data.get("grant_id")
    except (OAuthConfigurationError, OAuthRequestError, httpx.HTTPError) as exc:
        # A lookup failure hard-fails here rather than falling back to create:
        # silently falling back is the exact behavior that burned through the
        # org's grant quota in the first place (#190).
        raise SandboxConnectError(f"Nylas agent account creation failed: {exc}") from exc

    if not isinstance(grant_id, str):
        raise SandboxConnectError("Nylas agent account response omitted an id")
    grant = {"grant_id": grant_id, "email": email, "kind": "agent", "provider": "nylas"}
    # services.spec.ts:98 reads sync_health.email straight off the row, exactly
    # as the OAuth callback (`nylas._save_grant`) sets it — this script must not
    # drift from that shape (see module docstring).
    _store(
        tenant_id,
        "nylas",
        encrypt_tokens(grant),
        extra_health={"kind": "agent", "email": email, "mail_provider": "nylas"},
    )
    return email


def seed_gmail_case(tenant_id: UUID, gmail_address: str) -> UUID:
    """Seed the one case `email-loop.spec.ts` needs: AWAITING_APPROVAL, with a
    draft communication and a billing contact pointed at the connected Gmail
    test mailbox.

    Contacts have no sync path yet in this codebase, so this row can never
    appear on its own — `email-loop.spec.ts` used to describe it as a manual,
    one-time insert. It is only safe to call once `connect_gmail` has actually
    stored a working connection for `gmail_address`: the test's send loop
    delivers a real email to whatever mailbox this contact names.
    """

    invoice_number = "E2E-GMAIL-1"
    draft_body = (
        f"Subject: Invoice {invoice_number} is 14 days overdue\n\n"
        "Hi, a friendly reminder that this invoice is past due. Could you let "
        "us know when to expect payment?"
    )
    with tenant_connection(tenant_id) as conn:
        customer_id = conn.execute(
            """
            insert into customers (tenant_id, qbo_id, name, synced_at)
            values (%s, 'e2e-gmail-sandbox', 'E2E Gmail Sandbox Co', now())
            returning id
            """,
            (tenant_id,),
        ).fetchone()[0]
        conn.execute(
            """
            insert into contacts (tenant_id, customer_id, email, is_billing)
            values (%s, %s, %s, true)
            """,
            (tenant_id, customer_id, gmail_address),
        )
        invoice_id = conn.execute(
            """
            insert into invoices (tenant_id, customer_id, qbo_id, number, amount_cents,
                                   balance_cents, issued_date, due_date, status, synced_at)
            values (%s, %s, 'e2e-gmail-invoice', %s, 12300, 12300,
                    current_date - 44, current_date - 14, 'Open', now())
            returning id
            """,
            (tenant_id, customer_id, invoice_number),
        ).fetchone()[0]
        case_id = conn.execute(
            """
            insert into collection_cases (tenant_id, invoice_id, state, blocker_type,
                                           blocker_confidence)
            values (%s, %s, 'AWAITING_APPROVAL', 'forgetfulness', 0.8)
            returning id
            """,
            (tenant_id, invoice_id),
        ).fetchone()[0]
        conn.execute(
            """
            insert into communications (tenant_id, case_id, direction, draft_body)
            values (%s, %s, 'outbound', %s)
            """,
            (tenant_id, case_id, draft_body),
        )
    return case_id


def main() -> None:
    if os.environ.get("QBO_ENVIRONMENT") == "production":
        raise SystemExit("Refusing to connect while QBO_ENVIRONMENT=production")

    if "--check" in sys.argv[1:]:
        raise SystemExit(check_grants())

    tenant_id = _dev_tenant()
    realm_id = connect_qbo(tenant_id)
    print(f"+ qbo connected     tenant {tenant_id} realm {realm_id}")
    scopes = connect_gmail(tenant_id)
    print(f"+ gmail connected   tenant {tenant_id} scopes {scopes}")
    gmail_address = _require("E2E_GMAIL_TEST_ADDRESS")
    case_id = seed_gmail_case(tenant_id, gmail_address)
    print(f"+ gmail case seeded tenant {tenant_id} case {case_id}")
    print(f"E2E_GMAIL_CASE_ID={case_id}")
    # Ordered last: an org-wide Nylas grant-quota failure here (seen live on
    # this branch — see PR #188) must not also block the QBO/Gmail specs,
    # which don't depend on Nylas at all.
    email = connect_nylas(tenant_id)
    print(f"+ nylas connected   tenant {tenant_id} email {email}")


if __name__ == "__main__":
    main()
