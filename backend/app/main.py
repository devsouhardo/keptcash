from fastapi import Depends, FastAPI

from .audit import router as audit_router
from .auth import CurrentUser, current_user
from .connectors.gmail import router as gmail_router
from .connectors.qbo import router as qbo_router
from .db import db_ok
from .webhooks import router as webhook_router

app = FastAPI(title="Keptcash API")
app.include_router(audit_router)
app.include_router(qbo_router)
app.include_router(gmail_router)
app.include_router(webhook_router)


@app.get("/healthz")
def healthz() -> dict:
    """Liveness + db reachability. e2e asserts db == 'up' against the real stack."""
    return {"ok": True, "db": "up" if db_ok() else "down"}


@app.get("/me")
def me(user: CurrentUser = Depends(current_user)) -> dict[str, str]:  # noqa: B008
    """Return the verified identity for the dashboard's request context."""

    return {
        "tenant_id": str(user.tenant_id),
        "user_id": str(user.id),
        "clerk_user_id": user.clerk_user_id,
        "email": user.email,
        "clerk_role": user.clerk_role,
    }
