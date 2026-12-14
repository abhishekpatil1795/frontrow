import os
import re

from sqlalchemy import create_engine, event, text

DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql+psycopg://booking:booking@localhost:5432/booking"
)
if DATABASE_URL.startswith(("postgres://", "postgresql://")):
    DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL.split("://", 1)[1]

engine = create_engine(
    DATABASE_URL,
    pool_size=int(os.getenv("DB_POOL_SIZE", "12")),
    max_overflow=0,
    pool_pre_ping=True,
)


schema = os.getenv("DATABASE_SCHEMA")
if schema:
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
        raise RuntimeError("DATABASE_SCHEMA must be a lowercase PostgreSQL identifier")

    @event.listens_for(engine, "connect")
    def set_schema(connection, _):
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('search_path', %s, false)", (f"{schema}, public",))
        connection.commit()


def sql(db, statement, **values):
    return db.execute(text(statement), values)


def rows(db, statement, **values):
    return sql(db, statement, **values).mappings().all()
