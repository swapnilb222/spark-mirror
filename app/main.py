"""FastAPI entry point. Run with:  uvicorn app.main:app --reload"""

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.db import init_db

load_dotenv()
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def current_mode() -> str:
    """Live mode needs a key; without one we always fall back to replay so a fresh clone works."""
    if os.getenv("MODE", "replay") == "live" and os.getenv("GROQ_API_KEY"):
        return "live"
    return "replay"


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.db = init_db()
    yield
    app.state.db.close()


app = FastAPI(title="Blind Mirror", lifespan=lifespan)


@app.get("/api/health")
def health():
    return {"ok": True, "mode": current_mode()}


@app.get("/api/demo-humans")
def demo_humans():
    """The people a judge can pick on the landing page. Only their paper profile is shown."""
    rows = app.state.db.execute("SELECT data FROM personas WHERE role = 'demo_human'").fetchall()
    people = [json.loads(r["data"]) for r in rows]
    return [
        {k: p[k] for k in ("id", "name", "age", "job", "city", "paper")}
        for p in people
    ]


# Mounted last so /api routes take precedence.
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
