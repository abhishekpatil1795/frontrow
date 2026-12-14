import hashlib
import json
import os
from datetime import timedelta
from uuid import uuid4

from booking import pricing, waitlist
from booking.db import engine, rows, sql

HOLD_SECONDS = int(os.getenv("HOLD_SECONDS", "300"))
MAX_SEATS = int(os.getenv("MAX_SEATS_PER_USER", "6"))
MAX_EVENT_SEATS = int(os.getenv("MAX_CONFIRMED_SEATS_PER_USER_PER_EVENT", "6"))
MAX_IP_EVENT_HOLDS = int(os.getenv("MAX_LIVE_HOLDS_PER_IP_PER_EVENT", "24"))


def database_time(db):
    return sql(db, "SELECT clock_timestamp()").scalar_one()


def lock_seats(db, event_id, seat_ids):
    return sql(db, """
        SELECT id FROM seats
        WHERE event_id = :event AND id = ANY(:seats)
        ORDER BY id FOR NO KEY UPDATE
    """, event=event_id, seats=seat_ids).scalars().all()


def lock_order(db, order_id):
    return sql(db, "SELECT * FROM orders WHERE id = :id FOR NO KEY UPDATE", id=order_id
               ).mappings().one_or_none()


def order_seats(db, order):
    return sql(db, """
        SELECT seat_id FROM order_seats WHERE order_id = :id ORDER BY seat_id
    """, id=order["id"]).scalars().all()


def notify(db, order_id, kind):
    sql(db, """
        INSERT INTO notifications (order_id, kind) VALUES (:id, :kind)
        ON CONFLICT DO NOTHING
    """, id=order_id, kind=kind)


def release(db, order):
    sql(db, """
        UPDATE seats SET held_order_id = NULL, expires_at = NULL
        WHERE event_id = :event AND held_order_id = :order
    """, event=order["event_id"], order=order["id"])


def event_seat_count(db, user_id, event_id, now, excluded_order=None):
    return sql(db, """
        SELECT (
            SELECT count(*) FROM confirmed_seats c JOIN orders o ON o.id=c.order_id
            WHERE c.event_id=:event AND o.user_id=:user
        ) + (
            SELECT count(*) FROM seats s JOIN orders o ON o.id=s.held_order_id
            WHERE s.event_id=:event AND o.user_id=:user AND s.expires_at > :now
              AND o.id IS DISTINCT FROM :excluded
        )
    """, user=user_id, event=event_id, now=now, excluded=excluded_order).scalar_one()


def hold(db, user_id, event_id, seats, hold_ip):
    if len(seats) > MAX_SEATS:
        return 409, {"detail": "Seat hold limit exceeded"}
    # Reject a visible conflict before joining the allocation locks. The
    # conditional UPDATE below still decides which requests can allocate.
    visible = sql(db, """
        SELECT count(*) AS found, count(*) FILTER (
            WHERE (s.expires_at IS NULL OR s.expires_at <= statement_timestamp())
              AND c.order_id IS NULL
        ) AS free
        FROM seats s LEFT JOIN confirmed_seats c ON c.event_id=s.event_id AND c.seat_id=s.id
        WHERE s.event_id=:event AND s.id=ANY(:seats)
    """, event=event_id, seats=seats).mappings().one()
    if visible["found"] != len(seats):
        return 404, {"detail": "Seat not found"}
    if visible["free"] != len(seats):
        return 409, {"detail": "One or more seats are unavailable"}
    sql(db, "SELECT id FROM users WHERE id = :user FOR NO KEY UPDATE", user=user_id)
    waitlist.lock_inventory(db, event_id)
    sql(db, "SELECT pg_advisory_xact_lock(hashtextextended(:quota, 0))",
        quota=f"hold-ip:{event_id}:{hold_ip}")
    if len(lock_seats(db, event_id, seats)) != len(seats):
        return 404, {"detail": "Seat not found"}
    now = database_time(db)
    screening = sql(db, "SELECT starts_at FROM screenings WHERE event_id=:event", event=event_id
                    ).scalar_one_or_none()
    if screening and screening <= now:
        return 409, {"detail": "This screening has already started."}
    held = sql(db, """
        SELECT count(*) FROM seats AS s JOIN orders AS o ON o.id = s.held_order_id
        WHERE o.user_id = :user AND s.expires_at > :now
    """, user=user_id, now=now).scalar_one()
    if held + len(seats) > MAX_SEATS:
        return 409, {"detail": "Seat hold limit exceeded"}

    if event_seat_count(db, user_id, event_id, now) + len(seats) > MAX_EVENT_SEATS:
        return 409, {"detail": "Per-event seat limit exceeded"}
    ip_seats = sql(db, """
        SELECT count(*) FROM seats s JOIN orders o ON o.id=s.held_order_id
        WHERE s.event_id=:event AND o.hold_ip=:ip AND s.expires_at > :now
    """, event=event_id, ip=hold_ip, now=now).scalar_one()
    if ip_seats + len(seats) > MAX_IP_EVENT_HOLDS:
        return 409, {"detail": "Per-event seat hold limit reached for this network"}

    if not waitlist.protect(db, event_id, user_id, len(seats)):
        return 409, {"detail": "Seats are reserved for the waitlist"}

    order_id = uuid4()
    expires = now + timedelta(seconds=HOLD_SECONDS)
    if screening:
        expires = min(expires, screening)
    sql(db, """
        INSERT INTO orders (id, user_id, event_id, created_at, expires_at, hold_ip)
        VALUES (:order, :user, :event, :now, :expires, :ip)
    """, order=order_id, user=user_id, event=event_id, now=now, expires=expires, ip=hold_ip)
    sql(db, """
        INSERT INTO order_seats (order_id, event_id, seat_id, unit_paise)
        SELECT :order, s.event_id, s.id, COALESCE(sc.ticket_paise, 0) *
            CASE s.seat_class WHEN 'premium' THEN 120 WHEN 'recliner' THEN 150 ELSE 100 END / 100
        FROM seats s LEFT JOIN screenings sc ON sc.event_id=s.event_id
        WHERE s.event_id=:event AND s.id=ANY(:seats)
    """, order=order_id, event=event_id, seats=seats)
    claimed = sql(db, """
        UPDATE seats AS s SET held_order_id = :order, expires_at = :expires
        WHERE s.event_id = :event AND s.id = ANY(:seats)
          AND (s.expires_at IS NULL OR s.expires_at <= :now)
          AND NOT EXISTS (SELECT 1 FROM confirmed_seats AS c
                          WHERE c.event_id = s.event_id AND c.seat_id = s.id)
    """, order=order_id, expires=expires, event=event_id, seats=seats, now=now)
    if claimed.rowcount != len(seats):
        raise SeatConflict
    waitlist.complete(db, event_id, user_id, order_id)
    ticket_total = sql(db, "SELECT sum(unit_paise) FROM order_seats WHERE order_id=:id",
                       id=order_id).scalar_one()
    return 201, {"order_id": str(order_id), "expires_at": expires.isoformat(),
                 "seat_ids": seats, "ticket_total_paise": ticket_total}


class SeatConflict(Exception):
    pass


def checkout(db, user_id, order_id, meal, payment_kind, promo=None):
    order = lock_order(db, order_id)
    if not order or order["user_id"] != user_id:
        return 404, {"detail": "Order not found"}
    seats = order_seats(db, order)
    lock_seats(db, order["event_id"], seats)
    now = database_time(db)
    if order["checkout_started_at"] and order["meal"] != meal:
        return 409, {"detail": "This order has already started checkout with a different meal."}
    ticket = sql(db, "SELECT ticket_paise FROM screenings WHERE event_id=:event", event=order["event_id"]
                 ).scalar_one_or_none()
    if payment_kind == "stripe" and ticket is None:
        return 409, {"detail": "This event is unavailable for hosted checkout."}
    from fastapi import HTTPException
    try:
        breakdown = pricing.quote(db, order, meal, promo)
    except HTTPException as error:
        return error.status_code, {"detail": error.detail}
    total = breakdown["total"]
    if payment_kind == "stripe" and total < 50:
        return 409, {"detail": "The total is below the gateway minimum"}
    payment_kind = order["payment_kind"] if order["checkout_started_at"] else payment_kind
    started = sql(db, """
        UPDATE orders SET checkout_started_at = COALESCE(checkout_started_at, :now),
                          next_reconcile_at = COALESCE(next_reconcile_at, :now),
                          meal = CASE WHEN checkout_started_at IS NULL THEN :meal ELSE meal END,
                          total_paise = CASE WHEN checkout_started_at IS NULL THEN :total ELSE total_paise END,
                          payment_kind = CASE WHEN checkout_started_at IS NULL THEN :kind ELSE payment_kind END,
                          pricing = COALESCE(pricing, CAST(:pricing AS jsonb))
        WHERE id = :id AND status = 'PENDING_PAYMENT' AND expires_at > :now
          AND NOT EXISTS (
            SELECT 1 FROM order_seats AS os
            JOIN seats AS s ON (s.event_id, s.id) = (os.event_id, os.seat_id)
            WHERE os.order_id = :id AND
                (s.held_order_id IS DISTINCT FROM :id OR s.expires_at <= :now)
          )
    """, id=order_id, now=now, meal=meal, total=total, kind=payment_kind, pricing=json.dumps(breakdown))
    if not started.rowcount:
        return 409, {"detail": "Order has no active hold"}
    if promo and not order["checkout_started_at"]:
        sql(db, "INSERT INTO promo_uses VALUES (:promo,:order,:user)",
            promo=promo, order=order_id, user=user_id)
    return 202, {"order_id": str(order_id), "status": "PENDING_PAYMENT", "payment_kind": payment_kind,
                 "total_paise": order["total_paise"] if order["checkout_started_at"] else total, "pricing": breakdown}


def idempotent(user, operation, key, payload, action):
    request_hash = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    params = {"user": user, "op": operation, "key": key}
    with engine.begin() as db:
        sql(db, "LOCK TABLE idempotency IN ROW EXCLUSIVE MODE")
        archived = sql(db, """
            SELECT request_hash, status_code, body FROM idempotency_archive
            WHERE user_id = :user AND operation = :op AND key = :key
        """, **params).mappings().one_or_none()
        if archived:
            return replay(archived, request_hash)
        inserted = sql(db, """
            INSERT INTO idempotency (user_id, operation, key, request_hash)
            VALUES (:user, :op, :key, :digest) ON CONFLICT DO NOTHING
        """, **params, digest=request_hash)
        if not inserted.rowcount:
            record = sql(db, """
                SELECT request_hash, status_code, body FROM idempotency
                WHERE user_id = :user AND operation = :op AND key = :key
            """, **params).mappings().one()
            return replay(record, request_hash)

        try:
            with db.begin_nested():
                status, body = action(db)
        except SeatConflict:
            status, body = 409, {"detail": "At least one seat is unavailable"}
        stored = sql(db, """
            UPDATE idempotency SET status_code = :status, body = CAST(:body AS jsonb)
            WHERE user_id = :user AND operation = :op AND key = :key
            RETURNING body
        """, **params, status=status, body=json.dumps(body)).scalar_one()
        return status, stored


def replay(record, request_hash):
    if record["request_hash"] != request_hash:
        return 409, {"detail": "Idempotency key already used with another request"}
    return record["status_code"], record["body"]


def cancel(db, user_id, order_id):
    order = lock_order(db, order_id)
    if not order or order["user_id"] != user_id:
        return 404, {"detail": "Order not found"}
    lock_seats(db, order["event_id"], order_seats(db, order))
    now = database_time(db)
    updated = sql(db, """
        UPDATE orders SET status = 'EXPIRED', cancelled_at = :now,
            next_reconcile_at = CASE WHEN checkout_started_at IS NOT NULL THEN :now END
        WHERE id = :id AND status = 'PENDING_PAYMENT' AND expires_at > :now
    """, id=order_id, now=now)
    if not updated.rowcount:
        return 409, {"detail": "Order has no active hold"}
    release(db, order)
    notify(db, order_id, "EXPIRED")
    return 200, {"status": "EXPIRED"}


def history(db, user_id, *, before=None, before_id=None, order_id=None, limit=50):
    return rows(db, """
        SELECT o.id, o.event_id, o.created_at, o.expires_at, o.meal, o.total_paise, o.checkout_started_at, o.refund_due, o.pricing, e.name AS title,
            l.column_count, sc.starts_at,
            CASE WHEN o.status = 'PENDING_PAYMENT' AND o.expires_at <= clock_timestamp()
                THEN 'EXPIRED' ELSE o.status END AS status,
            array_agg(os.seat_id ORDER BY os.seat_id) AS seat_ids
        FROM orders o JOIN order_seats os ON os.order_id = o.id JOIN events e ON e.id = o.event_id JOIN layouts l ON l.id=e.layout_id
        LEFT JOIN screenings sc ON sc.event_id=e.id
        WHERE o.user_id = :user
          AND (CAST(:order_id AS uuid) IS NULL OR o.id=:order_id)
          AND (CAST(:before AS timestamptz) IS NULL OR (o.created_at,o.id) < (:before,:before_id))
        GROUP BY o.id, e.name, l.column_count, sc.starts_at ORDER BY o.created_at DESC, o.id DESC LIMIT :limit
    """, user=user_id, before=before, before_id=before_id, order_id=order_id, limit=limit)
