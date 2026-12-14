from types import SimpleNamespace
from uuid import uuid4

from psycopg import sql as pg_sql
from starlette.datastructures import Headers

from booking import cloud_bootstrap, security
from booking.db import engine, sql


def test_database_bootstrap_creates_nonpublic_schema(monkeypatch):
    schema = "test_frontrow_" + uuid4().hex
    monkeypatch.setattr(cloud_bootstrap, "schema", schema)
    try:
        cloud_bootstrap.bootstrap()
        with engine.connect() as db:
            assert sql(db, "SELECT to_regnamespace(:name) IS NOT NULL", name=schema).scalar_one()
    finally:
        with engine.begin() as db:
            db.exec_driver_sql(pg_sql.SQL("DROP SCHEMA IF EXISTS {}").format(pg_sql.Identifier(schema)))


def test_cloudflare_address_requires_shared_proxy_secret(monkeypatch):
    monkeypatch.setattr(security, "PROXY_SECRET", "valid-edge-secret")
    monkeypatch.setattr(security, "TRUSTED_PROXY_COUNT", 0)
    request = SimpleNamespace(client=SimpleNamespace(host="192.0.2.8"),
                              headers=Headers({"x-frontrow-client-ip": "198.51.100.6"}))
    assert security.client_ip(request) == "192.0.2.8"
    request.headers = Headers({"x-frontrow-client-ip": "198.51.100.6",
                               "x-frontrow-proxy-key": "valid-edge-secret"})
    assert security.client_ip(request) == "198.51.100.6"
