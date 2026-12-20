"""SQLite storage.

The database is rebuilt from data/personas.json on every start, so a fresh clone needs no setup
and a judge can never end up with stale state from an earlier run.
"""

import json
import os
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PERSONAS_FILE = ROOT / "data" / "personas.json"
DB_FILE = ROOT / "spark_mirror.db"

SCHEMA = """
CREATE TABLE personas (
    id   TEXT PRIMARY KEY,
    role TEXT NOT NULL,            -- demo_human | match | user
    data TEXT NOT NULL             -- full persona JSON
);

CREATE TABLE date_sessions (
    id              TEXT PRIMARY KEY,
    persona_a       TEXT NOT NULL REFERENCES personas(id),
    persona_b       TEXT NOT NULL REFERENCES personas(id),
    status          TEXT NOT NULL, -- running | awaiting_human | done
    mode            TEXT NOT NULL, -- replay | live
    paper_score     REAL,
    chemistry_score REAL,
    verdict         TEXT,          -- JSON, set when the date ends
    created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE date_turns (
    session_id TEXT NOT NULL REFERENCES date_sessions(id),
    turn       INTEGER NOT NULL,
    speaker    TEXT NOT NULL,      -- persona id, or 'director'
    speech     TEXT NOT NULL,      -- what the partner saw
    private    TEXT,               -- JSON inner state: only orchestrator + curtain view
    PRIMARY KEY (session_id, turn, speaker)
);

-- A paused date waiting on its human (the relay). Survives a server restart.
CREATE TABLE checkpoints (
    session_id TEXT PRIMARY KEY REFERENCES date_sessions(id),
    turn       INTEGER NOT NULL,
    question   TEXT NOT NULL,
    chips      TEXT NOT NULL,      -- JSON list of quick replies
    deadline   TEXT NOT NULL,      -- after this the twin falls back to its stored persona
    answer     TEXT
);

-- Accounts (app/accounts.py). Times are Unix seconds. Like everything else, rebuilt on start.
CREATE TABLE users (
    id            TEXT PRIMARY KEY,
    email         TEXT NOT NULL UNIQUE,   -- lower-cased
    name          TEXT NOT NULL,
    password_hash TEXT NOT NULL,          -- scrypt$n$r$p$salt$hash, never the password
    birthdate     TEXT NOT NULL,          -- YYYY-MM-DD; 18+ checked at sign-up
    consented_at  INTEGER NOT NULL,       -- terms + photo-check consent
    profile       TEXT,                   -- profile JSON once completed
    persona_id    TEXT REFERENCES personas(id),
    created_at    INTEGER NOT NULL
);

CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY,          -- sha256 of the cookie token; the token is never stored
    user_id    TEXT NOT NULL REFERENCES users(id),
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
);

CREATE TABLE photos (
    id         TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL REFERENCES users(id),
    filename   TEXT NOT NULL UNIQUE,      -- random name inside data/uploads/
    created_at INTEGER NOT NULL
);

-- Outcome only. The selfie itself is never stored.
CREATE TABLE verifications (
    user_id    TEXT PRIMARY KEY REFERENCES users(id),
    status     TEXT NOT NULL,
    provider   TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
"""


def db_path() -> Path:
    """SPARK_MIRROR_DB overrides the location; tests point it at a temp file so they never
    touch (or fight over) the database of a running server."""
    return Path(os.getenv("SPARK_MIRROR_DB") or DB_FILE)


def connect(path: Path = DB_FILE) -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def load_personas(path: Path = PERSONAS_FILE) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)["personas"]


SCHEMA_VERSION = 2          # bump when a table changes shape: the file is then rebuilt


def init_db(path: Path = DB_FILE) -> sqlite3.Connection:
    """Open the database, keeping accounts across restarts, and (re)seed the cast.

    User accounts, sessions, photos and their personas survive a restart. The seeded cast is
    reloaded from data/personas.json every time, and finished dates are cleared (the live dates
    they belonged to lived in memory). A database from an older schema is rebuilt.
    """
    if path.exists():
        old = connect(path)
        version = old.execute("PRAGMA user_version").fetchone()[0]
        old.close()
        if version != SCHEMA_VERSION:
            path.unlink()
    conn = connect(path)
    conn.executescript(SCHEMA.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS "))
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    for table in ("checkpoints", "date_turns", "date_sessions"):
        conn.execute(f"DELETE FROM {table}")
    conn.execute("DELETE FROM personas WHERE role != 'user'")
    conn.executemany(
        "INSERT INTO personas (id, role, data) VALUES (?, ?, ?)",
        [(p["id"], p["role"], json.dumps(p)) for p in load_personas()],
    )
    conn.commit()
    return conn


def user_personas(conn: sqlite3.Connection) -> list[dict]:
    """Personas that belong to signed-up users (kept across restarts)."""
    return [json.loads(row[0]) for row in
            conn.execute("SELECT data FROM personas WHERE role = 'user'")]
