"""Accounts: sign-up, sessions, profile -> persona, photos, selfie check, deletion. No network."""

import io
import re

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import accounts
from app.images import MAX_SIDE
from app.main import app, pool
from app.models import Trait

CSRF = {"X-Spark-CSRF": "1"}
PASSWORD = "correct horse battery"

PROFILE = {
    "gender": "woman", "interested_in": ["man"], "city": "Oslo", "job": "Teacher",
    "headline": "Hiker who reads", "self_traits": ["curious"], "values": ["honesty"],
    "interests": ["hiking", "books"],
    "facts": {"smokes": False, "wants_long_term": True, "drinks_heavily": False,
              "rude_to_staff": False},
    "dealbreakers": ["smokes"],
}


@pytest.fixture()
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("MODE", "replay")
    monkeypatch.setenv("SPARK_MIRROR_DB", str(tmp_path / "accounts.db"))
    monkeypatch.setenv("SPARK_MIRROR_UPLOADS", str(tmp_path / "uploads"))
    with TestClient(app) as c:
        yield c


def call(client, method, url, **kwargs):
    """A state-changing request, with the CSRF header a real page would send."""
    kwargs["headers"] = {**CSRF, **kwargs.get("headers", {})}
    return client.request(method, url, **kwargs)


def signup_body(email="ada@example.com", **over):
    body = {"email": email, "password": PASSWORD, "name": "Ada", "birthdate": "1995-04-12",
            "accept_terms": True, "accept_photo_check": True}
    return {**body, **over}


def signup(client, email="ada@example.com", **over):
    return call(client, "POST", "/api/auth/signup", json=signup_body(email, **over))


def other_client():
    """A second browser (own cookie jar) against the same running app."""
    return TestClient(app)


def photo_bytes(fmt="JPEG", size=(64, 48), exif=False) -> bytes:
    image = Image.new("RGB", size, (200, 80, 120))
    buf = io.BytesIO()
    if exif:
        tags = Image.Exif()
        gps = tags.get_ifd(0x8825)
        gps[1], gps[2], gps[3], gps[4] = "N", (59.0, 54.0, 0.0), "E", (10.0, 45.0, 0.0)
        tags[0x010F] = "SecretCam"
        image.save(buf, fmt, exif=tags)
    else:
        image.save(buf, fmt)
    return buf.getvalue()


def upload(client, data: bytes, url="/api/me/photos", name="me.jpg", **kwargs):
    return call(client, "POST", url, files={"file": (name, data, "image/jpeg")}, **kwargs)


def upload_files(tmp_path):
    folder = tmp_path / "uploads"
    return sorted(folder.glob("*")) if folder.exists() else []


# ---------------------------------------------------------------- sign-up, login, logout, me

def test_signup_me_logout_login_happy_path(client):
    created = signup(client)
    assert created.status_code == 201
    user = created.json()["user"]
    assert user["email"] == "ada@example.com" and user["profile_complete"] is False
    assert user["verification"] == "none" and user["photos"] == [] and user["persona_id"] is None
    assert "password" not in created.text and "birthdate" not in created.text

    assert client.get("/api/me").json()["user"]["id"] == user["id"]      # signed in by sign-up

    assert call(client, "POST", "/api/auth/logout").status_code == 204
    assert client.get("/api/me").status_code == 401

    login = call(client, "POST", "/api/auth/login",
                 json={"email": "ADA@example.com", "password": PASSWORD})
    assert login.status_code == 200 and login.json()["user"]["id"] == user["id"]
    assert client.get("/api/me").status_code == 200


def test_me_needs_a_session(client):
    assert client.get("/api/me").status_code == 401
    client.cookies.set("sm_session", "not-a-real-token")
    assert client.get("/api/me").status_code == 401


def test_under_18_and_missing_consent_are_rejected(client):
    young = signup(client, birthdate="2015-01-01")
    assert young.status_code == 400 and "18+" in young.json()["detail"]
    future = signup(client, email="f@example.com", birthdate="2999-01-01")
    assert future.status_code == 400
    assert signup(client, email="t@example.com", accept_terms=False).status_code == 400
    assert signup(client, email="p@example.com", accept_photo_check=False).status_code == 400
    assert signup(client, email="n@example.com", accept_terms=None).status_code == 422
    assert client.get("/api/me").status_code == 401            # nothing was created


@pytest.mark.parametrize("password", ["short", "Password123", "aaaaaaaaaaaa", "ada@example.com"])
def test_weak_passwords_are_rejected(client, password):
    assert signup(client, password=password).status_code == 422


def test_bad_email_and_unknown_fields_are_422(client):
    assert signup(client, email="not-an-email").status_code == 422
    assert signup(client, is_admin=True).status_code == 422


def test_duplicate_email_is_409_even_in_another_case(client):
    assert signup(client).status_code == 201
    assert signup(other_client(), email="ADA@Example.com").status_code == 409


def test_wrong_password_and_unknown_email_get_the_same_generic_401(client):
    signup(client)
    bad = call(other_client(), "POST", "/api/auth/login",
               json={"email": "ada@example.com", "password": "wrong password!"})
    unknown = call(other_client(), "POST", "/api/auth/login",
                   json={"email": "nobody@example.com", "password": "wrong password!"})
    assert bad.status_code == unknown.status_code == 401
    assert bad.json() == unknown.json() == {"detail": "Email or password is wrong."}


def test_login_is_rate_limited_after_five_failures(client):
    signup(client)
    other = other_client()
    attempt = {"email": "ada@example.com", "password": "wrong password!"}
    for _ in range(5):
        assert call(other, "POST", "/api/auth/login", json=attempt).status_code == 401
    assert call(other, "POST", "/api/auth/login", json=attempt).status_code == 429
    # Even the right password is refused while blocked.
    right = {"email": "ada@example.com", "password": PASSWORD}
    assert call(other, "POST", "/api/auth/login", json=right).status_code == 429


def test_signup_is_rate_limited_per_ip(client):
    codes = [signup(client, email=f"user{i}@example.com", password="x").status_code
             for i in range(11)]            # too-short password: counted, never created
    assert codes[:10] == [422] * 10 and codes[10] == 429


def test_state_changing_requests_need_the_csrf_header(client):
    assert client.post("/api/auth/signup", json=signup_body()).status_code == 403
    signup(client)
    assert client.post("/api/auth/login", json={"email": "a@b.co", "password": "x"}).status_code == 403
    assert client.post("/api/auth/logout").status_code == 403
    assert client.put("/api/me/profile", json=PROFILE).status_code == 403
    assert client.post("/api/me/photos", files={"file": ("a.jpg", photo_bytes())}).status_code == 403
    assert client.post("/api/me/verify", files={"file": ("a.jpg", photo_bytes())}).status_code == 403
    assert client.delete("/api/me").status_code == 403
    assert client.get("/api/me").status_code == 200            # still signed in; GETs need no header


def test_session_cookie_flags(client):
    cookie = signup(client).headers["set-cookie"]
    lowered = cookie.lower()
    assert cookie.startswith("sm_session=")
    assert "httponly" in lowered and "samesite=lax" in lowered
    assert "path=/" in lowered and "max-age=604800" in lowered
    assert "secure" not in lowered                       # plain http in tests
    secure = TestClient(app, base_url="https://testserver")
    assert "secure" in signup(secure, email="s@example.com").headers["set-cookie"].lower()


def test_only_a_hash_of_the_session_token_is_stored(client):
    signup(client)
    token = client.cookies.get("sm_session")
    stored = [r["token_hash"] for r in app.state.db.execute("SELECT token_hash FROM sessions")]
    assert stored and token not in stored
    row = app.state.db.execute("SELECT password_hash FROM users").fetchone()
    assert row["password_hash"].startswith("scrypt$16384$8$1$") and PASSWORD not in row[0]


def test_expired_sessions_stop_working(client):
    signup(client)
    app.state.db.execute("UPDATE sessions SET expires_at = 1")
    assert client.get("/api/me").status_code == 401


# ---------------------------------------------------------------- profile -> persona

def complete_profile(client, **over):
    return call(client, "PUT", "/api/me/profile", json={**PROFILE, **over})


def test_profile_creates_a_persona_the_matcher_can_use(client):
    signup(client)
    done = complete_profile(client)
    assert done.status_code == 200
    user = done.json()["user"]
    persona_id = user["persona_id"]
    assert user["profile_complete"] and re.fullmatch(r"u-[0-9a-f]{12}", persona_id)

    persona = app.state.personas[persona_id]
    assert persona.role == "user" and persona.name == "Ada" and persona.age >= 18
    assert persona.paper.headline == "Hiker who reads"
    assert [d.label for d in persona.dealbreakers] == ["Smoking"]
    assert persona.twin.traits == []
    assert app.state.db.execute("SELECT role FROM personas WHERE id = ?",
                                (persona_id,)).fetchone()["role"] == "user"

    # Their pool is the seeded matches only; Maya's and Dev's never include a user.
    seeded = [p for p in app.state.personas.values() if p.role == "match"]
    assert len(client.get(f"/api/matches/{persona_id}").json()) == len(seeded)
    assert len(client.get("/api/matches/maya").json()) == len(seeded)
    assert len(client.get("/api/matches/dev").json()) == len(seeded)
    assert all(p.role == "match" for p in pool())

    # Editing the profile updates the same persona.
    edited = complete_profile(client, city="Bergen").json()["user"]
    assert edited["persona_id"] == persona_id
    assert app.state.personas[persona_id].city == "Bergen"


def test_a_user_can_start_dates_with_seeded_matches(client):
    signup(client)
    persona_id = complete_profile(client).json()["user"]["persona_id"]
    started = call(client, "POST", "/api/dates", json={"persona_id": persona_id})
    assert started.status_code == 200 and started.json()["date_ids"]


def test_profile_validation(client):
    signup(client)
    assert complete_profile(client, gender="robot").status_code == 422
    assert complete_profile(client, city="x" * 61).status_code == 422
    assert complete_profile(client, interests=["a"] * 9).status_code == 422
    assert complete_profile(client, headline="line\nbreak").status_code == 422
    assert complete_profile(client, dealbreakers=["likes_cats"]).status_code == 422
    assert complete_profile(client, facts={"smokes": False}).status_code == 422
    assert call(client, "PUT", "/api/me/profile", json=PROFILE).status_code == 200
    anonymous = call(other_client(), "PUT", "/api/me/profile", json=PROFILE)
    assert anonymous.status_code == 401


def test_only_the_owner_may_use_a_users_persona(client):
    signup(client)
    persona_id = complete_profile(client).json()["user"]["persona_id"]
    stranger = other_client()
    signup(stranger, email="bob@example.com", name="Bob")
    nobody = other_client()

    for who, expected in ((client, 200), (stranger, 403), (nobody, 401)):
        assert who.get(f"/api/twin/{persona_id}").status_code == expected
        assert who.get(f"/api/matches/{persona_id}").status_code == expected
        assert call(who, "POST", f"/api/twin/{persona_id}/build").status_code == expected
        assert call(who, "POST", "/api/dates",
                    json={"persona_id": persona_id}).status_code in (expected, 409)
    assert call(nobody, "POST", f"/api/companion/{persona_id}/chat",
                json={"text": "hi"}).status_code == 401
    assert call(stranger, "POST", f"/api/twin/{persona_id}/dispute",
                json={"trait": "x"}).status_code == 403
    # Seeded people stay open, as before.
    assert nobody.get("/api/twin/maya").status_code == 200


def test_building_the_twin_saves_it_on_the_users_persona(client):
    signup(client)
    persona_id = complete_profile(client).json()["user"]["persona_id"]
    state = accounts_companion(persona_id)
    state.traits.append(Trait(name="plans ahead", evidence="I booked it weeks ago", confidence=0.8))
    built = call(client, "POST", f"/api/twin/{persona_id}/build").json()["twin"]
    assert [t["name"] for t in built["traits"]] == ["plans ahead"]
    assert [t.name for t in app.state.personas[persona_id].twin.traits] == ["plans ahead"]
    saved = app.state.db.execute("SELECT data FROM personas WHERE id = ?", (persona_id,)).fetchone()
    assert "plans ahead" in saved["data"]


def accounts_companion(persona_id):
    from app.main import companion_for
    return companion_for(app.state.personas[persona_id])


# ---------------------------------------------------------------- photos

def test_upload_reencodes_to_jpeg_and_strips_exif_and_gps(client, tmp_path):
    signup(client)
    original = photo_bytes(exif=True)
    assert Image.open(io.BytesIO(original)).getexif().get_ifd(0x8825), "test photo must carry GPS"

    created = upload(client, original)
    assert created.status_code == 201
    photo = created.json()
    assert photo["url"] == f"/api/photos/{photo['id']}"

    [stored] = upload_files(tmp_path)
    raw = stored.read_bytes()
    assert stored.suffix == ".jpg" and raw.startswith(b"\xff\xd8\xff")
    assert b"Exif" not in raw and b"SecretCam" not in raw
    assert not Image.open(io.BytesIO(raw)).getexif()

    served = client.get(photo["url"])
    assert served.status_code == 200 and served.headers["content-type"] == "image/jpeg"
    assert served.headers["cache-control"] == "private, no-store"
    assert client.get("/api/me").json()["user"]["photos"] == [photo]


def test_png_and_webp_become_jpeg_and_big_images_shrink(client, tmp_path):
    signup(client)
    assert upload(client, photo_bytes("PNG")).status_code == 201
    assert upload(client, photo_bytes("WEBP")).status_code == 201
    assert upload(client, photo_bytes(size=(3200, 2400))).status_code == 201
    for path in upload_files(tmp_path):
        image = Image.open(path)
        assert image.format == "JPEG" and max(image.size) <= MAX_SIDE


def test_non_images_and_oversize_uploads_are_rejected(client, tmp_path):
    signup(client)
    assert upload(client, b"just some text", name="me.jpg").status_code == 415
    assert upload(client, b"<svg xmlns='http://www.w3.org/2000/svg'/>", name="a.png").status_code == 415
    assert upload(client, b"\xff\xd8\xff" + b"garbage" * 20).status_code == 415   # JPEG header, no image
    assert upload(client, b"\xff\xd8\xff" + b"\0" * (5 * 1024 * 1024 + 10)).status_code == 413
    assert client.post("/api/me/photos", headers=CSRF, data={"file": "text"}).status_code == 400
    assert upload_files(tmp_path) == []
    assert call(other_client(), "POST", "/api/me/photos",
                files={"file": ("a.jpg", photo_bytes())}).status_code == 401


def test_a_user_can_have_six_photos_not_seven(client):
    signup(client)
    for _ in range(6):
        assert upload(client, photo_bytes()).status_code == 201
    assert upload(client, photo_bytes()).status_code == 409
    assert len(client.get("/api/me").json()["user"]["photos"]) == 6


def test_another_user_cannot_fetch_your_photo(client):
    signup(client)
    url = upload(client, photo_bytes()).json()["url"]
    stranger = other_client()
    signup(stranger, email="bob@example.com", name="Bob")
    assert stranger.get(url).status_code == 404
    assert other_client().get(url).status_code == 401
    assert call(stranger, "DELETE", url.replace("/photos/", "/me/photos/")).status_code == 404
    assert client.get(url).status_code == 200


def test_deleting_a_photo_removes_the_file(client, tmp_path):
    signup(client)
    photo = upload(client, photo_bytes()).json()
    assert call(client, "DELETE", f"/api/me/photos/{photo['id']}").status_code == 204
    assert upload_files(tmp_path) == []
    assert client.get(photo["url"]).status_code == 404


def test_photos_are_never_served_as_static_files(client, tmp_path):
    signup(client)
    upload(client, photo_bytes())
    [stored] = upload_files(tmp_path)
    assert client.get(f"/data/uploads/{stored.name}").status_code == 404
    assert client.get(f"/uploads/{stored.name}").status_code == 404


def test_photo_path_for_persona_finds_the_owners_first_photo(client, tmp_path):
    signup(client)
    persona_id = complete_profile(client).json()["user"]["persona_id"]
    assert accounts.photo_path_for_persona(persona_id) is None
    upload(client, photo_bytes())
    path = accounts.photo_path_for_persona(persona_id)
    assert path is not None and path.is_file() and path.parent == tmp_path / "uploads"
    assert accounts.photo_path_for_persona("maya") is None


# ---------------------------------------------------------------- selfie check

def test_verify_needs_a_profile_photo_first(client):
    signup(client)
    assert upload(client, photo_bytes(), url="/api/me/verify").status_code == 409


def test_verify_returns_demo_verified_and_stores_nothing(client, tmp_path):
    signup(client)
    upload(client, photo_bytes())
    files_before = upload_files(tmp_path)
    rows_before = app.state.db.total_changes

    result = upload(client, photo_bytes(exif=True), url="/api/me/verify")
    assert result.status_code == 200
    body = result.json()
    assert body["verification"] == "demo_verified"
    assert "Demo check only" in body["note"] and "no face matching" in body["note"]

    assert upload_files(tmp_path) == files_before               # the selfie was never written
    row = app.state.db.execute("SELECT * FROM verifications").fetchone()
    assert set(row.keys()) == {"user_id", "status", "provider", "created_at"}   # outcome only
    assert app.state.db.total_changes == rows_before + 1
    assert client.get("/api/me").json()["user"]["verification"] == "demo_verified"


def test_verify_rejects_a_non_image_selfie(client):
    signup(client)
    upload(client, photo_bytes())
    assert upload(client, b"not an image", url="/api/me/verify").status_code == 415
    assert client.get("/api/me").json()["user"]["verification"] == "none"


# ---------------------------------------------------------------- deletion

def test_deleting_the_account_removes_everything(client, tmp_path):
    signup(client)
    persona_id = complete_profile(client).json()["user"]["persona_id"]
    upload(client, photo_bytes())
    upload(client, photo_bytes(), url="/api/me/verify")
    assert call(client, "POST", "/api/dates", json={"persona_id": persona_id}).status_code == 200
    assert upload_files(tmp_path)

    gone = call(client, "DELETE", "/api/me")
    assert gone.status_code == 204
    assert "sm_session" in gone.headers["set-cookie"]               # cookie cleared

    db = app.state.db
    for table in ("users", "sessions", "photos", "verifications"):
        assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
    assert db.execute("SELECT COUNT(*) FROM personas WHERE id = ?", (persona_id,)).fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM date_sessions WHERE persona_a = ?",
                      (persona_id,)).fetchone()[0] == 0
    assert persona_id not in app.state.personas
    assert upload_files(tmp_path) == []
    assert client.get("/api/me").status_code == 401
    assert call(client, "POST", "/api/auth/login",
                json={"email": "ada@example.com", "password": PASSWORD}).status_code == 401
    assert client.get("/api/twin/maya").status_code == 200          # the seeded cast is untouched


def test_deleting_needs_a_session(client):
    assert call(client, "DELETE", "/api/me").status_code == 401


def test_accounts_survive_a_restart(tmp_path, monkeypatch):
    """The cast is reseeded on start, but signed-up users and their personas are kept."""
    from app.db import init_db, user_personas
    db_file = tmp_path / "keep.db"
    conn = init_db(db_file)
    conn.execute("INSERT INTO personas (id, role, data) VALUES (?, 'user', ?)",
                 ("u-abc", '{"id": "u-abc"}'))
    conn.commit()
    conn.close()
    again = init_db(db_file)
    assert [p["id"] for p in user_personas(again)] == ["u-abc"]
    assert again.execute("SELECT COUNT(*) FROM personas WHERE role = 'match'").fetchone()[0] > 0
    again.close()


def test_me_returns_the_saved_profile_for_editing(client):
    signup(client)
    client.put("/api/me/profile", json=PROFILE, headers=CSRF)
    profile = client.get("/api/me").json()["user"]["profile"]
    assert profile["city"] == PROFILE["city"] and profile["gender"] == PROFILE["gender"]
    assert profile["facts"] == PROFILE["facts"] and profile["dealbreakers"] == PROFILE["dealbreakers"]
