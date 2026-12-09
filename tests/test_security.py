import os
import subprocess
import sys
from types import SimpleNamespace
from uuid import UUID

import pytest
from redis import RedisError

from booking import auth as auth_module, config, optimization, security, stripe_checkout, worker
from booking.db import engine, sql
from test_booking import COMPOSE, auth, checkout, client, event, hold, place, simulate, await_state, users


def test_production_startup_refuses_default_and_missing_secrets():
    env = dict(os.environ, APP_ENV="production")
    for name in config.DEFAULT_SECRETS:
        env.pop(name, None)
    env["JWT_SECRET"] = config.DEFAULT_SECRETS["JWT_SECRET"]
    result = subprocess.run([sys.executable, "-c", "from booking.config import validate_secrets; validate_secrets()"],
                            env=env, capture_output=True, text=True)
    assert result.returncode != 0
    assert all(name in result.stderr for name in config.DEFAULT_SECRETS)
    assert config.DEFAULT_SECRETS["JWT_SECRET"] not in result.stderr


def test_production_security_headers_docs_and_demo_defaults():
    env = dict(os.environ, APP_ENV="production",
               **{name: "configuration-secret-" + name for name in config.DEFAULT_SECRETS})
    for name in ("DEMO_LOGIN_ENABLED", "DEMO_PAYMENT_ENABLED", "ENABLE_DOCS"):
        env.pop(name, None)
    subprocess.run([sys.executable, "-c", """
from fastapi.testclient import TestClient
from booking.api import app
with TestClient(app) as client:
    page = client.get("/")
    assert page.headers["strict-transport-security"] == "max-age=31536000"
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert page.headers["x-frame-options"] == "DENY"
    assert page.headers["x-content-type-options"] == "nosniff"
    assert page.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert all(client.get(path).status_code == 404 for path in ("/docs","/redoc","/openapi.json"))
    assert client.post("/auth/register", json={"username":"onboard","password":"password1"}).status_code == 404
    assert client.get("/auth/wizard/methods").json()["demo"] is False
    assert client.get("/booking-options").json()["demo_payment_enabled"] is False
"""], env=env, check=True)


def test_unknown_user_still_performs_scrypt(monkeypatch):
    real_hash = auth_module.password_hash
    calls = []

    def hash_password(password, salt=None):
        calls.append(salt)
        return real_hash(password, salt)

    monkeypatch.setattr(auth_module, "password_hash", hash_password)
    assert not auth_module.verify_password("unknown", None)
    assert not auth_module.verify_password("unknown", "disabled")
    assert len(calls) == 2


def test_admin_seed_rotates_password_and_authority(monkeypatch):
    from booking import seed

    with engine.begin() as db:
        old = sql(db, "SELECT password_hash,is_admin FROM users WHERE username='admin'").mappings().one()
        sql(db, "UPDATE users SET is_admin=false WHERE username='admin'")
    try:
        monkeypatch.setenv("ADMIN_PASSWORD", "new-admin-password-for-test")
        seed.seed()
        with engine.connect() as db:
            updated = sql(db, "SELECT password_hash,is_admin FROM users WHERE username='admin'").mappings().one()
        assert updated["is_admin"]
        assert auth_module.verify_password("new-admin-password-for-test", updated["password_hash"])
    finally:
        with engine.begin() as db:
            sql(db, "UPDATE users SET password_hash=:hash,is_admin=:admin WHERE username='admin'",
                hash=old["password_hash"], admin=old["is_admin"])


def test_otp_is_bounded_and_fails_closed(monkeypatch):
    from fastapi import HTTPException

    request = SimpleNamespace(client=SimpleNamespace(host="203.0.113.17"), headers={})
    monkeypatch.setenv("OTP_DAILY_IP_LIMIT", "20")
    monkeypatch.setenv("DEMO_HOURLY_IP_LIMIT", "10")
    seen = []

    def counter(keys, args):
        seen.append((keys[0], args[0]))
        return 11

    monkeypatch.setattr(optimization, "increment", counter)
    with pytest.raises(HTTPException) as limited:
        optimization.limit_otp(request, "demo")
    assert limited.value.status_code == 429
    assert [window for _, window in seen] == [86400, 3600]

    def down(**_):
        raise RedisError("unavailable")

    monkeypatch.setattr(optimization, "increment", down)
    with pytest.raises(HTTPException) as unavailable:
        optimization.limit_otp(request, "mobile")
    assert unavailable.value.status_code == 503
    optimization.rate_limit(request)


def test_mobile_otp_country_allowlist(monkeypatch):
    from fastapi import HTTPException
    from booking import wizard_auth

    monkeypatch.setattr(wizard_auth, "MOBILE_PREFIXES", ("+91",))
    assert wizard_auth.normalize("mobile", "+91 9876543210") == "+919876543210"
    with pytest.raises(HTTPException):
        wizard_auth.normalize("mobile", "+14155552671")


def test_proxy_trust_only_uses_configured_hops(monkeypatch):
    from ipaddress import ip_network
    from starlette.datastructures import Headers

    monkeypatch.setattr(security, "TRUSTED_PROXY_COUNT", 2)
    monkeypatch.setattr(security, "PROXY_NETWORKS", (ip_network("10.0.0.0/8"),))
    monkeypatch.setattr(security, "FORWARDED_ALLOW_IPS", ())
    request = SimpleNamespace(client=SimpleNamespace(host="10.3.4.5"),
                              headers=Headers({"x-forwarded-for": "198.51.100.7, 203.0.113.1, 10.4.5.6"}))
    assert security.client_ip(request) == "203.0.113.1"
    request.client.host = "192.0.2.2"
    assert security.client_ip(request) == "192.0.2.2"


def test_confirmed_seats_count_toward_event_cap(client, event):
    user, = users(1)
    order = place(client, event, user, list(range(1, 7)))
    assert checkout(client, user, order).status_code == 202
    simulate(order, "succeeded")
    await_state(order, "CONFIRMED")
    result = hold(client, event, user, [7])
    assert result.status_code == 409
    assert "Per-event seat limit" in result.text


def test_event_ip_cap_across_users(client, event):
    attendees = users(5)
    for index, user in enumerate(attendees[:4]):
        assert hold(client, event, user, list(range(index * 6 + 1, index * 6 + 7))).status_code == 201
    result = hold(client, event, attendees[4], [25])
    assert result.status_code == 409
    assert "this network" in result.text


def test_worker_archives_replays_and_removes_old_guests(client, event):
    user, = users(1)
    first = hold(client, event, user, [1], "archive-check")
    assert first.status_code == 201
    challenge = client.post("/auth/wizard/challenge", json={"method": "demo"}).json()
    client.post("/auth/wizard/verify", json={"challenge_id": challenge["challenge_id"], "code": challenge["demo_code"]}).raise_for_status()
    with engine.begin() as db:
        guest = sql(db, "SELECT user_id FROM auth_identities WHERE identifier=:identifier",
                    identifier=challenge["destination"]).scalar_one()
        sql(db, "UPDATE users SET created_at=now()-interval '2 days' WHERE id=:id", id=guest)
        sql(db, "UPDATE auth_challenges SET expires_at=now()-interval '2 days' WHERE id=:id",
            id=UUID(challenge["challenge_id"]))
        sql(db, "UPDATE idempotency SET created_at=now()-interval '8 days' WHERE key='archive-check'")
    worker.retention()
    assert hold(client, event, user, [1], "archive-check").json() == first.json()
    with engine.connect() as db:
        assert sql(db, "SELECT count(*) FROM idempotency WHERE key='archive-check'").scalar_one() == 0
        assert sql(db, "SELECT count(*) FROM users WHERE id=:id", id=guest).scalar_one() == 0
        assert sql(db, "SELECT count(*) FROM auth_challenges WHERE id=:id",
                   id=UUID(challenge["challenge_id"])).scalar_one() == 0


def test_reconciliation_backoff_and_late_signed_success(client, event, monkeypatch):
    user, = users(1)
    order = place(client, event, user, [1])
    subprocess.run([*COMPOSE, "stop", "worker"], check=True, stdout=subprocess.DEVNULL)
    try:
        assert checkout(client, user, order).status_code == 202
        params = {"id": UUID(order)}
        for seconds in (5, 15, 60, 300, 300):
            with engine.begin() as db:
                sql(db, "UPDATE orders SET next_reconcile_at=now()-interval '1 second' WHERE id=:id", **params)
            assert any(entry["id"] == params["id"] for entry in worker.claim_reconciliation())
            with engine.connect() as db:
                delay = sql(db, "SELECT extract(epoch FROM next_reconcile_at-now()) FROM orders WHERE id=:id",
                            **params).scalar_one()
                assert seconds - 2 < delay <= seconds
        with engine.begin() as db:
            sql(db, "UPDATE orders SET created_at=now()-interval '2 hours', checkout_started_at=now()-interval '90 minutes', "
                    "expires_at=now()-interval '60 minutes', status='EXPIRED' WHERE id=:id", **params)
            sql(db, "UPDATE seats SET expires_at=now()-interval '60 minutes' WHERE held_order_id=:id", **params)
        monkeypatch.setattr(worker, "provider", lambda *_: {"status": "pending"})
        worker.reconcile(params["id"], False, True)
        with engine.connect() as db:
            assert sql(db, "SELECT reconciliation_stopped FROM orders WHERE id=:id", **params).scalar_one()
        simulate(order, "succeeded")
        await_state(order, "CONFIRMED")
    finally:
        subprocess.run([*COMPOSE, "start", "worker"], check=True, stdout=subprocess.DEVNULL)


def test_stripe_expires_open_session_after_hold(monkeypatch):
    calls = []

    def stripe(method, path):
        calls.append((method, path))
        return {"status":"open"} if method == "GET" else {"status":"expired"}

    monkeypatch.setattr(stripe_checkout, "stripe", stripe)
    stripe_checkout.reconcile({"id": UUID(int=1), "status":"EXPIRED", "past_grace": False,
                               "refund_due": False, "gateway_session":"cs_test_x"})
    assert calls[-1] == ("POST", "/checkout/sessions/cs_test_x/expire")


def test_forged_jwt_is_rejected(client):
    import jwt

    counterfeit = jwt.encode({"sub":"1","admin":True,"aud":"ticket-booking","exp":4102444800},
                              "unauthorized-signing-key", algorithm="HS256")
    assert client.get("/admin/stats", headers=auth(counterfeit)).status_code == 401


def test_image_uses_nonroot_and_runtime_requirements():
    image = subprocess.check_output([*COMPOSE, "exec", "-T", "app", "id", "-u"], text=True).strip()
    assert image != "0"
    from pathlib import Path
    assert "pytest" not in Path("requirements.txt").read_text()
