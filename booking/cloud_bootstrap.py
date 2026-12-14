"""Create the private Supabase namespace before running Alembic."""

from psycopg import sql as pg_sql

from booking.config import validate_secrets
from booking.db import engine, schema


def bootstrap():
    validate_secrets()
    if not schema or schema == "public":
        raise RuntimeError("Cloud Run migrations require a private DATABASE_SCHEMA")
    # Identifier validation is shared with the database connection hook.
    with engine.begin() as db:
        db.exec_driver_sql(pg_sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(pg_sql.Identifier(schema)))
        db.exec_driver_sql(pg_sql.SQL("REVOKE ALL ON SCHEMA {} FROM PUBLIC").format(pg_sql.Identifier(schema)))


if __name__ == "__main__":
    bootstrap()
