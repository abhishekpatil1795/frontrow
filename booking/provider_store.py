import os
import time
from contextlib import contextmanager

from sqlalchemy import Column, Float, Index, Integer, MetaData, Table, Text, create_engine, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import URL

from booking.db import engine as booking_engine

uses_postgres = os.getenv("PROVIDER_USE_POSTGRES") == "true"
if uses_postgres:
    engine = booking_engine
    metadata = MetaData(schema="mock_provider")
    upsert = postgres_insert
else:
    engine = create_engine(URL.create(
        "sqlite+pysqlite", database=os.getenv("PROVIDER_DB", "/data/provider.sqlite")
    ))
    metadata = MetaData()
    upsert = sqlite_insert

payments = Table(
    "payments", metadata,
    Column("id", Text, primary_key=True),
    Column("status", Text, nullable=False),
    Column("refunded", Integer, nullable=False, server_default="0"),
)
deliveries = Table(
    "deliveries", metadata,
    Column("id", Integer, primary_key=True),
    Column("due", Float, nullable=False),
    Column("raw", Text, nullable=False),
    Index("deliveries_due", "due", "id"),
)
settings = Table(
    "settings", metadata,
    Column("id", Integer, primary_key=True),
    Column("initiation_delay", Float, nullable=False),
)


@contextmanager
def storage():
    with engine.begin() as db:
        if not uses_postgres:
            db.exec_driver_sql("BEGIN IMMEDIATE")
        yield db


def initialize():
    with storage() as db:
        if not uses_postgres:
            metadata.create_all(db)
        db.execute(upsert(settings).values(id=1, initiation_delay=0).on_conflict_do_nothing())


def due_deliveries():
    with storage() as db:
        return db.execute(
            select(deliveries).where(deliveries.c.due <= time.time())
            .order_by(deliveries.c.due, deliveries.c.id).limit(50)
        ).mappings().all()


def record_delivery(delivery_id, delivered):
    with storage() as db:
        if delivered:
            statement = deliveries.delete()
        else:
            statement = deliveries.update().values(due=time.time() + 1)
        db.execute(statement.where(deliveries.c.id == delivery_id))
