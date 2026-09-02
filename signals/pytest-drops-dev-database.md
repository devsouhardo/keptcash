---
kind: signal
category: friction
frequency: 1
sources:
  - backend/tests/test_migrate.py#L32-L49
  - evidence/issue-44-live-sync.md
domain: [qbo-sync, foundation-chain]
status: actioned
---

`uv run pytest` **destroys the local dev database.** `backend/tests/test_migrate.py` defines an
`autouse=True` fixture `clean_db` that calls `_reset_schema()` before *and* after every test in
that file, and `_reset_schema()` runs `drop schema public cascade` against `DATABASE_URL` —
which defaults to `postgresql://app:app@localhost:5433/keptcash`, the same database
`scripts/dev-local.sh up` serves. There is no separate test database.

Consequences: every full test run wipes seeded dev users (`app.seed_dev` must be re-run), all
synced QBO data, and — the expensive one — the `integrations` row holding the **encrypted QBO
OAuth tokens**. Re-establishing that costs a human round trip through Intuit's consent screen,
because the agent will not type an account password.

Found the hard way during the [[qbo-sync]] loop's first run: #44's live sandbox evidence
(29 customers / 31 invoices, `status=connected`) was verified at 03:27, then a routine
`uv run pytest` at 03:32 re-applied all four migrations against an empty schema and left
`integrations` at 0 rows. The evidence in `evidence/issue-44-live-sync.md` is still accurate for
the run it describes; the database state behind it is simply gone.

This directly threatens **#45**, whose acceptance criterion is a live sandbox sync filling
invoices *and* payments: the natural order of work (connect -> sync -> run the suite -> open the
PR) destroys the connection before the PR is written.

Workaround until fixed: connect and capture live evidence **after** the last full test run, or
point tests at a separate database via `DATABASE_URL`.

Candidate fixes (not chosen yet): give the suite its own database (`keptcash_test`) and refuse to
run when `DATABASE_URL` names the dev db; or narrow `test_migrate.py` to a disposable schema
instead of `public`.

## Timeline
2026-09-02 | qbo-sync loop, first run — root-caused after the connected sandbox integration and
all synced rows vanished between the #44 verification and the #45 probe.
2026-09-02 | fixed — PR #78 (commit 52fec30) added `tests/conftest.py`, redirecting
`DATABASE_URL` to a dedicated `<dev db>_test` created on first use, with `TEST_DATABASE_URL`
refusing to name the dev database and a self-healing migration fixture so module order no longer
matters. Verified: seeded users survive a full run. It reproduced once more before landing — the
#45 branch predated the fix and wiped the dev db a second time, costing another human Intuit
consent round trip.
