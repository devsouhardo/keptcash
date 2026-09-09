"""Coverage for `python -m app.connect_sandbox --check`.

The point of `--check` is that a grant the provider has stopped honouring is
reported *before* CI goes red for it (issue #171), so the behaviour that has to
hold is the unhappy one: a refused exchange names the provider and exits
non-zero. It touches no database on purpose — the loop that watches expiry runs
it from a laptop or a cron, not from a seeded stack.
"""

from __future__ import annotations

import httpx
import pytest

GRANT_ENV = {
    "QBO_ENVIRONMENT": "sandbox",
    "QBO_CLIENT_ID": "qbo-client",
    "QBO_CLIENT_SECRET": "qbo-secret",
    "GOOGLE_CLIENT_ID": "google-client",
    "GOOGLE_CLIENT_SECRET": "google-secret",
    "E2E_QBO_REFRESH_TOKEN": "qbo-refresh",
    "E2E_GMAIL_TEST_REFRESH_TOKEN": "gmail-refresh",
    "E2E_GMAIL_TEST_ADDRESS": "keptcash.test@gmail.com",
}

GMAIL_SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly "
    "https://www.googleapis.com/auth/gmail.send "
    "https://www.googleapis.com/auth/gmail.modify"
)


def _responds(status: int, payload: dict[str, object]) -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(status, json=payload))


@pytest.fixture(autouse=True)
def _grant_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in GRANT_ENV.items():
        monkeypatch.setenv(name, value)


def test_check_reports_days_left_when_both_grants_are_live(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from app import connect_sandbox

    monkeypatch.setattr(
        "app.connectors.qbo._http_transport",
        _responds(200, {"access_token": "a", "refresh_token": "r", "expires_in": 3600,
                        "x_refresh_token_expires_in": 8_640_000}),
    )
    monkeypatch.setattr(
        "app.connectors.gmail._http_transport",
        _responds(200, {"access_token": "a", "expires_in": 3600, "scope": GMAIL_SCOPES}),
    )

    assert connect_sandbox.check_grants() == 0
    out = capsys.readouterr().out
    assert "qbo    grant live, 100 days left" in out
    assert "gmail  grant live" in out


def test_check_names_the_dead_grant_and_exits_non_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The #171 shape: Intuit has rotated the token out from under Doppler."""

    from app import connect_sandbox

    monkeypatch.setattr(
        "app.connectors.qbo._http_transport",
        _responds(400, {"error": "invalid_grant"}),
    )
    monkeypatch.setattr(
        "app.connectors.gmail._http_transport",
        _responds(200, {"access_token": "a", "expires_in": 3600, "scope": GMAIL_SCOPES}),
    )

    assert connect_sandbox.check_grants() == 1
    out = capsys.readouterr().out
    assert "! qbo" in out and "DEAD" in out
    # The healthy provider is still reported, so one dead grant does not hide the rest.
    assert "+ gmail" in out
