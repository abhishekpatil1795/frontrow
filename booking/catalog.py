import hashlib
import json

from fastapi import APIRouter, Request, Response

from booking.db import engine, rows, sql
from booking.optimization import cached_json

router = APIRouter()
MEALS = {"none": 0, "popcorn": 14900, "combo": 24900}
VENUES = [
    ("mumbai-bandra", "Mumbai", "Meridian Cinema", "Bandra"),
    ("mumbai-lower", "Mumbai", "The Assembly", "Lower Parel"),
    ("bengaluru-indira", "Bengaluru", "Meridian Cinema", "Indiranagar"),
    ("bengaluru-kora", "Bengaluru", "The Assembly", "Koramangala"),
    ("delhi-saket", "New Delhi", "Meridian Cinema", "Saket"),
    ("delhi-connaught", "New Delhi", "The Assembly", "Connaught Place"),
]
TITLES = [
    ("orbit", "Beyond Orbit", "MOVIE", "Science fiction", 124,
     "A pilot follows a signal beyond the edge of the solar system."),
    ("after-hours", "After Hours", "MOVIE", "Neo-noir", 108,
     "One night in the city, and a case that should have stayed closed."),
    ("dunes", "The Last Dune", "MOVIE", "Adventure", 116,
     "Two rivals cross a desert with one working compass between them."),
    ("midnight", "Midnight Sessions", "LIVE", "Live music", 90,
     "An intimate set of original jazz and soul under low lights."),
]


def ensure_sports_schedule(db, day):
    sql(db, """
        INSERT INTO show_titles (id,name,kind,genre,duration_minutes,description,category)
        VALUES ('football-city-derby','Mumbai City vs Bengaluru FC','LIVE','Football',120,
                'A fast-paced league night under the lights.','SPORTS')
        ON CONFLICT (id) DO UPDATE SET category='SPORTS'
    """)
    sql(db, """
        WITH candidates AS MATERIALIZED (
            SELECT nextval(pg_get_serial_sequence('events','id')) AS event_id,
                   v.id AS venue_id, t.id AS title_id, t.name,
                   (((CAST(:day AS date) + d.day_offset) + slot.slot)
                       AT TIME ZONE 'Asia/Kolkata') AS starts_at,
                   'LIVE' AS format, 89900 AS ticket
            FROM venues v
            CROSS JOIN show_titles t
            CROSS JOIN generate_series(0, 6) d(day_offset)
            CROSS JOIN (VALUES ('16:00'::time), ('20:00'::time)) slot(slot)
            WHERE v.venue_type='STADIUM' AND t.id='football-city-derby'
              AND NOT EXISTS (
                SELECT 1 FROM screenings sc WHERE sc.venue_id=v.id AND sc.title_id=t.id
                  AND sc.starts_at=(((CAST(:day AS date) + d.day_offset) + slot.slot)
                      AT TIME ZONE 'Asia/Kolkata') AND sc.format='LIVE'
              )
        ), new_events AS (
            INSERT INTO events (id,name,layout_id) OVERRIDING SYSTEM VALUE
            SELECT event_id,name,'stadium' FROM candidates RETURNING id
        ), new_screenings AS (
            INSERT INTO screenings (event_id,venue_id,title_id,starts_at,format,ticket_paise)
            SELECT c.event_id,c.venue_id,c.title_id,c.starts_at,c.format,c.ticket
            FROM candidates c JOIN new_events e ON e.id=c.event_id RETURNING event_id
        )
        INSERT INTO seats (event_id,id,seat_class)
        SELECT event_id, seat_id,
               CASE WHEN seat_id <= 12 THEN 'recliner'
                    WHEN seat_id <= 36 THEN 'premium' ELSE 'standard' END
        FROM new_screenings CROSS JOIN LATERAL generate_series(1,96) seat_id
    """, day=day)


def ensure_schedule():
    with engine.begin() as db:
        day = sql(db, "SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date").scalar_one()
        params = {"day": day}
        # Serialize first-time sports inventory on existing demo databases too.
        sql(db, "SELECT pg_advisory_xact_lock(238102026)")
        marker = """
            SELECT count(DISTINCT title_id) = 5 FROM screenings
            WHERE title_id IN ('orbit','after-hours','dunes','midnight','football-city-derby')
              AND starts_at >= ((CAST(:day AS date) + 6)::timestamp AT TIME ZONE 'Asia/Kolkata')
              AND starts_at < ((CAST(:day AS date) + 7)::timestamp AT TIME ZONE 'Asia/Kolkata')
        """
        if sql(db, marker, **params).scalar_one():
            return
        for key, city, name, district in VENUES:
            sql(db, "INSERT INTO venues (id,city,name,district) VALUES (:key,:city,:name,:district) ON CONFLICT DO NOTHING",
                key=key, city=city, name=name, district=district)
        for key, name, kind, genre, duration, description in TITLES:
            sql(db, "INSERT INTO show_titles (id,name,kind,genre,duration_minutes,description) VALUES (:key,:name,:kind,:genre,:duration,:description) ON CONFLICT DO NOTHING",
                key=key, name=name, kind=kind, genre=genre, duration=duration, description=description)
        sql(db, """
            WITH candidates AS MATERIALIZED (
                SELECT nextval(pg_get_serial_sequence('events','id')) AS event_id,
                       v.id AS venue_id, t.id AS title_id, t.name,
                       s.starts_at, f.format,
                       CASE f.format WHEN 'LIVE' THEN 49900 WHEN '3D' THEN 34900 ELSE 24900 END AS ticket
                FROM venues v CROSS JOIN show_titles t
                CROSS JOIN generate_series(0, 6) d(day_offset)
                JOIN (VALUES ('MOVIE', '2D', '14:30'::time), ('MOVIE', '2D', '18:00'::time),
                             ('MOVIE', '3D', '18:00'::time), ('LIVE', 'LIVE', '20:30'::time))
                     f(kind, format, slot) ON f.kind = t.kind
                CROSS JOIN LATERAL (
                    SELECT ((CAST(:day AS date) + d.day_offset) + f.slot)
                           AT TIME ZONE 'Asia/Kolkata' AS starts_at
                ) s
                WHERE v.venue_type <> 'STADIUM' AND t.category <> 'SPORTS'
                  AND (f.format <> '3D' OR t.id IN ('orbit', 'dunes'))
                  AND ((t.kind = 'LIVE') = (v.name = 'The Assembly'))
                  AND NOT EXISTS (
                    SELECT 1 FROM screenings sc WHERE sc.venue_id = v.id AND sc.title_id = t.id
                    AND sc.starts_at = s.starts_at AND sc.format = f.format
                  )
            ), new_events AS (
                INSERT INTO events (id, name) OVERRIDING SYSTEM VALUE
                SELECT event_id, name FROM candidates RETURNING id
            ), new_screenings AS (
                INSERT INTO screenings (event_id, venue_id, title_id, starts_at, format, ticket_paise)
                SELECT c.event_id, c.venue_id, c.title_id, c.starts_at, c.format, c.ticket
                FROM candidates c JOIN new_events e ON e.id = c.event_id RETURNING event_id
            )
            INSERT INTO seats (event_id, id)
            SELECT event_id, generate_series(1,48) FROM new_screenings
        """, **params)
        ensure_sports_schedule(db, day)


def read_catalog():
    with engine.connect() as db:
        return {
            "venues": [dict(x) for x in rows(db, "SELECT * FROM venues ORDER BY city, name")],
            "titles": [dict(x) for x in rows(db, "SELECT * FROM show_titles ORDER BY kind DESC, name")],
            "screenings": [dict(x) for x in rows(db, """
                SELECT event_id, venue_id, title_id, ticket_paise, format, l.row_count, l.column_count,
                       to_char(starts_at AT TIME ZONE 'Asia/Kolkata','YYYY-MM-DD') AS date,
                       to_char(starts_at AT TIME ZONE 'Asia/Kolkata','HH24:MI') AS time
                FROM screenings sc JOIN events e ON e.id=sc.event_id JOIN layouts l ON l.id=e.layout_id
                WHERE starts_at > statement_timestamp()
                ORDER BY starts_at, format, event_id
            """)],
            "meals": MEALS,
        }



@router.get("/catalog")
def catalog(request: Request):
    data = cached_json("booking:catalog:v1", 45, read_catalog, cache_if=lambda item: bool(item["screenings"]))
    payload = json.dumps(data, separators=(",", ":"), sort_keys=True).encode()
    tag = '"' + hashlib.sha256(payload).hexdigest() + '"'
    headers = {"ETag": tag, "Cache-Control": "public, max-age=0, must-revalidate"}
    validators = request.headers.get("If-None-Match", "").split(",")
    if any(value.strip().removeprefix("W/") in {"*", tag} for value in validators):
        return Response(status_code=304, headers=headers)
    return Response(payload, media_type="application/json", headers=headers)
