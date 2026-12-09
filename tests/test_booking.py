import asyncio
import os
import subprocess
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.exc import IntegrityError

from booking.auth import token
from booking.db import engine, rows, sql

BASE = "http://127.0.0.1:3000"
PAY = "http://127.0.0.1:3101"
CONTROL = {"X-Provider-Token": os.getenv("PROVIDER_TOKEN", "local-provider-control")}
COMPOSE = ["docker", "compose", "-f", "compose.yaml", "-f", "compose.test.yaml"]
INVARIANT = Path("load/invariant.sql").read_text()


@pytest.fixture
def client():
    with httpx.Client(base_url=BASE, timeout=10, trust_env=False) as client:
        yield client


@pytest.fixture
def event():
    with engine.begin() as db:
        event = sql(db, "INSERT INTO events (name) VALUES ('pytest') RETURNING id").scalar_one()
        sql(db, "INSERT INTO seats (event_id, id) SELECT :event, generate_series(1, 30)",
            event=event)
    return event


def users(count):
    with engine.begin() as db:
        ids = sql(db, """
            INSERT INTO users (username, password_hash)
            SELECT 'test-' || gen_random_uuid(), 'unused'
            FROM generate_series(1, :count) RETURNING id
        """, count=count).scalars().all()
    return [token(i, False) for i in ids]


def auth(user, key=None):
    return {"Authorization": f"Bearer {user}", "Idempotency-Key": key or str(uuid4())}


def hold(client, event, user, seat_ids, key=None):
    return client.post(f"/events/{event}/holds", json={"seat_ids": seat_ids},
                       headers=auth(user, key))


def place(client, event, user, seat_ids):
    response = hold(client, event, user, seat_ids)
    assert response.status_code == 201, response.text
    return response.json()["order_id"]


def checkout(client, user, order, key=None):
    return client.post(f"/orders/{order}/checkout", headers=auth(user, key))


def payment(method, path, **kwargs):
    return httpx.request(method, PAY + path, headers=CONTROL, timeout=4, trust_env=False, **kwargs)


def simulate(order, status, **kwargs):
    response = payment("POST", f"/control/{order}", json={"status": status, **kwargs})
    assert response.status_code == 200, response.text
    return UUID(response.json()["event_id"])


def eventually(read, predicate, timeout=18):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = read()
        if predicate(value):
            return value
        time.sleep(0.04)
    pytest.fail(f"Condition unmet; last observed value: {value!r}")


def state(order):
    with engine.connect() as db:
        return sql(db, "SELECT status FROM orders WHERE id = :order", order=UUID(order)).scalar_one()


def await_state(order, target):
    eventually(lambda: state(order), lambda status: status == target)


def compose(*args):
    return subprocess.run([*COMPOSE, *args], check=True, capture_output=True, text=True)


def invariant():
    with engine.connect() as db:
        assert not rows(db, INVARIANT)


def age_hold(order):
    with engine.begin() as db:
        sql(db, """
            UPDATE orders SET created_at = clock_timestamp() - interval '3 seconds',
                checkout_started_at = CASE WHEN checkout_started_at IS NOT NULL
                    THEN clock_timestamp() - interval '2 seconds' END,
                expires_at = clock_timestamp() - interval '1 second'
            WHERE id = :order
        """, order=UUID(order))
        sql(db, "UPDATE seats SET expires_at = clock_timestamp() - interval '1 second' "
                "WHERE held_order_id = :order", order=UUID(order))


async def burst(path, headers, payload=None, on_start=None):
    limits = httpx.Limits(max_connections=len(headers), max_keepalive_connections=len(headers))
    async with httpx.AsyncClient(base_url=BASE, limits=limits, timeout=35, trust_env=False) as client:
        start = asyncio.Event()

        async def request(header):
            await start.wait()
            return await client.post(path, headers=header, json=payload)

        jobs = [asyncio.create_task(request(header)) for header in headers]
        start.set()
        if on_start is not None:
            await asyncio.gather(asyncio.to_thread(on_start), *jobs)
        else:
            await asyncio.gather(*jobs)
        return [job.result() for job in jobs]


def test_500_parallel_requests_for_one_seat(client, event):
    all_users = users(500)
    try:
        responses = asyncio.run(burst(
            f"/events/{event}/holds", [auth(user) for user in all_users], {"seat_ids": [1]},
        ))
        counts = Counter(r.status_code for r in responses)
        assert counts == {201: 1, 409: 499}
        winner = next(i for i, r in enumerate(responses) if r.status_code == 201)
        order = responses[winner].json()["order_id"]
        assert checkout(client, all_users[winner], order).status_code == 202
        simulate(order, "succeeded")
        await_state(order, "CONFIRMED")
    finally:
        invariant()


def test_20_retries_for_hold_and_checkout(event):
    user, = users(1)
    headers = [auth(user, "same-hold")] * 20
    responses = asyncio.run(burst(f"/events/{event}/holds", headers, {"seat_ids": [2, 1]}))
    assert {r.status_code for r in responses} == {201}
    assert len({r.text for r in responses}) == 1
    order = responses[0].json()["order_id"]
    responses = asyncio.run(burst(f"/orders/{order}/checkout", [auth(user, "same-checkout")] * 20))
    assert {r.status_code for r in responses} == {202}
    assert len({r.text for r in responses}) == 1
    simulate(order, "succeeded")
    await_state(order, "CONFIRMED")
    with httpx.Client(base_url=BASE, trust_env=False) as client:
        replay = hold(client, event, user, [1, 2], "same-hold")
        assert replay.status_code == 201 and replay.json()["order_id"] == order
        assert hold(client, event, user, [3], "same-hold").status_code == 409
        assert checkout(client, user, order, "same-checkout").status_code == 202
    with engine.connect() as db:
        assert sql(db, "SELECT count(*) FROM orders WHERE event_id = :event",
                   event=event).scalar_one() == 1


def test_all_or_nothing_and_per_user_quota(client, event):
    first, second = users(2)
    place(client, event, first, [2])
    assert hold(client, event, second, [1, 2], "conflict").status_code == 409
    place(client, event, second, [1])
    for response in asyncio.run(burst(
        f"/events/{event}/holds", [auth(first)] * 2, {"seat_ids": [3, 4, 5, 6, 7]},
    )):
        assert response.status_code in {201, 409}
    map_status = client.get(f"/events/{event}/seats").json()
    assert sum(s["state"] == "HELD" for s in map_status) == 7


def test_duplicate_delayed_and_out_of_order_callbacks(client, event):
    user, = users(1)
    order = place(client, event, user, [1])
    assert checkout(client, user, order).status_code == 202
    assert client.post("/webhooks/payment", content=b"{}",
                       headers={"X-Signature": "fake"}).status_code == 401
    pending = simulate(order, "pending", delay=1.4, copies=2)
    succeeded = simulate(order, "succeeded", delay=0.2, copies=5)
    await_state(order, "CONFIRMED")

    def received():
        with engine.connect() as db:
            return sql(db, "SELECT event_id FROM provider_events WHERE order_id = :order "
                           "ORDER BY received_at", order=UUID(order)).scalars().all()

    observed = eventually(received, lambda value: len(value) >= 2)
    assert observed == [succeeded, pending]
    other = place(client, event, user, [2])
    assert checkout(client, user, other).status_code == 202
    simulate(other, "failed", copies=3)
    await_state(other, "FAILED")
    assert client.get(f"/events/{event}/seats").json()[1]["state"] == "AVAILABLE"
    invariant()


@pytest.mark.parametrize("taken", [False, True])
def test_late_payment_is_atomic(client, event, taken):
    original, replacement = users(2)
    order = place(client, event, original, [1, 2])
    assert checkout(client, original, order).status_code == 202
    compose("stop", "worker")
    try:
        age_hold(order)
        assert client.get(f"/events/{event}/seats").json()[0]["state"] == "AVAILABLE"
        assert state(order) == "PENDING_PAYMENT"
        assert checkout(client, original, order).status_code == 409
        if taken:
            newer = place(client, event, replacement, [2])
            assert checkout(client, replacement, newer).status_code == 202
            simulate(newer, "succeeded")
            await_state(newer, "CONFIRMED")
        simulate(order, "succeeded")
    finally:
        compose("start", "worker")
    await_state(order, "REFUNDED" if taken else "CONFIRMED")
    seat_map = client.get(f"/events/{event}/seats").json()
    assert seat_map[0]["state"] == ("AVAILABLE" if taken else "BOOKED")
    if taken:
        assert payment("GET", f"/payments/{order}").json()["refunded"] == 1
    invariant()


def test_cleanup_and_cancel_after_checkout(client, event):
    user, = users(1)
    expired = place(client, event, user, [1])
    age_hold(expired)
    await_state(expired, "EXPIRED")
    cancelled = place(client, event, user, [2])
    assert checkout(client, user, cancelled).status_code == 202
    assert client.post(f"/orders/{cancelled}/cancel", headers=auth(user)).status_code == 200
    simulate(cancelled, "succeeded")
    await_state(cancelled, "REFUNDED")
    assert client.get(f"/events/{event}/seats").json()[1]["state"] == "AVAILABLE"


def test_kill_9_mid_checkout(client, event):
    user, = users(1)
    order = place(client, event, user, [1])
    compose("stop", "worker")
    assert payment("PUT", "/control-initiation-delay?seconds=20").is_success
    try:
        with ThreadPoolExecutor() as executor:
            request = executor.submit(checkout, client, user, order, "crash-replay")
            eventually(lambda: payment("GET", f"/payments/{order}").status_code,
                       lambda status: status == 200, timeout=3)
            assert not request.done()
            compose("kill", "-s", "SIGKILL", "app")
            with pytest.raises(httpx.TransportError):
                request.result()
        simulate(order, "succeeded", copies=0)
    finally:
        payment("PUT", "/control-initiation-delay?seconds=0")
        compose("start", "app")
        eventually(lambda: health(client), lambda ok: ok)
        compose("start", "worker")
    await_state(order, "CONFIRMED")
    assert checkout(client, user, order, "crash-replay").status_code == 202
    invariant()


def health(client):
    try:
        return client.get("/health").status_code == 200
    except httpx.TransportError:
        return False


def test_redis_flushed_and_unavailable_during_booking(client, event):
    all_users = users(160)
    try:
        responses = asyncio.run(burst(
            f"/events/{event}/holds", [auth(user) for user in all_users], {"seat_ids": [1]},
            on_start=lambda: compose("exec", "-T", "redis", "redis-cli", "FLUSHDB"),
        ))
        assert Counter(r.status_code for r in responses) == {201: 1, 409: 159}
        winner = next(i for i, r in enumerate(responses) if r.status_code == 201)
        order = responses[winner].json()["order_id"]
        compose("stop", "redis")
        try:
            assert checkout(client, all_users[winner], order).status_code == 202
            simulate(order, "succeeded")
            await_state(order, "CONFIRMED")
            assert hold(client, event, all_users[0], [1]).status_code == 409
            assert client.get(f"/events/{event}/seats").json()[0]["state"] == "BOOKED"
        finally:
            compose("start", "redis")
    finally:
        invariant()


def test_confirmation_cannot_be_deleted_or_duplicated(client, event):
    first, second = users(2)
    order = place(client, event, first, [1])
    assert checkout(client, first, order).status_code == 202
    age_hold(order)
    newer = place(client, event, second, [1])
    assert checkout(client, second, newer).status_code == 202
    simulate(newer, "succeeded")
    await_state(newer, "CONFIRMED")
    with pytest.raises(IntegrityError) as duplicate, engine.begin() as db:
        sql(db, "INSERT INTO confirmed_seats VALUES (:event, 1, :order)",
            event=event, order=UUID(order))
    assert duplicate.value.orig.sqlstate == "23505"
    with pytest.raises(IntegrityError) as deletion, engine.begin() as db:
        sql(db, "DELETE FROM confirmed_seats WHERE event_id = :event", event=event)
    assert deletion.value.orig.sqlstate == "23514"


def test_demo_code_is_one_time_and_attempts_are_bounded(client):
    challenge = client.post("/auth/wizard/challenge", json={"method": "demo"})
    assert challenge.status_code == 201
    details = challenge.json()
    assert details["destination"].endswith("@example.test")
    body = {"challenge_id": details["challenge_id"], "code": details["demo_code"]}
    wrong = "000000" if details["demo_code"] != "000000" else "111111"
    assert client.post("/auth/wizard/verify", json={**body, "code": wrong}).status_code == 401
    verified = client.post("/auth/wizard/verify", json=body)
    assert verified.status_code == 200
    assert client.get("/orders", headers=auth(verified.json()["access_token"])).json() == []
    assert client.post("/auth/wizard/verify", json=body).status_code == 401

    second = client.post("/auth/wizard/challenge", json={"method": "demo"}).json()
    wrong = "000000" if second["demo_code"] != "000000" else "111111"
    for _ in range(5):
        assert client.post("/auth/wizard/verify", json={
            "challenge_id": second["challenge_id"], "code": wrong,
        }).status_code == 401
    assert client.post("/auth/wizard/verify", json={
        "challenge_id": second["challenge_id"], "code": second["demo_code"],
    }).status_code == 401


def test_catalog_and_priced_checkout(client):
    result = client.get("/catalog")
    assert result.status_code == 200, result.text
    catalog = result.json()
    assert {venue["city"] for venue in catalog["venues"]} == {"Mumbai", "Bengaluru", "New Delhi"}
    assert {title["kind"] for title in catalog["titles"]} == {"MOVIE", "LIVE"}
    session = next(item for item in reversed(catalog["screenings"])
                   if item["title_id"] == "orbit" and item["format"] == "3D")
    assert any(other["venue_id"] == session["venue_id"] and other["date"] == session["date"]
               and other["time"] == session["time"] and other["title_id"] == "orbit"
               and other["format"] == "2D" for other in catalog["screenings"])
    user, = users(1)
    order = place(client, session["event_id"], user, [45, 46])
    path = f"/orders/{order}/checkout"
    first = client.post(path, headers=auth(user, "combo"), json={"meal": "combo"})
    assert first.status_code == 202
    assert first.json()["total_paise"] == 2 * session["ticket_paise"] + catalog["meals"]["combo"]
    replay = client.post(path, headers=auth(user, "combo"), json={"meal": "combo"})
    assert replay.json() == first.json()
    assert client.post(path, headers=auth(user), json={"meal": "popcorn"}).status_code == 409
    assert client.post(f"/orders/{order}/cancel", headers=auth(user)).status_code == 200


def test_stripe_webhook_requires_signature_and_matching_amount(client, event, monkeypatch):
    import hashlib
    import hmac
    import json

    from booking import stripe_checkout

    monkeypatch.setattr(stripe_checkout, "WEBHOOK_SECRET", "stripe-fixture-secret")
    user, = users(1)
    order_id = place(client, event, user, [1])
    assert checkout(client, user, order_id).status_code == 202
    with engine.begin() as db:
        sql(db, "UPDATE orders SET payment_kind='stripe', total_paise=24900 WHERE id=:id",
            id=UUID(order_id))

    session_id = "cs_test_" + uuid4().hex
    event_body = {
        "id": "evt_" + uuid4().hex, "type": "checkout.session.completed",
        "data": {"object": {"id": session_id, "metadata": {"order_id": order_id},
                            "client_reference_id": order_id, "currency": "inr",
                            "amount_total": 24901, "payment_status": "paid"}},
    }

    def signed(payload):
        body = json.dumps(payload).encode()
        timestamp = str(int(time.time()))
        signature = hmac.new(b"stripe-fixture-secret", timestamp.encode() + b"." + body,
                             hashlib.sha256).hexdigest()
        return stripe_checkout.authentic_event(body, f"t={timestamp},v1={signature}")

    assert stripe_checkout.authentic_event(b"{}", "") is None
    assert stripe_checkout.webhook(signed(event_body)) is False
    event_body["data"]["object"]["amount_total"] = 24900
    assert stripe_checkout.webhook(signed(event_body)) is True
    assert stripe_checkout.webhook(signed(event_body)) is True
    assert state(order_id) == "CONFIRMED"
    invariant()
