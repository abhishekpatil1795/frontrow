import os

from booking.auth import password_hash
from booking.db import engine, sql

if __name__ == "__main__":
    with engine.begin() as db:
        accounts = [("admin", os.getenv("ADMIN_PASSWORD", "admin-booking"), True)]
        if os.getenv("SEED_DEMO_ACCOUNT", "true").lower() == "true":
            accounts.append(("demo", os.getenv("DEMO_PASSWORD", "demo-booking"), False))
        for username, password, admin in accounts:
            sql(db, """
                INSERT INTO users (username, password_hash, is_admin)
                VALUES (:name, :digest, :admin) ON CONFLICT DO NOTHING
            """, name=username, digest=password_hash(password), admin=admin)
        if not sql(db, "SELECT EXISTS (SELECT 1 FROM events)").scalar_one():
            event = sql(db, "INSERT INTO events (name) VALUES ('Live at the Meridian') RETURNING id"
                        ).scalar_one()
            sql(db, "INSERT INTO seats (event_id, id) SELECT :event, generate_series(1, 48)",
                event=event)
