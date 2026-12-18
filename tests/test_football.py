from booking.catalog import ensure_schedule
from test_booking import auth, client, hold, users


def test_football_matches_use_stadium_inventory(client):
    ensure_schedule()
    catalog = client.get("/catalog")
    assert catalog.status_code == 200, catalog.text
    data = catalog.json()
    title = next(item for item in data["titles"] if item["category"] == "SPORTS")
    stadium_ids = {v["id"] for v in data["venues"] if v["venue_type"] == "STADIUM"}
    for show in data["screenings"]:
        assert (show["title_id"] == title["id"]) == (show["venue_id"] in stadium_ids)
    stadium = next(item for item in data["venues"] if item["venue_type"] == "STADIUM")
    match = next(item for item in data["screenings"]
                 if item["title_id"] == title["id"] and item["venue_id"] == stadium["id"])
    assert match["format"] == "LIVE"
    assert match["row_count"] == 8
    assert match["column_count"] == 12

    seat_map = client.get(f"/events/{match['event_id']}/seats")
    assert seat_map.status_code == 200
    assert len(seat_map.json()) == 96
    assert {seat["seat_class"] for seat in seat_map.json()} == {"standard", "premium", "recliner"}


def test_football_seat_hold_uses_existing_transaction_guarantee(client):
    ensure_schedule()
    data = client.get("/catalog").json()
    match = next(item for item in data["screenings"] if item["title_id"] == "football-city-derby")
    available = next(seat["id"] for seat in client.get(f"/events/{match['event_id']}/seats").json()
                     if seat["state"] == "AVAILABLE")
    user = users(1)[0]
    response = hold(client, match["event_id"], user, [available])
    assert response.status_code == 201, response.text
    retry = hold(client, match["event_id"], user, [available], key=response.request.headers["Idempotency-Key"])
    assert retry.status_code == 201
    assert retry.json()["order_id"] == response.json()["order_id"]
