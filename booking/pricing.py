from fastapi import HTTPException

from booking.catalog import MEALS
from booking.db import sql


def quote(db, order, meal, promo):
    if order["checkout_started_at"] and order["pricing"] is not None:
        if order["meal"] != meal or order["pricing"].get("promo") != promo:
            raise HTTPException(409, "Checkout already started with different options")
        return order["pricing"]
    tickets = sql(db, "SELECT COALESCE(sum(unit_paise),0) FROM order_seats WHERE order_id=:id",
                  id=order["id"]).scalar_one()
    snacks = MEALS[meal]
    gross = tickets + snacks
    discount = 0
    if promo:
        rule = sql(db, """
            SELECT * FROM promos WHERE code=:code AND expires_at > clock_timestamp() FOR UPDATE
        """, code=promo).mappings().one_or_none()
        if not rule:
            raise HTTPException(409, "Promotion is unavailable")
        used = sql(db, """
            SELECT count(*) AS total, count(*) FILTER (WHERE user_id=:user) AS personal
            FROM promo_uses WHERE code=:code
        """, user=order["user_id"], code=promo).mappings().one()
        if used["total"] >= rule["total_limit"] or used["personal"] >= rule["user_limit"]:
            raise HTTPException(409, "Promotion limit reached")
        discount = (gross * rule["value"] // 100 if rule["kind"] == "percent" else min(gross, rule["value"]))
    # Demo listed prices already include the fee and GST, so the advertised
    # price stays stable. Allocate the discount against the inclusive total.
    gst = (gross - discount) * 18 // 118
    snack_tax = gst * snacks // gross if gross else 0
    fee = min(max(0, tickets - gst + snack_tax), 1000)
    ticket_net = tickets - fee - gst + snack_tax
    snack_net = snacks - snack_tax
    return {"tickets": ticket_net, "meal": snack_net, "fee": fee, "gst": gst,
            "discount": discount, "total": gross - discount, "promo": promo}
