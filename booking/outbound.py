import logging

import httpx

from booking.config import DEV, flag
from booking.db import engine, rows, sql
from booking.wizard_auth import EMAIL_FROM, ORIGIN, RESEND_KEY, TWILIO_FROM, TWILIO_SID, TWILIO_TOKEN

log = logging.getLogger("booking.notifications")
SMS_ENABLED = flag("NOTIFICATION_SMS_ENABLED")


def contacts(db, user):
    return sql(db, """
        SELECT COALESCE(u.notification_email, max(a.identifier) FILTER (WHERE a.method='email')) AS email,
               max(a.identifier) FILTER (WHERE a.method='mobile') AS mobile
        FROM users u LEFT JOIN auth_identities a ON a.user_id=u.id WHERE u.id=:user
        GROUP BY u.id
    """, user=user).mappings().one()


def send(addresses, subject, content, key, *, email_sent=False, sms_sent=False):
    email, sms = addresses["email"], addresses["mobile"]
    channels = int(bool(email)) + int(bool(sms and SMS_ENABLED))
    if DEV and not (email and RESEND_KEY and EMAIL_FROM or sms and SMS_ENABLED and TWILIO_TOKEN):
        log.info("Notification %s %s", key, subject)
        return True, True, True
    if not channels:
        return False, email_sent, sms_sent
    # Persist channel acknowledgments separately so a failed SMS retry does
    # not repeat an already-accepted email.
    with httpx.Client(timeout=4, trust_env=False) as client:
        if email and not email_sent and RESEND_KEY and EMAIL_FROM:
            try:
                response = client.post("https://api.resend.com/emails",
                                       headers={"Authorization": f"Bearer {RESEND_KEY}", "Idempotency-Key": key},
                                       json={"from": EMAIL_FROM, "to": [email], "subject": subject, "text": content})
                email_sent = response.is_success
            except httpx.HTTPError:
                pass
        if sms and SMS_ENABLED and not sms_sent and TWILIO_SID and TWILIO_TOKEN and TWILIO_FROM:
            try:
                response = client.post(
                    f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_SID}/Messages.json",
                    auth=(TWILIO_SID, TWILIO_TOKEN), data={"To": sms, "From": TWILIO_FROM, "Body": content},
                )
                sms_sent = response.is_success
            except httpx.HTTPError:
                pass
    complete = (not email or email_sent) and (not sms or not SMS_ENABLED or sms_sent)
    return complete, email_sent, sms_sent


def notify_pending():
    with engine.begin() as db:
        pending = rows(db, """
            WITH due AS (
                SELECT order_id,kind FROM notifications
                WHERE delivered_at IS NULL AND dead_at IS NULL AND next_attempt_at <= statement_timestamp()
                ORDER BY next_attempt_at,order_id,kind LIMIT 8 FOR UPDATE SKIP LOCKED
            )
            UPDATE notifications n SET attempts=n.attempts+1, next_attempt_at=clock_timestamp()+interval '2 minutes'
            FROM due WHERE n.order_id=due.order_id AND n.kind=due.kind
            RETURNING n.*
        """)
    for row in pending:
        with engine.connect() as db:
            user = sql(db, "SELECT user_id FROM orders WHERE id=:id", id=row["order_id"]).scalar_one()
            addresses = contacts(db, user)
        label = row["kind"].replace("_", " ").lower()
        subject = f"Frontrow booking {label}"
        content = f"Your booking is {label}."
        if ORIGIN:
            content += f" Open your booking at {ORIGIN}/?booking={row['order_id']}."
        ok, sent_email, sent_sms = send(
            addresses, subject, content, f"frontrow-{row['order_id']}-{row['kind']}",
            email_sent=bool(row["email_sent_at"]), sms_sent=bool(row["sms_sent_at"]),
        )
        with engine.begin() as db:
            sql(db, """
                UPDATE notifications SET
                    delivered_at=CASE WHEN :ok THEN clock_timestamp() END,
                    dead_at=CASE WHEN NOT :ok AND attempts >= 5 THEN clock_timestamp() END,
                    email_sent_at=CASE WHEN :email THEN COALESCE(email_sent_at,clock_timestamp()) END,
                    sms_sent_at=CASE WHEN :sms THEN COALESCE(sms_sent_at,clock_timestamp()) END,
                    next_attempt_at=clock_timestamp()+make_interval(secs=>:delay)
                WHERE order_id=:id AND kind=:kind AND attempts=:attempts
            """, id=row["order_id"], kind=row["kind"], attempts=row["attempts"], ok=ok,
                email=sent_email, sms=sent_sms, delay=min(3600, 15 * 3 ** (row["attempts"] - 1)))


def notify_waitlist():
    with engine.connect() as db:
        pending = rows(db, """
            SELECT id,user_id,event_id,offered_until FROM waitlist
            WHERE offer_notified_at IS NULL AND offered_until > clock_timestamp()
              AND claim_order_id IS NULL ORDER BY offered_until,id LIMIT 5
        """)
    for row in pending:
        with engine.connect() as db:
            addresses = contacts(db, row["user_id"])
        body = "A seat is available for your Frontrow waitlist entry. Open the screening and hold a seat before the offer expires."
        if ORIGIN:
            body += f" {ORIGIN}/?screening={row['event_id']}"
        ok, _, _ = send(addresses, "A Frontrow seat is available", body,
                        f"frontrow-invite-{row['id']}-{int(row['offered_until'].timestamp())}")
        if ok:
            with engine.begin() as db:
                sql(db, "UPDATE waitlist SET offer_notified_at=clock_timestamp() WHERE id=:id AND offered_until=:until",
                    id=row["id"], until=row["offered_until"])
