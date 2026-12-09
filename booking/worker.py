import logging
import os
import time

from booking import catalog, stripe_checkout
from booking.config import validate_secrets
from booking.db import engine, rows, sql
from booking.orders import database_time, lock_order, lock_seats, order_seats
from booking.payment import acknowledge_refund, expire_locked, provider, resolve, stop_unpaid

from booking.realtime import publish_seats

log = logging.getLogger("booking.jobs")
GRACE_MINUTES = int(os.getenv("RECONCILIATION_GRACE_MINUTES", "30"))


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
    publish_seats(order["event_id"])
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
            UPDATE orders o SET
                next_reconcile_at = clock_timestamp() + make_interval(secs => CASE o.reconcile_attempts
                    WHEN 0 THEN 5 WHEN 1 THEN 15 WHEN 2 THEN 60 ELSE 300 END),
                reconcile_attempts = LEAST(o.reconcile_attempts + 1, 4)
            FROM due WHERE o.id = due.id
            RETURNING o.id, o.refund_due, o.payment_kind, o.gateway_session, o.status,
                      (o.status='EXPIRED' AND o.expires_at < statement_timestamp()
                          - make_interval(mins => :grace)) AS past_grace
        """, grace=GRACE_MINUTES)


def reconcile(order_id, refund_due, past_grace=False):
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
            order = lock_order(db, order_id)
            resolve(db, order, result["status"])
        publish_seats(order["event_id"])
    elif result and past_grace:
        stop_unpaid(order_id)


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


def retention():
    with engine.begin() as db:
        sql(db, "DELETE FROM auth_challenges WHERE expires_at < statement_timestamp() - interval '1 day'")
        sql(db, "LOCK TABLE idempotency IN SHARE ROW EXCLUSIVE MODE")
        sql(db, """
            WITH retired AS (
                SELECT user_id, operation, key FROM idempotency
                WHERE created_at < statement_timestamp() - interval '7 days'
                ORDER BY created_at LIMIT 500
            ), moved AS (
                DELETE FROM idempotency i USING retired r
                WHERE (i.user_id,i.operation,i.key)=(r.user_id,r.operation,r.key)
                RETURNING i.*
            )
            INSERT INTO idempotency_archive SELECT * FROM moved
        """)
        sql(db, """
            DELETE FROM users u
            WHERE u.created_at < statement_timestamp() - interval '1 day'
              AND EXISTS (SELECT 1 FROM auth_identities a WHERE a.user_id=u.id AND a.method='demo')
              AND NOT EXISTS (SELECT 1 FROM orders o WHERE o.user_id=u.id)
        """)


def main():
    validate_secrets()
    logging.basicConfig(level=logging.INFO)
    next_retention = 0
    next_schedule = 0
    while True:
        try:
            if time.monotonic() >= next_schedule:
                catalog.ensure_schedule()
                next_schedule = time.monotonic() + 3600
            if time.monotonic() >= next_retention:
                retention()
                next_retention = time.monotonic() + 3600
            for _ in range(50):
                if not expire_one():
                    break
            notify_pending()
            for row in claim_reconciliation():
                if row["payment_kind"] == "stripe":
                    stripe_checkout.reconcile(row)
                else:
                    reconcile(row["id"], row["refund_due"], row["past_grace"])
        except Exception:
            log.exception("Job iteration failed")
        time.sleep(float(os.getenv("JOB_INTERVAL", "0.5")))


if __name__ == "__main__":
    main()
