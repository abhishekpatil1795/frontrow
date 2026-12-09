"""Add verified identities, a show calendar, and priced checkout snapshots."""

from alembic import op

revision = "0003_booking_journey"
down_revision = "0002_provider_storage"


def upgrade():
    op.execute("""
        CREATE TABLE auth_identities (
            method text NOT NULL,
            identifier text NOT NULL,
            user_id bigint NOT NULL REFERENCES users,
            PRIMARY KEY (method, identifier)
        )
    """)
    op.execute("""
        CREATE TABLE auth_challenges (
            id uuid PRIMARY KEY,
            method text NOT NULL,
            identifier text NOT NULL,
            digest text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            expires_at timestamptz NOT NULL,
            attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            consumed_at timestamptz
        )
    """)
    op.execute("CREATE INDEX auth_challenge_contact ON auth_challenges (method, identifier, created_at)")
    op.execute("""
        CREATE TABLE venues (
            id text PRIMARY KEY,
            city text NOT NULL,
            name text NOT NULL,
            district text NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE show_titles (
            id text PRIMARY KEY,
            name text NOT NULL,
            kind text NOT NULL CHECK (kind IN ('MOVIE','LIVE')),
            genre text NOT NULL,
            duration_minutes integer NOT NULL CHECK (duration_minutes > 0),
            description text NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE screenings (
            event_id bigint PRIMARY KEY REFERENCES events,
            venue_id text NOT NULL REFERENCES venues,
            title_id text NOT NULL REFERENCES show_titles,
            starts_at timestamptz NOT NULL,
            format text NOT NULL CHECK (format IN ('2D','3D','LIVE')),
            ticket_paise integer NOT NULL CHECK (ticket_paise > 0),
            UNIQUE (venue_id, title_id, starts_at, format)
        )
    """)
    op.execute("CREATE INDEX screenings_start ON screenings (starts_at)")
    op.execute("""
        ALTER TABLE orders
        ADD COLUMN meal text NOT NULL DEFAULT 'none' CHECK (meal IN ('none','popcorn','combo')),
        ADD COLUMN total_paise integer NOT NULL DEFAULT 0 CHECK (total_paise >= 0),
        ADD COLUMN payment_kind text NOT NULL DEFAULT 'mock' CHECK (payment_kind IN ('mock','stripe')),
        ADD COLUMN gateway_session text UNIQUE
    """)
    op.execute("""
        CREATE TABLE stripe_events (
            event_id text PRIMARY KEY,
            order_id uuid NOT NULL REFERENCES orders
        )
    """)


def downgrade():
    op.execute("DROP TABLE stripe_events, screenings, show_titles, venues, auth_challenges, auth_identities")
    op.execute("ALTER TABLE orders DROP COLUMN gateway_session, DROP COLUMN payment_kind, DROP COLUMN total_paise, DROP COLUMN meal")
