import hashlib
import hmac
import os
from typing import Literal
from uuid import UUID

import httpx
from pydantic import BaseModel

from booking.config import secret
from booking.db import engine, sql
from booking.realtime import publish_seats
from booking.tickets import issue
from booking.orders import (MAX_EVENT_SEATS, database_time, event_seat_count, lock_order, lock_seats,
                            notify, order_seats, release)

PROVIDER_URL = os.getenv("PROVIDER_URL", "http://provider:3101")
PROVIDER_TOKEN = secret("PROVIDER_TOKEN")
WEBHOOK_SECRET = secret("WEBHOOK_SECRET").encode()


class ProviderEvent(BaseModel):
    event_id: UUID
    order_id: UUID
    status: Literal["pending", "succeeded", "failed"]


def signature(raw):
    return hmac.new(WEBHOOK_SECRET, raw, hashlib.sha256).hexdigest()


def provider(method, path, *, json=None):
    try:
        response = httpx.request(
            method, PROVIDER_URL + path, headers={"X-Provider-Token": PROVIDER_TOKEN},
            json=json, timeout=2.0, trust_env=False,
        )
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError):
        return None


def expire_locked(db, order, now):
    changed = sql(db, """
        UPDATE orders SET status = 'EXPIRED',
            next_reconcile_at = CASE WHEN checkout_started_at IS NOT NULL THEN :now END
        WHERE id = :id AND status = 'PENDING_PAYMENT' AND expires_at <= :now
    """, id=order["id"], now=now).rowcount
    if changed:
        release(db, order)
        notify(db, order["id"], "EXPIRED")


def resolve(db, order, payment_status):
    if not order["checkout_started_at"] or order["refund_due"] or payment_status == "pending":
        return
    if order["payment_resolved_at"]:
        if payment_status != "succeeded" or not order["reconciliation_stopped"]:
            return
        sql(db, """
            UPDATE orders SET payment_resolved_at=NULL, reconciliation_stopped=false, reconcile_attempts=0
            WHERE id=:id AND reconciliation_stopped
        """, id=order["id"])
    if payment_status == "succeeded":
        sql(db, "SELECT id FROM users WHERE id=:user FOR NO KEY UPDATE", user=order["user_id"])
    seats = order_seats(db, order)
    event = order["event_id"]
    order_id = order["id"]
    lock_seats(db, event, seats)
    now = database_time(db)

    if payment_status == "failed":
        status = "EXPIRED" if order["cancelled_at"] else "FAILED"
    else:
        allowed = event_seat_count(db, order["user_id"], event, now, order_id) + len(seats) <= MAX_EVENT_SEATS
        try:
            with db.begin_nested():
                confirmed = sql(db, """
                    INSERT INTO confirmed_seats (event_id, seat_id, order_id)
                    SELECT s.event_id, s.id, :order
                    FROM seats AS s
                    WHERE s.event_id = :event AND s.id = ANY(:seats)
                      AND :eligible = true
                      AND NOT EXISTS (SELECT 1 FROM screenings sc WHERE sc.event_id = :event AND sc.starts_at <= :now)
                      AND (s.held_order_id = :order OR s.expires_at IS NULL OR s.expires_at <= :now)
                    ORDER BY s.id ON CONFLICT (event_id, seat_id) DO NOTHING
                """, event=event, seats=seats, order=order_id, now=now,
                     eligible=allowed and order["cancelled_at"] is None)
                if confirmed.rowcount != len(seats):
                    raise AllocationLost
        except AllocationLost:
            sql(db, """
                UPDATE orders SET status = 'EXPIRED', refund_due = true, next_reconcile_at = :now, reconcile_attempts = 0
                WHERE id = :id AND status IN ('PENDING_PAYMENT', 'EXPIRED')
                  AND payment_resolved_at IS NULL
            """, id=order_id, now=now)
            release(db, order)
            notify(db, order_id, "EXPIRED")
            return
        sql(db, """
            UPDATE seats SET held_order_id = NULL, expires_at = NULL
            WHERE event_id = :event AND id = ANY(:seats)
        """, event=event, seats=seats)
        status = "CONFIRMED"

    sql(db, """
        UPDATE orders SET status = :status, payment_resolved_at = :now
        WHERE id = :id AND status IN ('PENDING_PAYMENT', 'EXPIRED')
          AND payment_resolved_at IS NULL
    """, status=status, id=order_id, now=now)
    release(db, order)
    if status == "CONFIRMED":
        issue(db, order_id)
    notify(db, order_id, status)


class AllocationLost(Exception):
    pass


def webhook(event):
    with engine.begin() as db:
        order = lock_order(db, event.order_id)
        if not order or order["payment_kind"] != "mock" or not order["checkout_started_at"]:
            return False
        inserted = sql(db, """
            INSERT INTO provider_events (event_id, order_id, status)
            VALUES (:event, :id, :status) ON CONFLICT DO NOTHING
        """, event=event.event_id, id=event.order_id, status=event.status)
        if inserted.rowcount:
            resolve(db, order, event.status)
    if inserted.rowcount and event.status != "pending":
        publish_seats(order["event_id"])
    return True


def acknowledge_refund(order_id):
    with engine.begin() as db:
        changed = sql(db, """
            UPDATE orders SET status = 'REFUNDED', refund_due = false,
                              payment_resolved_at = clock_timestamp()
            WHERE id = :id AND status IN ('EXPIRED','CONFIRMED') AND refund_due
        """, id=order_id)
        if changed.rowcount:
            notify(db, order_id, "REFUNDED")



def stop_unpaid(order_id):
    with engine.begin() as db:
        sql(db, """
            UPDATE orders SET payment_resolved_at=clock_timestamp(), reconciliation_stopped=true
            WHERE id=:id AND status='EXPIRED' AND NOT refund_due AND payment_resolved_at IS NULL
        """, id=order_id)
