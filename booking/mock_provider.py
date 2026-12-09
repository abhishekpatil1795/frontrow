import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Literal
from uuid import UUID, uuid4

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from booking.config import validate_secrets
from booking.payment import PROVIDER_TOKEN, signature

from booking.provider_store import (
    deliveries, due_deliveries, initialize, payments, record_delivery, settings, storage, upsert,
)

CALLBACK = os.getenv("CALLBACK_URL", "http://app:3000/webhooks/payment")
POLL_SECONDS = float(os.getenv("PROVIDER_POLL_SECONDS", "0.1"))
log = logging.getLogger(__name__)


async def deliver():
    async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
        while True:
            try:
                for delivery in await run_in_threadpool(due_deliveries):
                    raw = delivery["raw"].encode()
                    try:
                        response = await client.post(
                            CALLBACK, content=raw,
                            headers={"Content-Type": "application/json", "X-Signature": signature(raw)},
                        )
                        delivered = response.is_success
                    except httpx.HTTPError:
                        delivered = False
                    await run_in_threadpool(record_delivery, delivery["id"], delivered)
            except OperationalError:
                log.warning("Mock provider database temporarily unavailable", exc_info=True)
                await asyncio.sleep(1)
            await asyncio.sleep(POLL_SECONDS)


@asynccontextmanager
async def lifespan(_):
    validate_secrets()
    await run_in_threadpool(initialize)
    task = asyncio.create_task(deliver())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


app = FastAPI(title="Mock payment provider", lifespan=lifespan)


def authorize(x_provider_token: str = Header("")):
    import hmac
    if not hmac.compare_digest(x_provider_token.encode(), PROVIDER_TOKEN.encode()):
        raise HTTPException(403, "Invalid provider token")


def read(db, order_id, *, lock=False):
    statement = select(payments).where(payments.c.id == str(order_id))
    if lock:
        statement = statement.with_for_update()
    payment = db.execute(statement).mappings().one_or_none()
    if not payment:
        raise HTTPException(404, "Payment not found")
    return dict(payment)


def create_payment(order_id):
    with storage() as db:
        db.execute(upsert(payments).values(id=str(order_id), status="pending").on_conflict_do_nothing())
        payment = read(db, order_id)
        delay = db.execute(select(settings.c.initiation_delay).where(settings.c.id == 1)).scalar_one()
    return payment, delay


@app.get("/health")
def health():
    return {"ok": True}


@app.put("/payments/{order_id}", dependencies=[Depends(authorize)])
async def create(order_id: UUID):
    payment, delay = await run_in_threadpool(create_payment, order_id)
    if delay:
        await asyncio.sleep(delay)
    return payment


@app.get("/payments/{order_id}", dependencies=[Depends(authorize)])
def get(order_id: UUID):
    with storage() as db:
        return read(db, order_id)


@app.put("/payments/{order_id}/refund", dependencies=[Depends(authorize)])
def refund(order_id: UUID):
    with storage() as db:
        if read(db, order_id, lock=True)["status"] != "succeeded":
            raise HTTPException(409, "Payment has not succeeded")
        db.execute(payments.update().where(payments.c.id == str(order_id)).values(refunded=1))
        return read(db, order_id)


class Simulation(BaseModel):
    status: Literal["pending", "succeeded", "failed"]
    delay: float = Field(default=0, ge=0, le=60)
    copies: int = Field(default=1, ge=0, le=20)


@app.post("/control/{order_id}", dependencies=[Depends(authorize)])
def simulate(order_id: UUID, simulation: Simulation):
    event_id = uuid4()
    with storage() as db:
        payment = read(db, order_id, lock=True)
        if simulation.status != "pending":
            if payment["status"] not in {"pending", simulation.status}:
                raise HTTPException(409, "Terminal provider status is immutable")
            db.execute(payments.update().where(payments.c.id == str(order_id))
                       .values(status=simulation.status))
        raw = json.dumps({"event_id": str(event_id), "order_id": str(order_id),
                          "status": simulation.status})
        due = time.time() + simulation.delay
        if simulation.copies:
            db.execute(deliveries.insert(), [{"due": due, "raw": raw}] * simulation.copies)
    return {"event_id": event_id}


@app.put("/control-initiation-delay", dependencies=[Depends(authorize)])
def delay_initiation(seconds: float = Query(ge=0, le=30)):
    with storage() as db:
        db.execute(settings.update().where(settings.c.id == 1).values(initiation_delay=seconds))
    return {"seconds": seconds}
