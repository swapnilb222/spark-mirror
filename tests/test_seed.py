"""The cast is designed so the demo works; these tests stop an edit from quietly breaking that."""

from app.db import init_db, load_personas


def by_id():
    return {p["id"]: p for p in load_personas()}


def mutually_interested(a, b):
    return b["gender"] in a["interested_in"] and a["gender"] in b["interested_in"]


def test_ids_are_unique():
    ids = [p["id"] for p in load_personas()]
    assert len(ids) == len(set(ids))


def test_each_demo_human_has_the_designed_eligible_pool():
    people = by_id()
    matches = [p for p in people.values() if p["role"] == "match"]
    expected = {"maya": {"leo", "sam", "pranav"}, "dev": {"zara", "noor", "tess", "clara"}}
    for human, pool in expected.items():
        eligible = {m["id"] for m in matches if mutually_interested(people[human], m)}
        assert eligible == pool


def test_dealbreakers_reference_known_facts():
    for p in load_personas():
        for d in p["dealbreakers"]:
            assert d["fact"] in p["facts"], f"{p['id']}: unknown fact {d['fact']}"


def test_db_seeds_every_persona(tmp_path):
    conn = init_db(tmp_path / "test.db")
    count = conn.execute("SELECT COUNT(*) FROM personas").fetchone()[0]
    assert count == len(load_personas())
