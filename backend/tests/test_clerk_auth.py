import base64
import os
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jose import jwt

from app.auth import reset_auth_caches
from app.main import app
from app.migrate import run
from app.tenancy import admin_connection

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@localhost:5433/keptcash")


def _db_reachable() -> bool:
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=2) as conn:
            conn.execute("select 1")
        return True
    except psycopg.Error:
        return False


pytestmark = pytest.mark.skipif(
    not _db_reachable(),
    reason=f"DATABASE_URL ({DATABASE_URL}) is unreachable; start it with scripts/dev-local.sh up",
)


def _base64url(value: int) -> str:
    byte_length = (value.bit_length() + 7) // 8
    return base64.urlsafe_b64encode(value.to_bytes(byte_length, "big")).rstrip(b"=").decode()


@pytest.fixture
def clerk_fixture(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_numbers = private_key.public_key().public_numbers()
    jwks = {
        "keys": [
            {
                "kty": "RSA",
                "kid": "local-test-key",
                "use": "sig",
                "alg": "RS256",
                "n": _base64url(public_numbers.n),
                "e": _base64url(public_numbers.e),
            }
        ]
    }
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    issuer = "https://local-test.clerk.accounts.dev"
    authorized_party = "http://testserver"
    monkeypatch.setenv("CLERK_SECRET_KEY", "sk_test_local_only")
    monkeypatch.setenv("CLERK_FRONTEND_API_URL", issuer)
    monkeypatch.setenv("CLERK_AUTHORIZED_PARTIES", authorized_party)
    monkeypatch.setenv("CLERK_JWKS_URL", f"{issuer}/.well-known/jwks.json")
    reset_auth_caches()

    return {
        "private_pem": private_pem,
        "jwks": jwks,
        "issuer": issuer,
        "authorized_party": authorized_party,
        "clerk_user_id": f"user_{uuid4().hex}",
        "clerk_org_id": f"org_{uuid4().hex}",
        "email": f"collector-{uuid4().hex}@example.test",
    }


def _token(
    fixture: dict[str, object],
    *,
    clerk_user_id: str | None = None,
    clerk_org_id: str | None = None,
    issuer: str | None = None,
    expires_at: datetime | None = None,
    azp: str | None = None,
    tampered: bool = False,
    nested_org_claim: bool = False,
    role: str = "staff",
) -> str:
    claims: dict[str, object] = {
        "sub": clerk_user_id or fixture["clerk_user_id"],
        "iss": issuer or fixture["issuer"],
        "exp": expires_at or datetime.now(UTC) + timedelta(minutes=5),
        "iat": datetime.now(UTC),
        "azp": azp or fixture["authorized_party"],
    }
    if nested_org_claim:
        # Clerk's real, current default session token nests org claims under a
        # compact "o" object with an unprefixed role ("admin", not "org:admin").
        claims["o"] = {"id": clerk_org_id or fixture["clerk_org_id"], "rol": role}
    else:
        claims["org_id"] = clerk_org_id or fixture["clerk_org_id"]
        claims["org_role"] = f"org:{role}"
    token = jwt.encode(
        claims,
        fixture["private_pem"],
        algorithm="RS256",
        headers={"kid": "local-test-key"},
    )
    if tampered:
        replacement = "A" if token[-1] != "A" else "B"
        token = f"{token[:-1]}{replacement}"
    return token


@pytest.fixture
def tenant_and_role(clerk_fixture: dict[str, object]) -> tuple[UUID, UUID]:
    run(DATABASE_URL)
    tenant_id = uuid4()
    role_id = uuid4()
    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, clerk_org_id, name) values (%s, %s, %s)",
            (tenant_id, clerk_fixture["clerk_org_id"], "Clerk Auth Test Tenant"),
        )
        conn.execute(
            """
            insert into roles (id, tenant_id, clerk_role, name, rank)
            values (%s, %s, %s, %s, %s)
            """,
            (role_id, tenant_id, "org:staff", "staff", 10),
        )

    yield tenant_id, role_id

    with admin_connection() as conn:
        conn.execute("delete from users where tenant_id = %s", (tenant_id,))
        conn.execute("delete from roles where tenant_id = %s", (tenant_id,))
        # audit_log is append-only (issue #5); its rows FK-reference tenants,
        # so the tenant row outlives the test too. Each test uses a fresh
        # random tenant, so this is inert leftover data, not a correctness issue.


def test_valid_clerk_session_provisions_mirror_once(
    monkeypatch: pytest.MonkeyPatch,
    clerk_fixture: dict[str, object],
    tenant_and_role: tuple[UUID, UUID],
) -> None:
    backend_calls = 0
    jwks_calls = 0

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        nonlocal backend_calls, jwks_calls
        request = httpx.Request("GET", url)
        if url == os.environ["CLERK_JWKS_URL"]:
            jwks_calls += 1
            return httpx.Response(200, json=clerk_fixture["jwks"], request=request)
        assert url == f"https://api.clerk.com/v1/users/{clerk_fixture['clerk_user_id']}"
        backend_calls += 1
        return httpx.Response(
            200,
            json={
                "id": clerk_fixture["clerk_user_id"],
                "primary_email_address_id": "email_1",
                "email_addresses": [{"id": "email_1", "email_address": clerk_fixture["email"]}],
            },
            request=request,
        )

    monkeypatch.setattr("app.auth.httpx.get", fake_get)
    token = _token(clerk_fixture)

    with TestClient(app) as client:
        first = client.get("/me", headers={"Authorization": f"Bearer {token}"})
        second = client.get("/me", cookies={"__session": token})

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["tenant_id"] == str(tenant_and_role[0])
    assert first.json()["clerk_user_id"] == clerk_fixture["clerk_user_id"]
    assert first.json()["email"] == clerk_fixture["email"]
    assert backend_calls == 1
    assert jwks_calls == 1

    with admin_connection() as conn:
        mirror_count = conn.execute(
            "select count(*) from users where tenant_id = %s and clerk_user_id = %s",
            (tenant_and_role[0], clerk_fixture["clerk_user_id"]),
        ).fetchone()[0]
        audit_count = conn.execute(
            """
            select count(*) from audit_log
            where tenant_id = %s and action = %s and entity_type = %s
            """,
            (tenant_and_role[0], "user_mirror_provisioned", "user"),
        ).fetchone()[0]
    assert mirror_count == 1
    assert audit_count == 1


def test_valid_clerk_session_with_nested_org_claim(
    monkeypatch: pytest.MonkeyPatch,
    clerk_fixture: dict[str, object],
    tenant_and_role: tuple[UUID, UUID],
) -> None:
    """Real Clerk session tokens nest org claims under "o": {"id", "rol"} with an
    unprefixed role, not the flat org_id/org_role claims used elsewhere in this
    file. A token shaped like Clerk's actual default output must still work."""

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        request = httpx.Request("GET", url)
        if url == os.environ["CLERK_JWKS_URL"]:
            return httpx.Response(200, json=clerk_fixture["jwks"], request=request)
        return httpx.Response(
            200,
            json={
                "id": clerk_fixture["clerk_user_id"],
                "primary_email_address_id": "email_1",
                "email_addresses": [{"id": "email_1", "email_address": clerk_fixture["email"]}],
            },
            request=request,
        )

    monkeypatch.setattr("app.auth.httpx.get", fake_get)
    token = _token(clerk_fixture, nested_org_claim=True)

    with TestClient(app) as client:
        response = client.get("/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json()["tenant_id"] == str(tenant_and_role[0])


def test_clerk_builtin_member_role_maps_to_staff(
    monkeypatch: pytest.MonkeyPatch,
    clerk_fixture: dict[str, object],
    tenant_and_role: tuple[UUID, UUID],
) -> None:
    """Production Clerk instances without the custom-roles add-on only issue
    org:admin and org:member; member is our staff rank."""

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        request = httpx.Request("GET", url)
        if url == os.environ["CLERK_JWKS_URL"]:
            return httpx.Response(200, json=clerk_fixture["jwks"], request=request)
        return httpx.Response(
            200,
            json={
                "id": clerk_fixture["clerk_user_id"],
                "primary_email_address_id": "email_1",
                "email_addresses": [{"id": "email_1", "email_address": clerk_fixture["email"]}],
            },
            request=request,
        )

    monkeypatch.setattr("app.auth.httpx.get", fake_get)
    token = _token(clerk_fixture, nested_org_claim=True, role="member")

    with TestClient(app) as client:
        response = client.get("/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json()["clerk_role"] == "org:staff"


def test_first_sign_in_from_unknown_org_provisions_tenant(
    monkeypatch: pytest.MonkeyPatch,
    clerk_fixture: dict[str, object],
    tenant_and_role: tuple[UUID, UUID],
) -> None:
    """An organization from OUR Clerk instance (the JWT verified against our JWKS)
    that has no tenant row yet — created before the webhook existed, or the
    webhook never fired — is provisioned on first sign-in, roles included."""
    new_org = f"org_{uuid4().hex[:24]}"

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        request = httpx.Request("GET", url)
        if url == os.environ["CLERK_JWKS_URL"]:
            return httpx.Response(200, json=clerk_fixture["jwks"], request=request)
        if url.endswith(f"/v1/organizations/{new_org}"):
            return httpx.Response(200, json={"id": new_org, "name": "Acme Ltd"}, request=request)
        return httpx.Response(
            200,
            json={
                "id": clerk_fixture["clerk_user_id"],
                "primary_email_address_id": "email_1",
                "email_addresses": [{"id": "email_1", "email_address": clerk_fixture["email"]}],
            },
            request=request,
        )

    monkeypatch.setattr("app.auth.httpx.get", fake_get)
    token = _token(clerk_fixture, clerk_org_id=new_org, nested_org_claim=True, role="admin")

    with TestClient(app) as client:
        response = client.get("/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    with admin_connection() as conn:
        tenant = conn.execute(
            "select id, name from tenants where clerk_org_id = %s", (new_org,)
        ).fetchone()
        assert tenant is not None and tenant[1] == "Acme Ltd"
        roles = conn.execute(
            "select clerk_role, rank from roles where tenant_id = %s order by rank", (tenant[0],)
        ).fetchall()
    assert roles == [("org:staff", 10), ("org:manager", 20), ("org:admin", 30)]
    assert response.json()["tenant_id"] == str(tenant[0])


@pytest.mark.parametrize(
    "token_kwargs",
    [
        {"expires_at": datetime.now(UTC) - timedelta(minutes=1)},
        {"issuer": "https://wrong-issuer.example"},
        {"tampered": True},
        {"clerk_org_id": "org_unknown"},
        {"azp": "https://untrusted.example"},
    ],
    ids=["expired", "wrong-issuer", "tampered-signature", "unknown-org", "wrong-azp"],
)
def test_invalid_clerk_sessions_return_401(
    monkeypatch: pytest.MonkeyPatch,
    clerk_fixture: dict[str, object],
    tenant_and_role: tuple[UUID, UUID],
    token_kwargs: dict[str, object],
) -> None:
    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        request = httpx.Request("GET", url)
        if url == os.environ["CLERK_JWKS_URL"]:
            return httpx.Response(200, json=clerk_fixture["jwks"], request=request)
        return httpx.Response(200, json={"email_addresses": []}, request=request)

    monkeypatch.setattr("app.auth.httpx.get", fake_get)
    token = _token(clerk_fixture, **token_kwargs)

    response = TestClient(app).get("/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401


def test_missing_clerk_session_returns_401(tenant_and_role: tuple[UUID, UUID]) -> None:
    response = TestClient(app).get("/me")

    assert response.status_code == 401
