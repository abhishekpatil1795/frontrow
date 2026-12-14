"""HTTP entry point for the private, IAM-protected Cloud Run maintenance service."""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from booking.config import validate_secrets
from booking.db import engine, sql
from booking.worker import run_tick


@asynccontextmanager
async def lifespan(_):
    validate_secrets()
    yield


app = FastAPI(title="Frontrow maintenance", docs_url=None, redoc_url=None,
              openapi_url=None, lifespan=lifespan)


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/tick")
def tick():
    with engine.connect() as lock:
        acquired = sql(lock, "SELECT pg_try_advisory_lock(238102028)").scalar_one()
        if not acquired:
            return {"ok": True, "ran": False}
        try:
            # A brief HTTP request can wake the free-allowance service. The database
            # retains all work across idle instance suspension.
            run_tick(maintenance=True)
        finally:
            sql(lock, "SELECT pg_advisory_unlock(238102028)")
    return {"ok": True, "ran": True}
