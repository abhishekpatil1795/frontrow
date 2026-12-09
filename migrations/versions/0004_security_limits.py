"""Persist seat quotas, reconciliation backoff, and retention state."""

from alembic import op

revision = "0004_security_limits"
down_revision = "0003_booking_journey"


def upgrade():
    op.execute("ALTER TABLE users ADD COLUMN created_at timestamptz NOT NULL DEFAULT clock_timestamp()")
    op.execute("ALTER TABLE orders ADD COLUMN hold_ip text")
    op.execute("ALTER TABLE orders ADD COLUMN reconcile_attempts integer NOT NULL DEFAULT 0 CHECK (reconcile_attempts >= 0)")
    op.execute("ALTER TABLE orders ADD COLUMN reconciliation_stopped boolean NOT NULL DEFAULT false")
    op.execute("CREATE INDEX orders_hold_ip_event ON orders (event_id, hold_ip) WHERE hold_ip IS NOT NULL")
    op.execute("CREATE INDEX auth_challenge_expiry ON auth_challenges (expires_at)")
    op.execute("CREATE INDEX auth_identities_guest ON auth_identities (user_id) WHERE method = 'demo'")
    op.execute("""
        ALTER TABLE auth_identities DROP CONSTRAINT auth_identities_user_id_fkey,
        ADD FOREIGN KEY (user_id) REFERENCES users ON DELETE CASCADE
    """)
    op.execute("""
        ALTER TABLE idempotency ADD COLUMN created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        DROP CONSTRAINT idempotency_user_id_fkey,
        ADD FOREIGN KEY (user_id) REFERENCES users ON DELETE CASCADE
    """)
    op.execute("CREATE INDEX idempotency_created ON idempotency (created_at)")
    op.execute("""
        CREATE TABLE idempotency_archive (
            LIKE idempotency INCLUDING DEFAULTS INCLUDING CONSTRAINTS,
            PRIMARY KEY (user_id, operation, key),
            FOREIGN KEY (user_id) REFERENCES users ON DELETE CASCADE
        )
    """)


def downgrade():
    op.execute("INSERT INTO idempotency SELECT * FROM idempotency_archive ON CONFLICT DO NOTHING")
    op.execute("DROP TABLE idempotency_archive")
    op.execute("DROP INDEX idempotency_created, auth_challenge_expiry, auth_identities_guest, orders_hold_ip_event")
    op.execute("""
        ALTER TABLE idempotency DROP COLUMN created_at, DROP CONSTRAINT idempotency_user_id_fkey,
        ADD FOREIGN KEY (user_id) REFERENCES users
    """)
    op.execute("""
        ALTER TABLE auth_identities DROP CONSTRAINT auth_identities_user_id_fkey,
        ADD FOREIGN KEY (user_id) REFERENCES users
    """)
    op.execute("ALTER TABLE orders DROP COLUMN reconciliation_stopped, DROP COLUMN reconcile_attempts, DROP COLUMN hold_ip")
    op.execute("ALTER TABLE users DROP COLUMN created_at")
