from fastapi import FastAPI

from .db import db_ok

app = FastAPI(title="AI Cash Recovery API")


@app.get("/healthz")
def healthz() -> dict:
    """Liveness + db reachability. e2e asserts db == 'up' against the real stack."""
    return {"ok": True, "db": "up" if db_ok() else "down"}
