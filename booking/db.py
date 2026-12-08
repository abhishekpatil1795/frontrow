import os

from sqlalchemy import create_engine, text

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


def sql(db, statement, **values):
    return db.execute(text(statement), values)


def rows(db, statement, **values):
    return sql(db, statement, **values).mappings().all()
