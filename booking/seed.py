import os

from booking.auth import password_hash, verify_password
from booking.config import DEV, flag, secret, validate_secrets
from booking.db import engine, sql


def seed():
    validate_secrets()
    with engine.begin() as db:
        sql(db, "SELECT pg_advisory_xact_lock(238102027)")
        password = secret("ADMIN_PASSWORD")
        admin = sql(db, "SELECT password_hash FROM users WHERE username='admin'").scalar_one_or_none()
        digest = admin if verify_password(password, admin) else password_hash(password)
        sql(db, """
            INSERT INTO users (username, password_hash, is_admin)
            VALUES ('admin', :digest, true)
            ON CONFLICT (username) DO UPDATE SET password_hash=EXCLUDED.password_hash, is_admin=true
            WHERE users.password_hash IS DISTINCT FROM EXCLUDED.password_hash OR NOT users.is_admin
        """, digest=digest)
        if DEV and flag("SEED_DEMO_ACCOUNT", True):
            sql(db, """
                INSERT INTO users (username, password_hash) VALUES ('demo', :digest)
                ON CONFLICT DO NOTHING
            """, digest=password_hash(os.getenv("DEMO_PASSWORD", "demo-booking")))
        if not sql(db, "SELECT EXISTS (SELECT 1 FROM events)").scalar_one():
            event = sql(db, "INSERT INTO events (name) VALUES ('Live at the Meridian') RETURNING id").scalar_one()
            sql(db, "INSERT INTO seats (event_id, id) SELECT :event, generate_series(1, 48)", event=event)


if __name__ == "__main__":
    seed()
