import hashlib
import hmac
import os
import re
import secrets
import time
from typing import Literal
from urllib.parse import quote, urlencode
from uuid import UUID, uuid4

import httpx
import jwt
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from booking.auth import JWT_SECRET, token
from booking.config import DEV, flag
from booking.db import engine, sql
from booking.optimization import limit_otp, rate_limit
from booking.observability import OTP

router = APIRouter(prefix="/auth/wizard")
RESEND_KEY = os.getenv("RESEND_API_KEY")
EMAIL_FROM = os.getenv("OTP_EMAIL_FROM")
TWILIO_SID = os.getenv("TWILIO_ACCOUNT_SID")
TWILIO_TOKEN = os.getenv("TWILIO_AUTH_TOKEN")
TWILIO_FROM = os.getenv("TWILIO_FROM")
GOOGLE_ID = os.getenv("GOOGLE_CLIENT_ID")
GOOGLE_SECRET = os.getenv("GOOGLE_CLIENT_SECRET")
ORIGIN = (os.getenv("PUBLIC_SITE_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
GOOGLE_ENABLED = bool(GOOGLE_ID and GOOGLE_SECRET and ORIGIN)
DEMO_ENABLED = flag("DEMO_LOGIN_ENABLED", DEV)
CALLBACK = os.getenv("GOOGLE_REDIRECT_URI") or ORIGIN + "/auth/wizard/google/callback"
GOOGLE_FLOW = "frontrow_google_flow"
GOOGLE_TICKET = "frontrow_google_ticket"
MOBILE_PREFIXES = tuple(prefix.strip() for prefix in os.getenv("OTP_MOBILE_COUNTRY_CODES", "").split(",")
                        if prefix.strip())


class Challenge(BaseModel):
    method: Literal["email", "mobile", "demo"]
    identifier: str = Field(default="", max_length=254)


class Verification(BaseModel):
    challenge_id: UUID
    code: str = Field(pattern=r"^[0-9]{6}$")


@router.get("/methods")
def methods():
    return {"email": bool(RESEND_KEY and EMAIL_FROM), "mobile": bool(TWILIO_SID and TWILIO_TOKEN and TWILIO_FROM),
            "google": GOOGLE_ENABLED, "demo": DEMO_ENABLED}


def normalize(method, value):
    if method == "demo":
        return f"guest-{secrets.token_hex(8)}@example.test"
    value = value.strip().lower()
    if method == "email" and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
        return value
    if method == "mobile":
        cleaned = re.sub(r"[()\s-]", "", value)
        if re.fullmatch(r"\+[1-9][0-9]{7,14}", cleaned) and (not MOBILE_PREFIXES or cleaned.startswith(MOBILE_PREFIXES)):
            return cleaned
    raise HTTPException(422, "Enter a valid email address or a phone number with country code.")


def challenge_digest(challenge_id, code):
    return hmac.new(JWT_SECRET.encode(), f"frontrow-otp:{challenge_id}:{code}".encode(),
                    hashlib.sha256).hexdigest()


def deliver(method, recipient, code):
    content = f"Your Frontrow verification code is {code}. It expires in 10 minutes."
    try:
        with httpx.Client(timeout=8, trust_env=False) as client:
            if method == "email":
                response = client.post("https://api.resend.com/emails",
                                       headers={"Authorization": f"Bearer {RESEND_KEY}"},
                                       json={"from": EMAIL_FROM, "to": [recipient],
                                             "subject": "Your Frontrow sign-in code", "text": content})
            else:
                response = client.post(
                    f"https://api.twilio.com/2010-04-01/Accounts/{quote(TWILIO_SID, safe='')}/Messages.json",
                    auth=(TWILIO_SID, TWILIO_TOKEN),
                    data={"To": recipient, "From": TWILIO_FROM, "Body": content},
                )
            response.raise_for_status()
    except httpx.HTTPError:
        raise HTTPException(503, "Verification delivery is unavailable. Try again shortly.") from None


@router.post("/challenge", status_code=201)
def start(payload: Challenge, request: Request):
    rate_limit(request)
    if not methods()[payload.method]:
        raise HTTPException(503, "This sign-in method is not configured.")
    identifier = normalize(payload.method, payload.identifier)
    limit_otp(request, payload.method)
    challenge = uuid4()
    code = f"{secrets.randbelow(1_000_000):06d}"
    with engine.begin() as db:
        contact = f"otp:{payload.method}:{identifier}"
        sql(db, "SELECT pg_advisory_xact_lock(hashtextextended(:contact, 0))", contact=contact)
        previous = sql(db, """
            SELECT count(*) AS sent,
                   COALESCE(max(created_at) > now() - interval '45 seconds', false) AS too_soon
            FROM auth_challenges WHERE method = :method AND identifier = :identifier
              AND created_at > now() - interval '1 hour'
        """, method=payload.method, identifier=identifier).mappings().one()
        if previous["too_soon"] or previous["sent"] >= 5:
            raise HTTPException(429, "Please wait before requesting another code.")
        sql(db, """
            INSERT INTO auth_challenges (id, method, identifier, digest, expires_at)
            VALUES (:id,:method,:identifier,:digest,clock_timestamp() + interval '10 minutes')
        """, id=challenge, method=payload.method, identifier=identifier,
            digest=challenge_digest(challenge, code))
    if payload.method != "demo":
        deliver(payload.method, identifier, code)
    OTP.labels(payload.method).inc()
    result = {"challenge_id": challenge, "destination": identifier}
    if payload.method == "demo":
        result["demo_code"] = code
    return result


def verified_user(db, method, identifier):
    sql(db, "SELECT pg_advisory_xact_lock(hashtextextended(:subject, 0))",
        subject=f"login:{method}:{identifier}")
    user = sql(db, "SELECT user_id FROM auth_identities WHERE method=:method AND identifier=:identifier",
               method=method, identifier=identifier).scalar_one_or_none()
    if user is not None:
        return user
    user = sql(db, "INSERT INTO users (username,password_hash) VALUES (:username,'disabled') RETURNING id",
               username=f"verified-{uuid4().hex}").scalar_one()
    sql(db, "INSERT INTO auth_identities VALUES (:method,:identifier,:user)",
        method=method, identifier=identifier, user=user)
    return user


@router.post("/verify")
def verify(payload: Verification, request: Request):
    rate_limit(request)
    user = None
    with engine.begin() as db:
        row = sql(db, """
            UPDATE auth_challenges SET attempts = attempts + 1
            WHERE id=:id AND expires_at > clock_timestamp() AND consumed_at IS NULL AND attempts < 5
            RETURNING method, identifier, digest
        """, id=payload.challenge_id).mappings().one_or_none()
        if row and hmac.compare_digest(row["digest"], challenge_digest(payload.challenge_id, payload.code)):
            sql(db, "UPDATE auth_challenges SET consumed_at=clock_timestamp() WHERE id=:id", id=payload.challenge_id)
            user = verified_user(db, row["method"], row["identifier"])
    if user is None:
        raise HTTPException(401, "The code is incorrect, expired, or already used.")
    return {"access_token": token(user, False)}


def short_token(audience, **claims):
    return jwt.encode({"aud": audience, "exp": int(time.time()) + 300, **claims}, JWT_SECRET, algorithm="HS256")


def decode_short(value, audience):
    if not value:
        return {}
    try:
        return jwt.decode(value, JWT_SECRET, algorithms=["HS256"], audience=audience)
    except jwt.InvalidTokenError:
        return {}


@router.get("/google/start")
def google_start(request: Request):
    rate_limit(request)
    if not GOOGLE_ENABLED:
        raise HTTPException(503, "Google sign-in is not configured.")
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    import base64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = urlencode({"client_id": GOOGLE_ID, "redirect_uri": CALLBACK, "response_type": "code",
                       "scope": "openid email profile", "state": state, "code_challenge": challenge,
                       "code_challenge_method": "S256"})
    response = RedirectResponse("https://accounts.google.com/o/oauth2/v2/auth?" + query)
    response.set_cookie(GOOGLE_FLOW, short_token(GOOGLE_FLOW, state=state, verifier=verifier),
                        httponly=True, secure=ORIGIN.startswith("https://"), max_age=300, samesite="lax")
    return response


@router.get("/google/callback")
def google_callback(request: Request, state: str = "", code: str = ""):
    flow = decode_short(request.cookies.get(GOOGLE_FLOW), GOOGLE_FLOW)
    result = RedirectResponse("/?auth=error", status_code=303)
    result.delete_cookie(GOOGLE_FLOW)
    if not GOOGLE_ENABLED or not code or not state or not hmac.compare_digest(state, flow.get("state", "")):
        return result
    try:
        with httpx.Client(timeout=8, trust_env=False) as client:
            response = client.post("https://oauth2.googleapis.com/token",
                                   data={"code": code, "client_id": GOOGLE_ID, "client_secret": GOOGLE_SECRET,
                                         "redirect_uri": CALLBACK, "grant_type": "authorization_code",
                                         "code_verifier": flow["verifier"]})
            response.raise_for_status()
            access = response.json()["access_token"]
            response = client.get("https://openidconnect.googleapis.com/v1/userinfo",
                                  headers={"Authorization": f"Bearer {access}"})
            response.raise_for_status()
            profile = response.json()
    except (httpx.HTTPError, KeyError, ValueError):
        return result
    if profile.get("email_verified") is not True or not isinstance(profile.get("sub"), str):
        return result
    with engine.begin() as db:
        user = verified_user(db, "google", profile["sub"])
        if isinstance(profile.get("email"), str) and len(profile["email"]) <= 254:
            sql(db, "UPDATE users SET notification_email=:email WHERE id=:id",
                email=profile["email"], id=user)
    result.headers["location"] = "/?auth=google"
    result.set_cookie(GOOGLE_TICKET, short_token(GOOGLE_TICKET, user=user), httponly=True,
                      secure=ORIGIN.startswith("https://"), max_age=300, samesite="lax")
    return result


@router.post("/google/session")
def google_session(request: Request):
    from fastapi.responses import JSONResponse
    identity = decode_short(request.cookies.get(GOOGLE_TICKET), GOOGLE_TICKET)
    if "user" not in identity:
        raise HTTPException(401, "Google verification expired.")
    response = JSONResponse({"access_token": token(identity["user"], False)})
    response.delete_cookie(GOOGLE_TICKET)
    return response
