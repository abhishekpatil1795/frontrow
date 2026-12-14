import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import AwareDatetime, BaseModel, Field
from redis import RedisError
from sqlalchemy.exc import IntegrityError

from booking.auth import admin_only
from booking.db import engine, rows, sql
from booking.optimization import redis
from booking.waitlist import lock_inventory

router = APIRouter(prefix="/admin")
Admin = Annotated[dict, Depends(admin_only)]
Slug = Annotated[str, Path(pattern=r"^[a-z0-9-]{1,60}$")]


class Venue(BaseModel):
    city: str = Field(min_length=2, max_length=80)
    name: str = Field(min_length=2, max_length=120)
    district: str = Field(min_length=2, max_length=80)
    layout_id: Literal["studio", "classic", "grand"] = "classic"


class Title(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    kind: Literal["MOVIE", "LIVE"]
    genre: str = Field(min_length=2, max_length=50)
    duration_minutes: int = Field(ge=1, le=600)
    description: str = Field(min_length=1, max_length=500)


class Screening(BaseModel):
    venue_id: str = Field(pattern=r"^[a-z0-9-]{1,60}$")
    title_id: str = Field(pattern=r"^[a-z0-9-]{1,60}$")
    starts_at: AwareDatetime
    format: Literal["2D", "3D", "LIVE"]
    ticket_paise: int = Field(ge=2000, le=10_000_000)


def audit(db, user, resource, key, action, payload):
    sql(db, """
        INSERT INTO admin_audit(actor_id,resource,resource_id,action,details)
        VALUES (:actor,:resource,:key,:action,CAST(:details AS jsonb))
    """, actor=user["id"], resource=resource, key=str(key), action=action,
        details=json.dumps(payload.model_dump(mode="json")))


def invalidate():
    try:
        redis.delete("booking:catalog:v1")
    except RedisError:
        pass


@router.get("/catalog")
def inventory(_: Admin):
    with engine.connect() as db:
        return {
            "venues": [dict(r) for r in rows(db, "SELECT * FROM venues ORDER BY name")],
            "titles": [dict(r) for r in rows(db, "SELECT * FROM show_titles ORDER BY name")],
            "screenings": [dict(r) for r in rows(db, """
                SELECT * FROM screenings WHERE starts_at > statement_timestamp()
                ORDER BY starts_at,event_id LIMIT 100
            """)],
        }


@router.put("/venues/{key}")
def venue(key: Slug, payload: Venue, user: Admin):
    with engine.begin() as db:
        sql(db, """
            INSERT INTO venues(id,city,name,district,layout_id) VALUES (:key,:city,:name,:district,:layout_id)
            ON CONFLICT (id) DO UPDATE SET city=EXCLUDED.city,name=EXCLUDED.name,
                district=EXCLUDED.district,layout_id=EXCLUDED.layout_id
        """, key=key, **payload.model_dump())
        audit(db, user, "venue", key, "upsert", payload)
    invalidate()
    return {"id": key}


@router.put("/titles/{key}")
def title(key: Slug, payload: Title, user: Admin):
    with engine.begin() as db:
        previous = sql(db, "SELECT kind FROM show_titles WHERE id=:id FOR NO KEY UPDATE", id=key).scalar_one_or_none()
        if previous and previous != payload.kind:
            raise HTTPException(409, "Use a new title ID to change the kind")
        sql(db, """
            INSERT INTO show_titles (id,name,kind,genre,duration_minutes,description)
            VALUES (:key,:name,:kind,:genre,:duration_minutes,:description)
            ON CONFLICT (id) DO UPDATE SET name=EXCLUDED.name,genre=EXCLUDED.genre,
                duration_minutes=EXCLUDED.duration_minutes,description=EXCLUDED.description
        """, key=key, **payload.model_dump())
        audit(db, user, "title", key, "upsert", payload)
    invalidate()
    return {"id": key}


def screening_context(db, payload):
    context = sql(db, """
        SELECT t.name,t.kind,v.layout_id,l.row_count,l.column_count,
               :start > clock_timestamp() AS upcoming
        FROM venues v JOIN layouts l ON l.id=v.layout_id CROSS JOIN show_titles t
        WHERE v.id=:venue AND t.id=:title
    """, venue=payload.venue_id, title=payload.title_id, start=payload.starts_at).mappings().one_or_none()
    if not context:
        raise HTTPException(404, "Venue or title not found")
    if not context["upcoming"] or ((payload.format == "LIVE") != (context["kind"] == "LIVE")):
        raise HTTPException(422, "Choose an upcoming start and a format matching the title")
    return context


@router.post("/screenings", status_code=201)
def create_screening(payload: Screening, user: Admin):
    try:
        with engine.begin() as db:
            context = screening_context(db, payload)
            event = sql(db, "INSERT INTO events(name,layout_id) VALUES (:name,:layout) RETURNING id",
                        name=context["name"], layout=context["layout_id"]).scalar_one()
            sql(db, """
                INSERT INTO screenings(event_id,venue_id,title_id,starts_at,format,ticket_paise)
                VALUES (:event,:venue_id,:title_id,:starts_at,:format,:ticket_paise)
            """, event=event, **payload.model_dump())
            sql(db, """
                INSERT INTO seats(event_id,id,seat_class)
                SELECT :event, id, CASE
                  WHEN id <= :columns THEN 'recliner'
                  WHEN id <= :columns * 2 THEN 'premium'
                  ELSE 'standard' END
                FROM generate_series(1,:count) AS seats(id)
            """, event=event, columns=context["column_count"], count=context["row_count"] * context["column_count"])
            audit(db, user, "screening", event, "create", payload)
    except IntegrityError:
        raise HTTPException(409, "A matching screening already exists") from None
    invalidate()
    return {"event_id": event}


@router.put("/screenings/{event_id}")
def update_screening(event_id: int, payload: Screening, user: Admin):
    try:
        with engine.begin() as db:
            lock_inventory(db, event_id)
            context = screening_context(db, payload)
            updated = sql(db, """
                UPDATE screenings SET title_id=:title_id,starts_at=:starts_at,
                    format=:format,ticket_paise=:ticket_paise
                WHERE event_id=:event AND venue_id=:venue_id
                  AND NOT EXISTS (SELECT 1 FROM orders WHERE event_id=:event)
            """, event=event_id, **payload.model_dump())
            if not updated.rowcount:
                raise HTTPException(409, "A screening with booking activity or a different venue cannot be edited")
            sql(db, "UPDATE events SET name=:title WHERE id=:event",
                event=event_id, title=context["name"])
            audit(db, user, "screening", event_id, "update", payload)
    except IntegrityError:
        raise HTTPException(409, "A matching screening already exists") from None
    invalidate()
    return {"event_id": event_id}


class Promo(BaseModel):
    kind: Literal["percent", "flat"]
    value: int = Field(ge=1, le=10_000_000)
    expires_at: AwareDatetime
    total_limit: int = Field(ge=1, le=100_000)
    user_limit: int = Field(ge=1, le=100_000)


@router.put("/promos/{code}")
def promo(code: Annotated[str, Path(pattern=r"^[a-zA-Z0-9-]{1,24}$")], payload: Promo, user: Admin):
    if (payload.kind == "percent" and payload.value > 100) or payload.user_limit > payload.total_limit:
        raise HTTPException(422, "Invalid promotion limits")
    key = code.upper()
    with engine.begin() as db:
        sql(db, """
            INSERT INTO promos VALUES (:key,:kind,:value,:expires_at,:total_limit,:user_limit)
            ON CONFLICT (code) DO UPDATE SET kind=EXCLUDED.kind,value=EXCLUDED.value,
              expires_at=EXCLUDED.expires_at,total_limit=EXCLUDED.total_limit,user_limit=EXCLUDED.user_limit
        """, key=key, **payload.model_dump())
        audit(db, user, "promo", key, "upsert", payload)
    return {"code": key}
