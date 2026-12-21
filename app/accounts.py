"""Accounts: sign-up, login, sessions, profile, photos, selfie check and account deletion.

Mounted by app/main.py under /api. The security choices, in one place:

- Passwords: scrypt with a random salt, compared in constant time. Never logged or returned.
- Sessions: a random token in an HttpOnly, SameSite=Lax cookie; only its sha256 is stored, so a
  leaked database can't be replayed as logins. Sessions expire after 7 days.
- CSRF: every state-changing request must carry `X-Spark-CSRF: 1`. A browser only lets a page add
  a custom header on same-origin requests (there is no CORS), so another site can't forge one.
- Brute force: failed logins are rate-limited per email and per IP; sign-ups per IP. In memory,
  which is fine for one process; production would use a shared store.
- Login errors are generic, and unknown emails cost the same time as wrong passwords.
- Uploads: judged by magic bytes, size-capped, re-encoded (EXIF/GPS stripped), stored under random
  names outside the static folder, served only to their owner.
"""

import hashlib
import hmac
import json
import base64
import functools
import os
import re
import secrets
import sqlite3
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Annotated, Callable, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from app.db import ROOT
from app.images import MAX_UPLOAD_BYTES, ImageRejected, clean_jpeg
from app.models import Dealbreaker, Gender, Paper, Persona, RelationshipGoal, Twin
from app.verification import get_verifier

SESSION_COOKIE = "sm_session"
SESSION_TTL_S = 7 * 24 * 3600
CSRF_HEADER = "X-Spark-CSRF"
MIN_AGE = 18
MAX_PHOTOS = 6
MULTIPART_OVERHEAD = 64 * 1024          # headers and boundaries around a file in a form upload

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1
MIN_PASSWORD_CHARS = 10
MAX_PASSWORD_CHARS = 128
COMMON_PASSWORDS = {
    "password", "password1", "password123", "passw0rd123", "1234567890", "12345678910",
    "qwertyuiop", "qwerty12345", "qwerty123456", "iloveyou123", "letmein1234", "welcome1234",
    "admin12345", "abc1234567", "1q2w3e4r5t", "sparkmirror", "sparkmirror1", "changeme123",
}

router = APIRouter(prefix="/api")


# ---------------------------------------------------------------- passwords

def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    b64 = lambda raw: base64.b64encode(raw).decode()
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${b64(salt)}${b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, expected = stored.split("$")
        if scheme != "scrypt":
            return False
        digest = _scrypt(password, base64.b64decode(salt), int(n), int(r), int(p))
        return hmac.compare_digest(digest, base64.b64decode(expected))
    except (ValueError, TypeError):
        return False


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32,
                          maxmem=128 * n * r * 2)


@functools.cache
def _dummy_hash() -> str:
    """Verified against when the email is unknown, so a miss takes as long as a wrong password."""
    return hash_password("not-a-real-password")


def password_problem(password: str, email: str) -> str | None:
    """Why a password is too weak, or None. Length first: it matters more than composition."""
    if len(password) < MIN_PASSWORD_CHARS:
        return f"Use at least {MIN_PASSWORD_CHARS} characters."
    if len(password) > MAX_PASSWORD_CHARS:
        return f"Use at most {MAX_PASSWORD_CHARS} characters."
    lowered = password.casefold()
    if lowered in COMMON_PASSWORDS or lowered == email or len(set(lowered)) < 4:
        return "That password is too easy to guess. Try a longer phrase."
    return None


# ---------------------------------------------------------------- rate limiting

class FailureLimiter:
    """Counts events per key in a sliding window; `blocked` once the limit is reached."""

    def __init__(self, limit: int, window_s: float, clock: Callable[[], float] = time.monotonic):
        self.limit, self.window_s, self.clock = limit, window_s, clock
        self._events: dict[str, deque[float]] = {}

    def _recent(self, key: str) -> deque[float]:
        events = self._events.setdefault(key, deque())
        cutoff = self.clock() - self.window_s
        while events and events[0] <= cutoff:
            events.popleft()
        return events

    def blocked(self, key: str) -> bool:
        return len(self._recent(key)) >= self.limit

    def add(self, key: str) -> None:
        if len(self._events) > 10_000:            # bound memory against a flood of random keys
            for old in [k for k in self._events if not self._recent(k)]:
                del self._events[old]
        self._recent(key).append(self.clock())

    def clear(self, key: str) -> None:
        self._events.pop(key, None)


@dataclass
class AuthLimits:
    """5 failed logins per 15 min (per email and per IP); 10 sign-ups an hour per IP.
    Locking by email lets a stranger slow down one account; that trade-off beats unlimited guessing."""
    login: FailureLimiter = field(default_factory=lambda: FailureLimiter(5, 15 * 60))
    signup: FailureLimiter = field(default_factory=lambda: FailureLimiter(10, 60 * 60))


def client_ip(request: Request) -> str:
    # X-Forwarded-For is client-controlled, so it is ignored; run uvicorn with --proxy-headers
    # behind a trusted proxy to get the real address here.
    return request.client.host if request.client else "unknown"


# ---------------------------------------------------------------- storage helpers

_DB: sqlite3.Connection | None = None      # set by init_accounts; photo_path_for_persona needs it


def uploads_dir() -> Path:
    """data/uploads, or SPARK_MIRROR_UPLOADS (tests use a temp folder)."""
    return Path(os.getenv("SPARK_MIRROR_UPLOADS") or ROOT / "data" / "uploads")


def init_accounts(app: FastAPI) -> None:
    """Call from the app's lifespan once app.state.db exists."""
    global _DB
    _DB = app.state.db
    app.state.auth_limits = AuthLimits()
    # Photos survive restarts with their accounts; a file no row points to belongs to nobody.
    folder = uploads_dir()
    if folder.is_dir():
        known = {row["filename"] for row in _DB.execute("SELECT filename FROM photos")}
        for stale in folder.glob("*.jpg"):
            if stale.name not in known:
                stale.unlink(missing_ok=True)


def photo_path_for_persona(persona_id: str) -> Path | None:
    """The first photo of the user who owns this persona (for the photo gate), or None."""
    if _DB is None:
        return None
    row = _DB.execute(
        "SELECT p.filename FROM photos p JOIN users u ON u.id = p.user_id "
        "WHERE u.persona_id = ? ORDER BY p.created_at, p.rowid LIMIT 1", (persona_id,)).fetchone()
    return uploads_dir() / row["filename"] if row else None


def _now() -> int:
    return int(time.time())


# ---------------------------------------------------------------- request models

_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                         pattern=r"^[^\x00-\x1f\x7f]+$")]
Name = Annotated[_Text, StringConstraints(max_length=40)]
Short = Annotated[_Text, StringConstraints(max_length=40)]
Place = Annotated[_Text, StringConstraints(max_length=60)]
Headline = Annotated[_Text, StringConstraints(max_length=140)]
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]+$")
FactKey = Literal["smokes", "wants_long_term", "drinks_heavily", "rude_to_staff"]

# What each fact, if chosen as a dealbreaker, rules out (same wording as app/companion.py).
FACT_DEALBREAKERS: dict[str, tuple[bool, str]] = {
    "smokes": (True, "Smoking"),
    "drinks_heavily": (True, "Heavy drinking"),
    "rude_to_staff": (True, "Rudeness to service staff"),
    "wants_long_term": (False, "Not wanting anything long-term"),
}


class SignupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254)
    password: str = Field(max_length=1024)        # real limits are in password_problem()
    name: Name
    birthdate: date
    accept_terms: bool = False
    accept_photo_check: bool = False

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        value = value.strip().casefold()
        if not _EMAIL.match(value):
            raise ValueError("That doesn't look like an email address.")
        return value


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254)
    password: str = Field(max_length=1024)


class FactsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    smokes: bool
    wants_long_term: bool
    drinks_heavily: bool
    rude_to_staff: bool


class ProfileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gender: Gender
    interested_in: list[Gender] = Field(min_length=1, max_length=3)
    city: Place
    job: Place
    headline: Headline
    self_traits: list[Short] = Field(max_length=8)
    values: list[Short] = Field(max_length=8)
    interests: list[Short] = Field(max_length=8)
    facts: FactsIn
    dealbreakers: list[FactKey] = Field(max_length=4)
    # Older clients that don't send it get long-term, the most common choice.
    relationship_goal: RelationshipGoal = "long_term"


# ---------------------------------------------------------------- sessions + guards

def require_csrf(request: Request) -> None:
    if request.headers.get(CSRF_HEADER) != "1":
        raise HTTPException(403, "Missing CSRF header.")


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _start_session(request: Request, response: Response, user_id: str) -> None:
    token = secrets.token_urlsafe(32)
    now = _now()
    db = request.app.state.db
    with db:
        db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        db.execute("INSERT INTO sessions (token_hash, user_id, created_at, expires_at) "
                   "VALUES (?, ?, ?, ?)", (_token_hash(token), user_id, now, now + SESSION_TTL_S))
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_TTL_S, path="/", httponly=True,
                        samesite="lax", secure=request.url.scheme == "https")


def optional_user(request: Request) -> sqlite3.Row | None:
    """The signed-in user's row, or None (no cookie, unknown token or expired session)."""
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    return request.app.state.db.execute(
        "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token_hash = ? AND s.expires_at > ?", (_token_hash(token), _now())).fetchone()


def require_user(request: Request) -> sqlite3.Row:
    user = optional_user(request)
    if user is None:
        raise HTTPException(401, "Please sign in.")
    return user


def check_owner(request: Request, persona_id: str) -> None:
    """Gate for routes that take a persona id: a user's own persona may only be used by them.
    Seeded people (demo humans and matches) stay open, and unknown ids fall through to the 404."""
    persona = request.app.state.personas.get(persona_id)
    if persona is None or persona.role != "user":
        return
    user = optional_user(request)
    if user is None:
        raise HTTPException(401, "Please sign in.")
    if user["persona_id"] != persona_id:
        raise HTTPException(403, "That profile isn't yours.")


def require_owner(request: Request, persona_id: str) -> None:
    """`Depends(require_owner)` for routes with a {persona_id} path parameter."""
    check_owner(request, persona_id)


def user_json(db: sqlite3.Connection, user: sqlite3.Row) -> dict:
    born = date.fromisoformat(user["birthdate"])
    photos = db.execute("SELECT id FROM photos WHERE user_id = ? ORDER BY created_at, rowid",
                        (user["id"],)).fetchall()
    verified = db.execute("SELECT status FROM verifications WHERE user_id = ?",
                          (user["id"],)).fetchone()
    return {"id": user["id"], "email": user["email"], "name": user["name"], "age": _age(born),
            "profile_complete": user["persona_id"] is not None,
            "verification": verified["status"] if verified else "none",
            "photos": [{"id": p["id"], "url": f"/api/photos/{p['id']}"} for p in photos],
            "persona_id": user["persona_id"], "profile": _profile_json(db, user["persona_id"])}


def _profile_json(db: sqlite3.Connection, persona_id: str | None) -> dict | None:
    """The saved profile in the shape PUT /api/me/profile takes, so the form can be prefilled."""
    row = persona_id and db.execute("SELECT data FROM personas WHERE id = ?", (persona_id,)).fetchone()
    if not row:
        return None
    p = json.loads(row["data"])
    paper = p.get("paper", {})
    return {"gender": p.get("gender"), "interested_in": p.get("interested_in", []),
            "city": p.get("city"), "job": p.get("job"), "headline": paper.get("headline", ""),
            "self_traits": paper.get("self_traits", []), "values": paper.get("values", []),
            "interests": paper.get("interests", []), "facts": p.get("facts", {}),
            "dealbreakers": [d["fact"] for d in p.get("dealbreakers", [])],
            "relationship_goal": p.get("relationship_goal") or "long_term"}


def _age(born: date, today: date | None = None) -> int:
    today = today or date.today()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


# ---------------------------------------------------------------- sign-up, login, logout, me

@router.post("/auth/signup", status_code=201, dependencies=[Depends(require_csrf)])
def signup(body: SignupIn, request: Request, response: Response):
    limits: AuthLimits = request.app.state.auth_limits
    ip = f"ip:{client_ip(request)}"
    if limits.signup.blocked(ip):
        raise HTTPException(429, "Too many sign-ups from here. Try again later.")
    limits.signup.add(ip)
    if not (body.accept_terms and body.accept_photo_check):
        raise HTTPException(400, "Please accept the terms and the photo check to continue.")
    if _age(body.birthdate) < MIN_AGE:
        raise HTTPException(400, f"Spark Mirror is for adults {MIN_AGE}+")
    if body.birthdate.year < 1900:
        raise HTTPException(422, "That birthdate doesn't look right.")
    problem = password_problem(body.password, body.email)
    if problem:
        raise HTTPException(422, problem)

    user_id = f"usr-{secrets.token_hex(8)}"
    db: sqlite3.Connection = request.app.state.db
    try:
        with db:
            db.execute(
                "INSERT INTO users (id, email, name, password_hash, birthdate, consented_at, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, body.email, body.name, hash_password(body.password),
                 body.birthdate.isoformat(), _now(), _now()))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "An account with that email already exists.") from None
    _start_session(request, response, user_id)
    user = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return {"user": user_json(db, user)}


@router.post("/auth/login", dependencies=[Depends(require_csrf)])
def login(body: LoginIn, request: Request, response: Response):
    limits: AuthLimits = request.app.state.auth_limits
    email = body.email.strip().casefold()
    keys = (f"email:{email}", f"ip:{client_ip(request)}")
    if any(limits.login.blocked(k) for k in keys):
        raise HTTPException(429, "Too many failed attempts. Try again in a few minutes.")
    db: sqlite3.Connection = request.app.state.db
    user = db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    # Hash either way, so a missing account takes as long as a wrong password.
    ok = verify_password(body.password, user["password_hash"] if user else _dummy_hash())
    if not (user and ok):
        for key in keys:
            limits.login.add(key)
        raise HTTPException(401, "Email or password is wrong.")
    limits.login.clear(keys[0])
    _start_session(request, response, user["id"])
    return {"user": user_json(db, user)}


@router.post("/auth/logout", status_code=204, dependencies=[Depends(require_csrf)])
def logout(request: Request, response: Response):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with request.app.state.db as db:
            db.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))
    response.delete_cookie(SESSION_COOKIE, path="/")


@router.get("/me")
def me(request: Request, user: sqlite3.Row = Depends(require_user)):
    return {"user": user_json(request.app.state.db, user)}


# ---------------------------------------------------------------- profile -> persona

def empty_twin() -> Twin:
    """A new user has shown the companion nothing yet; traits arrive from the chat."""
    return Twin(traits=[], pacing="unknown yet", humor="not shown yet",
                conflict_style="not shown yet", stress_response="not shown yet",
                voice_anchors=[], private_goals=["find someone who fits how I actually am"])


def _persona_from_profile(user: sqlite3.Row, persona_id: str, profile: ProfileIn,
                          twin: Twin) -> Persona:
    return Persona(
        id=persona_id, role="user", name=user["name"],
        age=_age(date.fromisoformat(user["birthdate"])), job=profile.job, city=profile.city,
        gender=profile.gender, interested_in=list(dict.fromkeys(profile.interested_in)),
        facts=profile.facts.model_dump(), relationship_goal=profile.relationship_goal,
        dealbreakers=[Dealbreaker(fact=f, rejects=FACT_DEALBREAKERS[f][0],
                                  label=FACT_DEALBREAKERS[f][1])
                      for f in dict.fromkeys(profile.dealbreakers)],
        paper=Paper(headline=profile.headline, self_traits=profile.self_traits,
                    values=profile.values, interests=profile.interests),
        twin=twin)


@router.put("/me/profile", dependencies=[Depends(require_csrf)])
def save_profile(body: ProfileIn, request: Request, user: sqlite3.Row = Depends(require_user)):
    """First save creates the user's persona (u-<hex>); later saves update its paper profile."""
    app = request.app
    db: sqlite3.Connection = app.state.db
    existing = app.state.personas.get(user["persona_id"]) if user["persona_id"] else None
    persona_id = existing.id if existing else f"u-{secrets.token_hex(6)}"
    persona = _persona_from_profile(user, persona_id, body, existing.twin if existing else empty_twin())
    data = persona.model_dump_json()
    with db:
        if existing:
            db.execute("UPDATE personas SET data = ? WHERE id = ?", (data, persona_id))
        else:
            db.execute("INSERT INTO personas (id, role, data) VALUES (?, 'user', ?)",
                       (persona_id, data))
        db.execute("UPDATE users SET profile = ?, persona_id = ? WHERE id = ?",
                   (body.model_dump_json(), persona_id, user["id"]))
    app.state.personas[persona_id] = persona
    companion = app.state.companions.get(persona_id)
    if companion is not None:
        companion.paper = persona.paper       # the chat keeps going; only the paper side changes
    fresh = db.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    return {"user": user_json(db, fresh)}


def store_twin(app: FastAPI, persona: Persona, twin: Twin) -> Persona:
    """Save a rebuilt twin on a user's persona (memory + database). Called by POST /api/twin/.../build."""
    updated = persona.model_copy(update={"twin": twin})
    with app.state.db as db:
        db.execute("UPDATE personas SET data = ? WHERE id = ?", (updated.model_dump_json(), persona.id))
    app.state.personas[persona.id] = updated
    return updated


# ---------------------------------------------------------------- photos

async def _read_upload(request: Request) -> bytes:
    """The single file in a multipart form (field "file"), size-checked before and after parsing."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_UPLOAD_BYTES + MULTIPART_OVERHEAD:
        raise HTTPException(413, "That file is too large (5 MB at most).")
    try:
        form = await request.form(max_files=1, max_fields=1)
    except Exception:                                  # malformed or over-limit multipart body
        raise HTTPException(400, "Send the image as a form upload in the field 'file'.") from None
    upload = form.get("file")
    if not isinstance(upload, UploadFile):
        raise HTTPException(400, "Send the image as a form upload in the field 'file'.")
    data = await upload.read(MAX_UPLOAD_BYTES + 1)
    await upload.close()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "That file is too large (5 MB at most).")
    return data


def _save_photo(db: sqlite3.Connection, user_id: str, raw: bytes) -> dict:
    try:
        jpeg = clean_jpeg(raw)
    except ImageRejected as err:
        raise HTTPException(415, str(err)) from None
    photo_id = secrets.token_urlsafe(9)
    filename = f"{secrets.token_hex(16)}.jpg"
    folder = uploads_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / filename).write_bytes(jpeg)
    with db:
        db.execute("INSERT INTO photos (id, user_id, filename, created_at) VALUES (?, ?, ?, ?)",
                   (photo_id, user_id, filename, _now()))
    return {"id": photo_id, "url": f"/api/photos/{photo_id}"}


@router.post("/me/photos", status_code=201, dependencies=[Depends(require_csrf)])
async def upload_photo(request: Request, user: sqlite3.Row = Depends(require_user)):
    db: sqlite3.Connection = request.app.state.db
    count = db.execute("SELECT COUNT(*) FROM photos WHERE user_id = ?", (user["id"],)).fetchone()[0]
    if count >= MAX_PHOTOS:
        raise HTTPException(409, f"You can have up to {MAX_PHOTOS} photos. Remove one first.")
    raw = await _read_upload(request)
    return await run_in_threadpool(_save_photo, db, user["id"], raw)    # decoding is CPU work


def _owned_photo(db: sqlite3.Connection, photo_id: str, user_id: str) -> sqlite3.Row:
    row = db.execute("SELECT * FROM photos WHERE id = ? AND user_id = ?",
                     (photo_id, user_id)).fetchone()
    if row is None:
        raise HTTPException(404, "No such photo.")    # same answer for "not yours" and "not there"
    return row


@router.get("/photos/{photo_id}")
def get_photo(photo_id: str, request: Request, user: sqlite3.Row = Depends(require_user)):
    row = _owned_photo(request.app.state.db, photo_id, user["id"])
    path = uploads_dir() / row["filename"]
    if not path.is_file():
        raise HTTPException(404, "No such photo.")
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "private, no-store",
                                 "X-Content-Type-Options": "nosniff"})


def _remove_photo_file(filename: str) -> None:
    (uploads_dir() / filename).unlink(missing_ok=True)


@router.delete("/me/photos/{photo_id}", status_code=204, dependencies=[Depends(require_csrf)])
def delete_photo(photo_id: str, request: Request, user: sqlite3.Row = Depends(require_user)):
    db: sqlite3.Connection = request.app.state.db
    row = _owned_photo(db, photo_id, user["id"])
    with db:
        db.execute("DELETE FROM photos WHERE id = ?", (photo_id,))
    _remove_photo_file(row["filename"])
    return Response(status_code=204)


# ---------------------------------------------------------------- selfie check (demo stub)

@router.post("/me/verify", dependencies=[Depends(require_csrf)])
async def verify_selfie(request: Request, user: sqlite3.Row = Depends(require_user)):
    """Run the selfie through the verification provider. The selfie stays in memory."""
    db: sqlite3.Connection = request.app.state.db
    if not db.execute("SELECT 1 FROM photos WHERE user_id = ?", (user["id"],)).fetchone():
        raise HTTPException(409, "Add at least one profile photo first.")
    selfie = await _read_upload(request)
    try:
        result = await run_in_threadpool(get_verifier().verify, selfie)
    except ImageRejected as err:
        raise HTTPException(415, str(err)) from None
    with db:
        db.execute("INSERT OR REPLACE INTO verifications (user_id, status, provider, created_at) "
                   "VALUES (?, ?, ?, ?)", (user["id"], result.status, result.provider, _now()))
    return {"verification": result.status, "note": result.note}


# ---------------------------------------------------------------- delete my account

@router.delete("/me", status_code=204, dependencies=[Depends(require_csrf)])
def delete_account(request: Request, response: Response,
                   user: sqlite3.Row = Depends(require_user)):
    """Remove everything we hold about the user: sessions, photos (files too), the check result,
    their persona with any dates it was in, and the account itself."""
    app = request.app
    db: sqlite3.Connection = app.state.db
    persona_id = user["persona_id"]
    filenames = [r["filename"] for r in
                 db.execute("SELECT filename FROM photos WHERE user_id = ?", (user["id"],))]
    with db:
        db.execute("DELETE FROM sessions WHERE user_id = ?", (user["id"],))
        db.execute("DELETE FROM photos WHERE user_id = ?", (user["id"],))
        db.execute("DELETE FROM verifications WHERE user_id = ?", (user["id"],))
        db.execute("DELETE FROM users WHERE id = ?", (user["id"],))
        if persona_id:
            sessions = "SELECT id FROM date_sessions WHERE persona_a = ? OR persona_b = ?"
            for table in ("date_turns", "checkpoints"):
                db.execute(f"DELETE FROM {table} WHERE session_id IN ({sessions})",
                           (persona_id, persona_id))
            db.execute("DELETE FROM date_sessions WHERE persona_a = ? OR persona_b = ?",
                       (persona_id, persona_id))
            db.execute("DELETE FROM personas WHERE id = ?", (persona_id,))
    for name in filenames:
        _remove_photo_file(name)
    if persona_id:
        app.state.personas.pop(persona_id, None)
        app.state.companions.pop(persona_id, None)
    response.delete_cookie(SESSION_COOKIE, path="/")
