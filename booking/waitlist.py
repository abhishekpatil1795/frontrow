import os
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from booking.auth import identity
from booking.db import engine, rows, sql

router = APIRouter()
User = Annotated[dict, Depends(identity)]
CLAIM_SECONDS = int(os.getenv("WAITLIST_CLAIM_SECONDS", "180"))


def lock_inventory(db, event):
    sql(db, "SELECT pg_advisory_xact_lock(hashtextextended(:key,0))", key=f"waitlist:{event}")


def open_seats(db, event):
    return sql(db, """
        SELECT count(*) FROM seats s
        WHERE s.event_id=:event AND (s.expires_at IS NULL OR s.expires_at <= statement_timestamp())
          AND NOT EXISTS (SELECT 1 FROM confirmed_seats c WHERE c.event_id=:event AND c.seat_id=s.id)
    """, event=event).scalar_one()


def offered(db, event, user=None):
    return sql(db, """
        SELECT count(*) FROM waitlist WHERE event_id=:event AND claim_order_id IS NULL
          AND offered_until > statement_timestamp() AND user_id IS DISTINCT FROM :user
    """, event=event, user=user).scalar_one()


def assign(db, event):
    available = open_seats(db, event) - offered(db, event)
    if available <= 0:
        return
    sql(db, """
        WITH head AS (
            SELECT id FROM waitlist
            WHERE event_id=:event AND offered_until IS NULL AND claim_order_id IS NULL
            ORDER BY joined_at,id LIMIT :capacity
        )
        UPDATE waitlist w SET offered_until=statement_timestamp() + make_interval(secs => :seconds)
        FROM head WHERE w.id=head.id
    """, event=event, capacity=available, seconds=CLAIM_SECONDS)


def protect(db, event, user, count):
    # Allocation remains in orders.hold. Offers reserve capacity for their
    # owners without creating a second path to a seat or a confirmation.
    waiting = sql(db, "SELECT EXISTS(SELECT 1 FROM waitlist WHERE event_id=:event AND claim_order_id IS NULL)",
                  event=event).scalar_one()
    if not waiting:
        return True
    assign(db, event)
    return count <= open_seats(db, event) - offered(db, event, user)


def complete(db, event, user, order):
    sql(db, """
        UPDATE waitlist SET claim_order_id=:order WHERE event_id=:event AND user_id=:user
          AND claim_order_id IS NULL AND offered_until > statement_timestamp()
    """, event=event, user=user, order=order)


@router.post("/events/{event_id}/waitlist", status_code=202)
def join(event_id: int, user: User):
    with engine.begin() as db:
        lock_inventory(db, event_id)
        active = sql(db, """
            SELECT EXISTS(
                SELECT 1 FROM screenings WHERE event_id=:event AND starts_at > statement_timestamp()
            )
        """, event=event_id).scalar_one()
        if not active:
            raise HTTPException(404, "Upcoming screening not found")
        if open_seats(db, event_id) > offered(db, event_id):
            raise HTTPException(409, "Seats are available now")
        sql(db, """
            INSERT INTO waitlist(event_id,user_id) VALUES (:event,:user)
            ON CONFLICT (event_id,user_id) DO UPDATE
              SET joined_at=clock_timestamp(), offered_until=NULL, offer_notified_at=NULL
              WHERE waitlist.claim_order_id IS NULL AND waitlist.offered_until <= statement_timestamp()
        """, event=event_id, user=user["id"])
    return status(event_id, user)


@router.get("/events/{event_id}/waitlist")
def status(event_id: int, user: User):
    with engine.connect() as db:
        item = sql(db, """
            SELECT offered_until, claim_order_id, CASE
              WHEN claim_order_id IS NOT NULL THEN 'CLAIMED'
              WHEN offered_until > statement_timestamp() THEN 'OFFERED'
              WHEN offered_until IS NOT NULL THEN 'EXPIRED'
              ELSE 'WAITING' END AS status
            FROM waitlist WHERE event_id=:event AND user_id=:user
        """, event=event_id, user=user["id"]).mappings().one_or_none()
    return dict(item) if item else {"status": "NOT_JOINED"}


def advance():
    with engine.connect() as db:
        events = rows(db, """
            SELECT DISTINCT w.event_id FROM waitlist w JOIN screenings sc ON sc.event_id=w.event_id
            WHERE w.offered_until IS NULL AND w.claim_order_id IS NULL AND sc.starts_at > now()
            ORDER BY w.event_id LIMIT 20
        """)
    for event in events:
        with engine.begin() as db:
            lock_inventory(db, event["event_id"])
            assign(db, event["event_id"])
