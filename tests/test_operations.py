from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from booking.auth import token
from booking.db import engine, sql
from test_booking import auth, await_state, checkout, client, eventually, hold, invariant, place, simulate, users


@pytest.fixture
def admin():
    with engine.connect() as db:
        return token(sql(db, "SELECT id FROM users WHERE username='admin'").scalar_one(), True)


@pytest.fixture
def screening(client, admin):
    key = f"pytest-{uuid4().hex[:12]}"
    headers = auth(admin)
    for path, body in (
        (f"/admin/venues/{key}", dict(city="Mumbai", name="Test Cinema", district="Bandra", layout_id="studio")),
        (f"/admin/titles/{key}", dict(name="Test Screening", kind="MOVIE", genre="Drama",
                                      duration_minutes=105, description="Integration test")),
    ):
        response = client.put(path, headers=headers, json=body)
        assert response.status_code == 200, response.text
    response = client.post("/admin/screenings", headers=headers, json={
        "venue_id": key, "title_id": key,
        "starts_at": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(),
        "format": "2D", "ticket_paise": 20000,
    })
    assert response.status_code == 201, response.text
    return response.json()["event_id"]


def paid_order(client, user, event):
    order = place(client, event, user, [1])
    response = checkout(client, user, order)
    assert response.status_code == 202, response.text
    simulate(order, "succeeded")
    await_state(order, "CONFIRMED")
    return order


def test_ticket_owner_staff_and_concurrent_single_use(client, admin, screening):
    owner, outsider = users(2)
    order = paid_order(client, owner, screening)
    path = f"/orders/{order}/ticket"
    assert client.get(path, headers=auth(outsider)).status_code == 404
    code = client.get(path, headers=auth(owner)).json()["code"]
    qr = client.get(path + "/qr", headers=auth(owner))
    assert qr.headers["content-type"] == "image/svg+xml" and "<svg" in qr.text
    body = {"code": code}
    assert client.post("/staff/scan", headers=auth(owner), json=body).status_code == 403
    assert client.post("/staff/scan", headers=auth(admin),
                       json={"code": f"{code[:-1]}{'a' if code[-1] != 'a' else 'b'}"}).status_code == 404
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: client.post("/staff/scan", headers=auth(admin), json=body), range(2)))
    assert sorted(response.json()["status"] for response in results) == ["admitted", "already_used"]
    assert client.post(f"/orders/{order}/refund", headers=auth(owner)).status_code == 409


def test_refund_is_idempotent_without_resale(client, screening):
    owner, outsider = users(2)
    order = paid_order(client, owner, screening)
    ics = client.get(f"/orders/{order}/calendar.ics", headers=auth(owner))
    assert ics.text.startswith("BEGIN:VCALENDAR") and "SUMMARY:Test Screening" in ics.text
    assert client.get(f"/orders/{order}/calendar.ics", headers=auth(outsider)).status_code == 404
    for _ in range(2):
        request = client.post(f"/orders/{order}/refund", headers=auth(owner))
        assert request.status_code == 202, request.text
    await_state(order, "REFUNDED")
    assert client.get(f"/orders/{order}/ticket", headers=auth(owner)).status_code == 404
    assert hold(client, screening, outsider, [1]).status_code == 409
    def delivered():
        with engine.connect() as db:
            return set(sql(db, """
                SELECT kind FROM notifications WHERE order_id=CAST(:order AS uuid)
                  AND delivered_at IS NOT NULL
            """, order=order).scalars())
    eventually(delivered, lambda kinds: {"CONFIRMED", "REFUNDED"} <= kinds)
    invariant()


def test_layout_audit_and_concurrent_promo_limit(client, admin, screening):
    with engine.connect() as db:
        classes = sql(db, "SELECT DISTINCT seat_class FROM seats WHERE event_id=:event", event=screening).scalars()
        assert set(classes) == {"standard", "premium", "recliner"}
        audit = sql(db, "SELECT action FROM admin_audit WHERE resource='screening' AND resource_id=:event",
                    event=str(screening)).scalar_one()
        assert audit == "create"
    code = uuid4().hex[:10].upper()
    promo = client.put(f"/admin/promos/{code}", headers=auth(admin), json={
        "kind": "percent", "value": 10, "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "total_limit": 1, "user_limit": 1,
    })
    assert promo.status_code == 200, promo.text
    holders = [(user, place(client, screening, user, [seat])) for seat, user in enumerate(users(2), 1)]
    def apply(holder):
        user, order = holder
        return client.post(f"/orders/{order}/checkout", headers=auth(user), json={"promo": code})
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(apply, holders))
    assert sorted(response.status_code for response in responses) == [202, 409]
    with engine.connect() as db:
        assert sql(db, "SELECT count(*) FROM promo_uses WHERE code=:code", code=code).scalar_one() == 1


def test_waitlist_preserves_fifo_when_seat_is_released(client, screening):
    with engine.begin() as db:
        sql(db, "DELETE FROM seats WHERE event_id=:event AND id > 2", event=screening)
    holder, first, second = users(3)
    release = place(client, screening, holder, [1])
    place(client, screening, holder, [2])
    path = f"/events/{screening}/waitlist"
    for user in (first, second):
        response = client.post(path, headers=auth(user))
        assert response.status_code == 202 and response.json()["status"] == "WAITING", response.text
    assert client.post(f"/orders/{release}/cancel", headers=auth(holder)).status_code < 300
    assert hold(client, screening, second, [1]).status_code == 409
    assert client.get(path, headers=auth(first)).json()["status"] == "OFFERED"
    assert hold(client, screening, first, [1]).status_code == 201
    assert client.get(path, headers=auth(first)).json()["status"] == "CLAIMED"
    assert client.get(path, headers=auth(second)).json()["status"] == "WAITING"


def test_metrics_access_and_request_id(client, admin):
    request_id = "frontrow-integration-test"
    response = client.get("/metrics", headers={**auth(admin), "X-Request-ID": request_id})
    assert response.status_code == 200 and response.headers["X-Request-ID"] == request_id
    assert "frontrow_holds_total" in response.text
    assert "frontrow_orders_total" in response.text
    assert client.get("/metrics", headers=auth(users(1)[0])).status_code == 403
