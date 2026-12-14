import os
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from booking.auth import identity
from booking.db import engine, sql
from booking.orders import database_time, lock_order

router = APIRouter()
User = Annotated[dict, Depends(identity)]
CUTOFF = int(os.getenv("REFUND_CUTOFF_HOURS", "2"))


@router.post("/orders/{order_id}/refund", status_code=202)
def request_refund(order_id: UUID, user: User):
    with engine.begin() as db:
        order = lock_order(db, order_id)
        if not order or order["user_id"] != user["id"]:
            raise HTTPException(404, "Order not found")
        if order["refund_requested_at"]:
            return {"order_id": order_id, "status": "REFUNDED" if order["status"] == "REFUNDED" else "REQUESTED"}
        if order["status"] != "CONFIRMED":
            raise HTTPException(409, "Only confirmed bookings can be refunded")
        now = database_time(db)
        eligible = sql(db, """
            SELECT EXISTS (
                SELECT 1 FROM screenings WHERE event_id=:event
                AND starts_at >= :now + make_interval(hours => :cutoff)
            ) AND NOT EXISTS (SELECT 1 FROM tickets WHERE order_id=:id AND used_at IS NOT NULL)
        """, event=order["event_id"], now=now, cutoff=CUTOFF, id=order_id).scalar_one()
        if not eligible:
            raise HTTPException(409, "The refund window has closed or the ticket has been used")
        sql(db, """
            UPDATE orders SET refund_requested_at=:now, refund_due=true,
                reconcile_attempts=0, next_reconcile_at=:now WHERE id=:id
        """, now=now, id=order_id)
    return {"order_id": order_id, "status": "REQUESTED"}
