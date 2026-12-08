import asyncio
import json
import os
import sqlite3
import time
from contextlib import asynccontextmanager, contextmanager
from typing import Literal
from uuid import UUID, uuid4

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

from booking.payment import PROVIDER_TOKEN, signature

PATH = os.getenv("PROVIDER_DB", "/data/provider.sqlite")
CALLBACK = os.getenv("CALLBACK_URL", "http://app:3000/webhooks/payment")


@contextmanager
def storage():
    db = sqlite3.connect(PATH, timeout=5, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    finally:
        db.close()


async def deliver():
    async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
        while True:
            with storage() as db:
                pending = db.execute(
                    "SELECT * FROM deliveries WHERE due <= ? ORDER BY due, id LIMIT 50",
                    (time.time(),),
                ).fetchall()
            for delivery in pending:
                raw = delivery["raw"].encode()
                try:
                    response = await client.post(
                        CALLBACK, content=raw,
                        headers={"Content-Type": "application/json", "X-Signature": signature(raw)},
                    )
                    delivered = response.is_success
                except httpx.HTTPError:
                    delivered = False
                with storage() as db:
                    if delivered:
                        db.execute("DELETE FROM deliveries WHERE id = ?", (delivery["id"],))
                    else:
                        db.execute("UPDATE deliveries SET due = ? WHERE id = ?",
                                   (time.time() + 1, delivery["id"]))
            await asyncio.sleep(0.1)


@asynccontextmanager
async def lifespan(_):
    with storage() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS payments (
            id text PRIMARY KEY, status text NOT NULL, refunded integer NOT NULL DEFAULT 0)""")
        db.execute("""CREATE TABLE IF NOT EXISTS deliveries (
            id integer PRIMARY KEY, due real NOT NULL, raw text NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS deliveries_due ON deliveries(due, id)")
        db.execute("""CREATE TABLE IF NOT EXISTS settings (
            id integer PRIMARY KEY, initiation_delay real NOT NULL)""")
        db.execute("INSERT OR IGNORE INTO settings VALUES (1, 0)")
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


def read(db, order_id):
    payment = db.execute("SELECT * FROM payments WHERE id = ?", (str(order_id),)).fetchone()
    if not payment:
        raise HTTPException(404, "Payment not found")
    return dict(payment)


@app.get("/health")
def health():
    return {"ok": True}


@app.put("/payments/{order_id}", dependencies=[Depends(authorize)])
async def create(order_id: UUID):
    with storage() as db:
        db.execute("INSERT OR IGNORE INTO payments (id, status) VALUES (?, 'pending')",
                   (str(order_id),))
        payment = read(db, order_id)
        delay = db.execute("SELECT initiation_delay FROM settings WHERE id = 1").fetchone()[0]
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
        if read(db, order_id)["status"] != "succeeded":
            raise HTTPException(409, "Payment has not succeeded")
        db.execute("UPDATE payments SET refunded = 1 WHERE id = ?", (str(order_id),))
        return read(db, order_id)


class Simulation(BaseModel):
    status: Literal["pending", "succeeded", "failed"]
    delay: float = Field(default=0, ge=0, le=60)
    copies: int = Field(default=1, ge=0, le=20)


@app.post("/control/{order_id}", dependencies=[Depends(authorize)])
def simulate(order_id: UUID, simulation: Simulation):
    event_id = uuid4()
    with storage() as db:
        payment = read(db, order_id)
        if simulation.status != "pending":
            if payment["status"] not in {"pending", simulation.status}:
                raise HTTPException(409, "Terminal provider status is immutable")
            db.execute("UPDATE payments SET status = ? WHERE id = ?",
                       (simulation.status, str(order_id)))
        raw = json.dumps({"event_id": str(event_id), "order_id": str(order_id),
                          "status": simulation.status})
        due = time.time() + simulation.delay
        db.executemany("INSERT INTO deliveries (due, raw) VALUES (?, ?)",
                       [(due, raw)] * simulation.copies)
    return {"event_id": event_id}


@app.put("/control-initiation-delay", dependencies=[Depends(authorize)])
def delay_initiation(seconds: float = Query(ge=0, le=30)):
    with storage() as db:
        db.execute("UPDATE settings SET initiation_delay = ? WHERE id = 1", (seconds,))
    return {"seconds": seconds}
