---
kind: signal
category: friction
frequency: 3
sources:
  - https://github.com/ledgercross-team/ai-cash-recovery/actions/runs/33472912326/job/99746136714
  - https://github.com/ledgercross-team/ai-cash-recovery/actions/runs/33477872280/job/99760835182
  - https://github.com/ledgercross-team/ai-cash-recovery/actions/runs/33655229439/job/100332009978
domain: [foundation-chain]
status: open
---

The `e2e` GitHub Actions job intermittently reports failure from its `Post Run astral-sh/setup-uv@v5`
step ("Pruning cache..." then `##[error]The process '/opt/hostedtoolcache/uv/0.12.8/x86_64/uv'
failed with exit code 2"), several minutes after the actual Playwright tests already ran and
passed. It is a post-job cache-pruning cleanup failure, not a test failure — `grep -i
"passed|failed"` on the raw job log each time showed the real Playwright assertions (`2 passed`)
completed cleanly before the unrelated error.

Seen twice across 7 CI runs during the foundation-chain loop (PRs #68 and #71). Both times,
`gh run rerun <run_id> --failed` produced a clean green rerun with no code changes. Treat a red
`e2e` check with this exact signature as a rerun candidate before assuming a real regression —
but always confirm via the raw log (`gh run view <id> --job <id> --log`) that the Playwright
tests themselves passed, don't just rerun blindly.

## Timeline
2026-09-01 | PR #68 (issue #1) — first sighting, rerun fixed it
2026-09-01 | PR #71 (issue #43) — second sighting, rerun fixed it
2026-09-02 | PR #97 (issue #18) — third sighting (uv 0.12.9), Playwright green in the raw log, rerun
