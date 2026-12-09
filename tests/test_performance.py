import json

from booking.auth import token
from test_booking import auth, client, compose, event, hold, users


def test_catalog_etag_304_and_short_cache(client):
    compose("exec", "-T", "redis", "redis-cli", "DEL", "booking:catalog:v1")
    initial = client.get("/catalog")
    assert initial.status_code == 200
    assert initial.json()["screenings"]
    etag = initial.headers["ETag"]
    conditional = client.get("/catalog", headers={"If-None-Match": "W/" + etag})
    assert conditional.status_code == 304
    assert conditional.content == b""
    assert conditional.headers["ETag"] == etag
    ttl = int(compose("exec", "-T", "redis", "redis-cli", "TTL", "booking:catalog:v1").stdout)
    assert 0 < ttl <= 45


def test_hold_and_cancel_invalidate_cache_and_notify_sse(client, event):
    user, = users(1)
    seats = f"/events/{event}/seats"
    assert client.get(seats).json()[0]["state"] == "AVAILABLE"
    with client.stream("GET", seats + "/stream") as response:
        assert response.status_code == 200
        lines = response.iter_lines()
        assert next(lines) == "event: ready"
        assert next(lines) == "data: {}"

        order = hold(client, event, user, [1])
        assert order.status_code == 201
        assert next(line for line in lines if line.startswith("event:")) == "event: seats"
        assert json.loads(next(lines).removeprefix("data: ")) == {"event_id": event}
        assert client.get(seats).json()[0]["state"] == "HELD"

        assert client.post(f"/orders/{order.json()['order_id']}/cancel", headers=auth(user)).status_code == 200
        assert next(line for line in lines if line.startswith("event:")) == "event: seats"
        assert client.get(seats).json()[0]["state"] == "AVAILABLE"


def test_order_history_cursor_keeps_list_and_single_order_api(client, event):
    user, outsider = users(2)
    identifiers = [hold(client, event, user, [seat]).json()["order_id"] for seat in [1, 2, 3]]
    result = client.get("/orders", headers=auth(user), params={"limit": 2})
    assert [row["id"] for row in result.json()] == identifiers[:0:-1]
    cursor = result.headers["X-Next-Cursor"]
    tail = client.get("/orders", headers=auth(user), params={"limit": 2, "cursor": cursor})
    assert [row["id"] for row in tail.json()] == identifiers[:1]
    assert "X-Next-Cursor" not in tail.headers
    assert client.get("/orders", headers=auth(user), params={"cursor": ":invalid"}).status_code == 422
    assert client.get(f"/orders/{identifiers[0]}", headers=auth(outsider)).status_code == 404
    assert client.get(f"/orders/{identifiers[0]}", headers=auth(user)).status_code == 200


def test_admin_recent_orders_has_a_stable_cursor(client, event):
    user, = users(1)
    for seat in [1, 2]:
        response = hold(client, event, user, [seat])
        order = response.json()["order_id"]
        assert client.post(f"/orders/{order}/cancel", headers=auth(user)).status_code == 200
    admin = auth(token(1, True))
    first = client.get("/admin/stats", headers=admin, params={"limit": 1}).json()
    second = client.get("/admin/stats", headers=admin,
                        params={"limit": 1, "cursor": first["next_cursor"]}).json()
    assert len(first["recent_orders"]) == len(second["recent_orders"]) == 1
    assert first["recent_orders"][0]["id"] != second["recent_orders"][0]["id"]
