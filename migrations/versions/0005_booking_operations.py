"""Persist ticket, refund, pricing, inventory and notification operations."""

from alembic import op

revision = "0005_booking_operations"
down_revision = "0004_security_limits"


def upgrade():
    op.execute("ALTER TABLE users ADD COLUMN is_staff boolean NOT NULL DEFAULT false, ADD COLUMN notification_email text")
    op.execute("""
        CREATE TABLE layouts (
            id text PRIMARY KEY,
            label text NOT NULL,
            row_count integer NOT NULL CHECK (row_count BETWEEN 2 AND 12),
            column_count integer NOT NULL CHECK (column_count IN (6,8,10,12))
        )
    """)
    op.execute("INSERT INTO layouts VALUES ('classic','Classic',6,8), ('studio','Studio',5,6), ('grand','Grand',7,10)")
    op.execute("ALTER TABLE venues ADD COLUMN layout_id text NOT NULL DEFAULT 'classic' REFERENCES layouts")
    op.execute("ALTER TABLE events ADD COLUMN layout_id text NOT NULL DEFAULT 'classic' REFERENCES layouts")
    op.execute("ALTER TABLE seats ADD COLUMN seat_class text NOT NULL DEFAULT 'standard' CHECK (seat_class IN ('standard','premium','recliner'))")
    op.execute("ALTER TABLE order_seats ADD COLUMN unit_paise integer NOT NULL DEFAULT 0 CHECK (unit_paise >= 0)")
    op.execute("""
        UPDATE order_seats os SET unit_paise=sc.ticket_paise
        FROM screenings sc WHERE sc.event_id=os.event_id
    """)
    op.execute("""
        ALTER TABLE orders
        DROP CONSTRAINT orders_check2,
        ADD CONSTRAINT orders_refund_state CHECK (
            NOT refund_due OR (status IN ('EXPIRED','CONFIRMED') AND checkout_started_at IS NOT NULL)
        ),
        ADD COLUMN refund_requested_at timestamptz,
        ADD COLUMN pricing jsonb
    """)
    op.execute("DROP INDEX orders_reconcile")
    op.execute("""
        CREATE INDEX orders_reconcile ON orders(next_reconcile_at,id)
        WHERE checkout_started_at IS NOT NULL AND (payment_resolved_at IS NULL OR refund_due)
    """)
    op.execute("""
        CREATE TABLE tickets (
            order_id uuid PRIMARY KEY REFERENCES orders,
            id uuid UNIQUE NOT NULL,
            signature text NOT NULL,
            issued_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            used_at timestamptz,
            scanned_by bigint REFERENCES users
        )
    """)
    op.execute("""
        CREATE TABLE promos (
            code text PRIMARY KEY,
            kind text NOT NULL CHECK (kind IN ('percent','flat')),
            value integer NOT NULL CHECK (value > 0),
            expires_at timestamptz NOT NULL,
            total_limit integer NOT NULL CHECK (total_limit > 0),
            user_limit integer NOT NULL CHECK (user_limit > 0),
            CHECK (kind <> 'percent' OR value <= 100)
        )
    """)
    op.execute("""
        CREATE TABLE promo_uses (
            code text NOT NULL REFERENCES promos,
            order_id uuid PRIMARY KEY REFERENCES orders,
            user_id bigint NOT NULL REFERENCES users
        )
    """)
    op.execute("CREATE INDEX promo_uses_limits ON promo_uses(code,user_id)")
    op.execute("""
        CREATE TABLE waitlist (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            event_id bigint NOT NULL REFERENCES events,
            user_id bigint NOT NULL REFERENCES users,
            joined_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            offered_until timestamptz,
            offer_notified_at timestamptz,
            claim_order_id uuid REFERENCES orders,
            UNIQUE (event_id,user_id)
        )
    """)
    op.execute("CREATE INDEX waitlist_fifo ON waitlist(event_id,joined_at,id) WHERE claim_order_id IS NULL")
    op.execute("""
        ALTER TABLE notifications
            ADD COLUMN attempts integer NOT NULL DEFAULT 0,
            ADD COLUMN next_attempt_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            ADD COLUMN dead_at timestamptz,
            ADD COLUMN email_sent_at timestamptz,
            ADD COLUMN sms_sent_at timestamptz
    """)
    op.execute("DROP INDEX notifications_pending")
    op.execute("""
        CREATE INDEX notifications_pending ON notifications(next_attempt_at,order_id,kind)
        WHERE delivered_at IS NULL AND dead_at IS NULL
    """)
    op.execute("""
        CREATE TABLE admin_audit (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            actor_id bigint NOT NULL REFERENCES users,
            resource text NOT NULL,
            resource_id text NOT NULL,
            action text NOT NULL,
            details jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)


def downgrade():
    op.execute("UPDATE orders SET refund_due=false WHERE status='CONFIRMED' AND refund_due")
    op.execute("""
        ALTER TABLE orders DROP CONSTRAINT orders_refund_state,
          ADD CONSTRAINT orders_check2 CHECK (NOT refund_due OR (status='EXPIRED' AND checkout_started_at IS NOT NULL)),
          DROP COLUMN refund_requested_at, DROP COLUMN pricing
    """)
    op.execute("DROP INDEX orders_reconcile")
    op.execute("""
        CREATE INDEX orders_reconcile ON orders(next_reconcile_at,id)
        WHERE checkout_started_at IS NOT NULL AND payment_resolved_at IS NULL
    """)
    op.execute("DROP TABLE admin_audit, waitlist, promo_uses, promos, tickets")
    op.execute("DROP INDEX notifications_pending")
    op.execute("CREATE INDEX notifications_pending ON notifications(order_id,kind) WHERE delivered_at IS NULL")
    op.execute("""
        ALTER TABLE notifications DROP COLUMN attempts, DROP COLUMN next_attempt_at,
            DROP COLUMN dead_at, DROP COLUMN email_sent_at, DROP COLUMN sms_sent_at
    """)
    op.execute("ALTER TABLE order_seats DROP COLUMN unit_paise")
    op.execute("ALTER TABLE seats DROP COLUMN seat_class")
    op.execute("ALTER TABLE events DROP COLUMN layout_id")
    op.execute("ALTER TABLE venues DROP COLUMN layout_id")
    op.execute("DROP TABLE layouts")
    op.execute("ALTER TABLE users DROP COLUMN is_staff, DROP COLUMN notification_email")
