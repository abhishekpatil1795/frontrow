import logging
import os
import time

from booking import stripe_checkout
from booking.db import engine, rows, sql
from booking.orders import database_time, lock_order, lock_seats, order_seats
from booking.payment import acknowledge_refund, expire_locked, provider, resolve

log = logging.getLogger("booking.jobs")


def expire_one():
    with engine.begin() as db:
        order = sql(db, """
            SELECT * FROM orders WHERE status = 'PENDING_PAYMENT' AND expires_at <= statement_timestamp()
            ORDER BY expires_at, id LIMIT 1 FOR NO KEY UPDATE SKIP LOCKED
        """).mappings().first()
        if not order:
            return False
        lock_seats(db, order["event_id"], order_seats(db, order))
        expire_locked(db, order, database_time(db))
        return True


def claim_reconciliation():
    with engine.begin() as db:
        return rows(db, """
            WITH due AS (
                SELECT id FROM orders
                WHERE checkout_started_at IS NOT NULL AND payment_resolved_at IS NULL
                  AND next_reconcile_at <= statement_timestamp()
                ORDER BY next_reconcile_at, id LIMIT 10 FOR NO KEY UPDATE SKIP LOCKED
            )
            UPDATE orders o SET next_reconcile_at = clock_timestamp() + interval '5 seconds'
            FROM due WHERE o.id = due.id RETURNING o.id, o.refund_due, o.payment_kind, o.gateway_session
        """)


def reconcile(order_id, refund_due):
    path = f"/payments/{order_id}"
    if refund_due:
        result = provider("PUT", path + "/refund")
        if result and result["refunded"]:
            acknowledge_refund(order_id)
        return
    result = provider("GET", path)
    if result is None:
        result = provider("PUT", path)
    if result and result["status"] != "pending":
        with engine.begin() as db:
            resolve(db, lock_order(db, order_id), result["status"])


def notify_pending():
    with engine.begin() as db:
        pending = rows(db, """
            SELECT order_id, kind FROM notifications WHERE delivered_at IS NULL
            ORDER BY order_id, kind LIMIT 50 FOR UPDATE SKIP LOCKED
        """)
        for row in pending:
            log.info("order=%s state=%s", row["order_id"], row["kind"])
            sql(db, """
                UPDATE notifications SET delivered_at = clock_timestamp()
                WHERE order_id = :id AND kind = :kind
            """, id=row["order_id"], kind=row["kind"])


def main():
    logging.basicConfig(level=logging.INFO)
    while True:
        try:
            for _ in range(50):
                if not expire_one():
                    break
            notify_pending()
            for row in claim_reconciliation():
                if row["payment_kind"] == "stripe":
                    stripe_checkout.reconcile(row)
                else:
                    reconcile(row["id"], row["refund_due"])
        except Exception:
            log.exception("Job iteration failed")
        time.sleep(float(os.getenv("JOB_INTERVAL", "0.5")))


if __name__ == "__main__":
    main()
