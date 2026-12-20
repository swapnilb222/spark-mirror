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


def init_db(path: Path = DB_FILE) -> sqlite3.Connection:
    """Create a fresh database and seed the cast."""
    path.unlink(missing_ok=True)
    conn = connect(path)
    conn.executescript(SCHEMA)
    conn.executemany(
        "INSERT INTO personas (id, role, data) VALUES (?, ?, ?)",
        [(p["id"], p["role"], json.dumps(p)) for p in load_personas()],
    )
    conn.commit()
    return conn
