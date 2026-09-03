---
kind: signal
category: bug
frequency: 1
sources:
  - frontend/app/(app)/integrations/SyncNowButton.tsx
  - backend/app/main.py
domain: [foundation-chain, l2-case-engine]
status: open
---

The FastAPI app has no CORS middleware. Any browser-side call from `localhost:3000` to
`localhost:8000` that carries an `Authorization` header is preflighted and refused
(`No 'Access-Control-Allow-Origin' header`). Server components are unaffected (they call the
API from Node), which is why every M1 screen renders. But `SyncNowButton` (#14) does a client-side
`POST /integrations/qbo/sync` through `useApi()` and therefore fails in a real browser with
"Failed to fetch"; its e2e only asserts the button's visibility, never clicks it.

Found while building #23: the approve/reject calls hit the same wall. #23 sidesteps it with a
Next.js server action (`approvals/actions.ts`), which is also the better shape (token stays
server-side). Fix for the sync button: either the same server-action pattern, or
`CORSMiddleware` in `main.py` with the web origin from env, and an e2e that actually clicks it.

## Timeline
2026-09-03 | found during #23 (approval UI); #23 shipped with a server action instead
