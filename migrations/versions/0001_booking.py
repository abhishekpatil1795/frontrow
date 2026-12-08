from alembic import op

revision = "0001_booking"
down_revision = None


def upgrade():
    op.execute("""
        CREATE TABLE users (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            username text NOT NULL UNIQUE,
            password_hash text NOT NULL,
            is_admin boolean NOT NULL DEFAULT false
        )
    """)
    op.execute("""
        CREATE TABLE events (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            name text NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE orders (
            id uuid PRIMARY KEY,
            user_id bigint NOT NULL REFERENCES users,
            event_id bigint NOT NULL REFERENCES events,
            status text NOT NULL DEFAULT 'PENDING_PAYMENT'
                CHECK (status IN ('PENDING_PAYMENT','CONFIRMED','EXPIRED','FAILED','REFUNDED')),
            created_at timestamptz NOT NULL,
            expires_at timestamptz NOT NULL CHECK (expires_at > created_at),
            checkout_started_at timestamptz CHECK (checkout_started_at < expires_at),
            cancelled_at timestamptz,
            next_reconcile_at timestamptz,
            refund_due boolean NOT NULL DEFAULT false
                CHECK (NOT refund_due OR (status = 'EXPIRED' AND checkout_started_at IS NOT NULL)),
            payment_resolved_at timestamptz,
            CHECK (status NOT IN ('CONFIRMED','FAILED','REFUNDED')
                OR (checkout_started_at IS NOT NULL AND payment_resolved_at IS NOT NULL)),
            UNIQUE (id, event_id)
        )
    """)
    op.execute("CREATE INDEX orders_user_history ON orders (user_id, created_at DESC)")
    op.execute("""
        CREATE INDEX orders_expiry ON orders (expires_at, id) WHERE status = 'PENDING_PAYMENT'
    """)
    op.execute("""
        CREATE INDEX orders_reconcile ON orders (next_reconcile_at, id)
        WHERE checkout_started_at IS NOT NULL AND payment_resolved_at IS NULL
    """)
    op.execute("""
        CREATE TABLE seats (
            event_id bigint NOT NULL REFERENCES events,
            id integer NOT NULL CHECK (id > 0),
            held_order_id uuid,
            expires_at timestamptz,
            CHECK ((held_order_id IS NULL) = (expires_at IS NULL)),
            PRIMARY KEY (event_id, id)
        )
    """)
    op.execute("""
        CREATE TABLE order_seats (
            order_id uuid NOT NULL,
            event_id bigint NOT NULL,
            seat_id integer NOT NULL,
            PRIMARY KEY (order_id, event_id, seat_id),
            FOREIGN KEY (order_id, event_id) REFERENCES orders (id, event_id),
            FOREIGN KEY (event_id, seat_id) REFERENCES seats (event_id, id)
        )
    """)
    op.execute("""
        ALTER TABLE seats ADD FOREIGN KEY (held_order_id, event_id, id)
            REFERENCES order_seats (order_id, event_id, seat_id)
    """)
    op.execute("CREATE INDEX seats_held_order ON seats (held_order_id) WHERE held_order_id IS NOT NULL")
    op.execute("""
        CREATE TABLE confirmed_seats (
            event_id bigint NOT NULL,
            seat_id integer NOT NULL,
            order_id uuid NOT NULL,
            PRIMARY KEY (event_id, seat_id),
            FOREIGN KEY (order_id, event_id, seat_id) REFERENCES order_seats
        )
    """)
    op.execute("""
        CREATE FUNCTION reject_confirmed_seat_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'confirmed seats are permanent' USING ERRCODE = '23514';
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER confirmed_seats_are_permanent BEFORE UPDATE OR DELETE OR TRUNCATE
        ON confirmed_seats FOR EACH STATEMENT EXECUTE FUNCTION reject_confirmed_seat_change()
    """)
    op.execute("""
        CREATE TABLE idempotency (
            user_id bigint NOT NULL REFERENCES users,
            operation text NOT NULL CHECK (operation IN ('hold','checkout')),
            key text NOT NULL,
            request_hash text NOT NULL,
            status_code integer,
            body jsonb,
            CHECK ((status_code IS NULL) = (body IS NULL)),
            PRIMARY KEY (user_id, operation, key)
        )
    """)
    op.execute("""
        CREATE TABLE provider_events (
            event_id uuid PRIMARY KEY,
            order_id uuid NOT NULL REFERENCES orders,
            status text NOT NULL CHECK (status IN ('pending','succeeded','failed')),
            received_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE TABLE notifications (
            order_id uuid NOT NULL REFERENCES orders,
            kind text NOT NULL CHECK (kind IN ('CONFIRMED','EXPIRED','FAILED','REFUNDED')),
            delivered_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (order_id, kind)
        )
    """)
    op.execute("""
        CREATE INDEX notifications_pending ON notifications (order_id, kind)
        WHERE delivered_at IS NULL
    """)


def downgrade():
    op.execute("DROP TABLE notifications, provider_events, idempotency, confirmed_seats")
    op.execute("DROP FUNCTION reject_confirmed_seat_change()")
    op.execute("ALTER TABLE seats DROP CONSTRAINT seats_held_order_id_event_id_id_fkey")
    op.execute("DROP TABLE order_seats, seats, orders, events, users")
