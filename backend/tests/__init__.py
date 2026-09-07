"""Makes `tests` a package so each module is imported exactly once.

Without this file pytest puts `backend/tests/` on `sys.path` and loads
`conftest.py` as the top-level module `conftest`, while `test_dev_db_isolation.py`
(and the `tests.fake_llm` / `tests.test_diagnose` imports elsewhere) load the same
files again under their dotted names. Two module objects, two executions.

For `conftest.py` that is not cosmetic: its body redirects `DATABASE_URL` to a
dedicated test database, and a second execution re-derives the name from the
value it just wrote — pointing the suite at an unmigrated `<db>_test_test`
(60 `UndefinedTable` errors on a fresh machine), or aborting collection outright
when `TEST_DATABASE_URL` is set.
"""
