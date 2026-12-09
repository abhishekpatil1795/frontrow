import hashlib
import hmac
import json
import os
import re
import time
from uuid import UUID

import httpx

from booking.db import engine, sql
from booking.orders import lock_order
from booking.payment import acknowledge_refund, resolve, stop_unpaid
from booking.realtime import publish_seats

KEY = os.getenv("STRIPE_SECRET_KEY")
WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET")
ORIGIN = (os.getenv("PUBLIC_SITE_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
ENABLED = bool(KEY and WEBHOOK_SECRET and ORIGIN)


def stripe(method, path, *, data=None, params=None, idempotency_key=None):
    if not KEY:
        return None
    headers = {"Authorization": f"Bearer {KEY}"}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    try:
        response = httpx.request(method, "https://api.stripe.com/v1" + path,
                                 headers=headers, data=data, params=params, timeout=8, trust_env=False)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError):
        return None


def active_order(order_id, user_id):
    with engine.connect() as db:
        return sql(db, """
            SELECT o.*, e.name FROM orders o JOIN events e ON e.id = o.event_id
            WHERE o.id=:id AND o.user_id=:user AND o.payment_kind='stripe'
            AND o.checkout_started_at IS NOT NULL AND o.status='PENDING_PAYMENT'
            AND o.expires_at > clock_timestamp() AND o.total_paise > 0
        """, id=order_id, user=user_id).mappings().one_or_none()


def checkout_link(order):
    if not ENABLED:
        return None
    order_id = str(order["id"])
    if order["gateway_session"]:
        session = stripe("GET", "/checkout/sessions/" + order["gateway_session"])
    else:
        session = stripe(
            "POST", "/checkout/sessions",
            idempotency_key=f"frontrow-checkout-{order_id}",
            data={
                "mode": "payment", "client_reference_id": order_id,
                "metadata[order_id]": order_id,
                "line_items[0][quantity]": "1",
                "line_items[0][price_data][currency]": "inr",
                "line_items[0][price_data][unit_amount]": str(order["total_paise"]),
                "line_items[0][price_data][product_data][name]": f"Frontrow · {order['name']}",
                "success_url": f"{ORIGIN}/?payment={order_id}",
                "cancel_url": f"{ORIGIN}/?payment={order_id}&cancelled=1",
            },
        )
    if not session or session.get("status") != "open" or not session.get("url"):
        return None
    with engine.begin() as db:
        updated = sql(db, """
            UPDATE orders SET gateway_session=:session_id
            WHERE id=:id AND status='PENDING_PAYMENT' AND expires_at > clock_timestamp()
              AND (gateway_session IS NULL OR gateway_session=:session_id)
            RETURNING id
        """, id=order["id"], session_id=session["id"]).scalar_one_or_none()
    return session["url"] if updated else None


def authentic_event(raw, header):
    if not WEBHOOK_SECRET:
        return None
    parts = [part.split("=", 1) for part in header.split(",") if "=" in part]
    timestamps = [value for key, value in parts if key == "t"]
    if len(timestamps) != 1 or not timestamps[0].isdigit():
        return None
    timestamp = timestamps[0]
    if len(timestamp) > 12 or abs(time.time() - int(timestamp)) > 300:
        return None
    expected = hmac.new(WEBHOOK_SECRET.encode(), timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected.encode(), value.encode()) for key, value in parts if key == "v1"):
        return None
    try:
        event = json.loads(raw)
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


def apply_session(session, outcome, event_id=None):
    try:
        order_id = UUID(session["metadata"]["order_id"])
        session_id = session["id"]
    except (KeyError, ValueError, TypeError, AttributeError):
        return False
    if not isinstance(session_id, str) or not re.fullmatch(r"cs_[a-zA-Z0-9_]+", session_id):
        return False
    with engine.begin() as db:
        order = lock_order(db, order_id)
        if not order or order["payment_kind"] != "stripe" or not order["checkout_started_at"]:
            return False
        if (session.get("client_reference_id") != str(order_id) or
                session.get("currency") != "inr" or session.get("amount_total") != order["total_paise"] or
                order["gateway_session"] not in {None, session_id}):
            return False
        if event_id:
            first = sql(db, """
                INSERT INTO stripe_events VALUES (:event,:id) ON CONFLICT DO NOTHING
            """, event=event_id, id=order_id)
            if not first.rowcount:
                return True
        if order["gateway_session"] is None:
            sql(db, "UPDATE orders SET gateway_session=:session_id WHERE id=:id",
                session_id=session_id, id=order_id)
        resolve(db, order, outcome)
    if outcome != "pending":
        publish_seats(order["event_id"])
    return True


def webhook(event):
    kind = event.get("type")
    if kind not in {"checkout.session.completed", "checkout.session.async_payment_succeeded",
                    "checkout.session.async_payment_failed", "checkout.session.expired"}:
        return True
    event_id = event.get("id")
    data = event.get("data")
    session = data.get("object") if isinstance(data, dict) else None
    if not isinstance(event_id, str) or not isinstance(session, dict):
        return False
    if session.get("payment_status") == "paid":
        outcome = "succeeded"
    elif kind in {"checkout.session.async_payment_failed", "checkout.session.expired"}:
        outcome = "failed"
    else:
        outcome = "pending"
    return apply_session(session, outcome, event_id)


def reconcile(row):
    if not row["gateway_session"]:
        if row["past_grace"]:
            stop_unpaid(row["id"])
        return
    session = stripe("GET", "/checkout/sessions/" + row["gateway_session"])
    if not session:
        return
    if row["refund_due"]:
        payment = session.get("payment_intent")
        if not payment:
            return
        refunds = stripe("GET", "/refunds", params={"payment_intent": payment, "limit": 100})
        if not refunds:
            return
        records = refunds.get("data", [])
        successful = sum(refund.get("amount", 0) for refund in records
                         if refund.get("status") == "succeeded")
        amount = session.get("amount_total")
        if amount and successful >= amount:
            acknowledge_refund(row["id"])
            return
        if not amount or refunds.get("has_more") or any(
                refund.get("status") in {"pending", "requires_action"} for refund in records):
            return
        failed = sum(refund.get("status") in {"failed", "canceled"} for refund in records)
        refunded = stripe(
            "POST", "/refunds", data={"payment_intent": payment, "amount": amount - successful},
            idempotency_key=f"frontrow-refund-{row['id']}-{failed}-{successful}",
        )
        if refunded and refunded.get("status") == "succeeded":
            acknowledge_refund(row["id"])
        return
    if row["status"] == "EXPIRED" and session.get("status") == "open":
        path = "/checkout/sessions/" + row["gateway_session"] + "/expire"
        session = stripe("POST", path) or session
    if session.get("payment_status") == "paid":
        apply_session(session, "succeeded")
    elif session.get("status") == "expired":
        if row["status"] == "EXPIRED":
            if row["past_grace"]:
                stop_unpaid(row["id"])
        else:
            apply_session(session, "failed")
