from datetime import timedelta, timezone
from hashlib import sha256
from hmac import compare_digest, new
from io import BytesIO
from typing import Annotated
from uuid import UUID, uuid4

import qrcode
from qrcode.image.svg import SvgPathImage
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from booking.auth import JWT_SECRET, identity
from booking.db import engine, sql

router = APIRouter()
User = Annotated[dict, Depends(identity)]


def issue(db, order_id):
    ticket = uuid4()
    signature = new(JWT_SECRET.encode(), f"frontrow-ticket:{ticket}:{order_id}".encode(), sha256).hexdigest()
    sql(db, """
        INSERT INTO tickets (order_id,id,signature) VALUES (:order,:ticket,:signature)
        ON CONFLICT (order_id) DO NOTHING
    """, order=order_id, ticket=ticket, signature=signature)


def owner_ticket(user_id, order_id):
    with engine.begin() as db:
        order = sql(db, """
            SELECT status,refund_due FROM orders WHERE id=:id AND user_id=:user FOR NO KEY UPDATE
        """, id=order_id, user=user_id).mappings().one_or_none()
        if not order or order["status"] != "CONFIRMED" or order["refund_due"]:
            raise HTTPException(404, "An active ticket was not found")
        issue(db, order_id)
        return dict(sql(db, """
            SELECT id,signature,issued_at,used_at FROM tickets WHERE order_id=:id
        """, id=order_id).mappings().one())


@router.get("/orders/{order_id}/ticket")
def ticket(order_id: UUID, user: User):
    record = owner_ticket(user["id"], order_id)
    return {"code": f"{record['id']}.{record['signature']}", "used_at": record["used_at"],
            "issued_at": record["issued_at"]}


@router.get("/orders/{order_id}/ticket/qr")
def ticket_qr(order_id: UUID, user: User):
    record = ticket(order_id, user)
    stream = BytesIO()
    qrcode.make(record["code"], image_factory=SvgPathImage).save(stream)
    return Response(stream.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "private, no-store"})


class Scan(BaseModel):
    code: str = Field(max_length=110)


@router.post("/staff/scan")
def scan(payload: Scan, user: User):
    try:
        key, signature = payload.code.split(".", 1)
        ticket_id = UUID(key)
    except ValueError:
        raise HTTPException(404, "Ticket not found") from None
    with engine.begin() as db:
        allowed = sql(db, "SELECT is_admin OR is_staff FROM users WHERE id=:user", user=user["id"]).scalar_one_or_none()
        if not allowed:
            raise HTTPException(403, "Staff access required")
        record = sql(db, """
            SELECT o.id, o.status, o.refund_due, t.signature
            FROM tickets t JOIN orders o ON o.id=t.order_id WHERE t.id=:ticket
            FOR NO KEY UPDATE OF o
        """, ticket=ticket_id).mappings().one_or_none()
        if not record or not compare_digest(signature.encode(), record["signature"].encode()):
            raise HTTPException(404, "Ticket not found")
        if record["status"] != "CONFIRMED" or record["refund_due"]:
            raise HTTPException(409, "Ticket is no longer active")
        used = sql(db, """
            UPDATE tickets SET used_at=clock_timestamp(), scanned_by=:user
            WHERE id=:ticket AND used_at IS NULL RETURNING used_at
        """, ticket=ticket_id, user=user["id"]).scalar_one_or_none()
    return {"order_id": record["id"], "status": "admitted" if used else "already_used"}


def ics_text(value):
    return str(value).replace("\\", "\\\\").replace("\r", "").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")


@router.get("/orders/{order_id}/calendar.ics")
def calendar(order_id: UUID, user: User):
    with engine.connect() as db:
        record = sql(db, """
            SELECT t.name, v.name AS venue, v.district, sc.starts_at, t.duration_minutes, o.created_at
            FROM orders o JOIN screenings sc ON sc.event_id=o.event_id
            JOIN show_titles t ON t.id=sc.title_id JOIN venues v ON v.id=sc.venue_id
            WHERE o.id=:id AND o.user_id=:user AND o.status='CONFIRMED' AND NOT o.refund_due
        """, id=order_id, user=user["id"]).mappings().one_or_none()
    if not record:
        raise HTTPException(404, "An active scheduled booking was not found")
    def stamp(value):
        return value.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    body = "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Frontrow//Booking//EN", "BEGIN:VEVENT", f"UID:{order_id}@frontrow",
        "DTSTAMP:" + stamp(record["created_at"]), "DTSTART:" + stamp(record["starts_at"]),
        "DTEND:" + stamp(record["starts_at"] + timedelta(minutes=record["duration_minutes"])),
        "SUMMARY:" + ics_text(record["name"]), "LOCATION:" + ics_text(record["venue"] + ", " + record["district"]),
        "END:VEVENT", "END:VCALENDAR", "",
    ])
    return Response(body, media_type="text/calendar", headers={"Content-Disposition": 'attachment; filename="frontrow.ics"'})
