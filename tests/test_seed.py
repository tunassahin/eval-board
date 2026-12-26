import json

from sqlalchemy import func, select

from app import seed
from app.benchmarks import load_all
from app.config import ROOT
from app.db import Database
from app.models import Submission, User
from app.security import hash_password

HARD = ROOT / "benchmarks" / "sketchbench-hard"


def fill(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/seed.db")
    monkeypatch.setenv("SECRET_KEY", "x" * 32)
    seed.main()
    return Database(f"sqlite:///{tmp_path}/seed.db")


def test_recorded_runs_have_the_published_scores(tmp_path, monkeypatch):
    db = fill(tmp_path, monkeypatch)
    want = {r["model"]: r["right"] for r in (json.loads(f.read_text()) for f in (HARD / "runs").glob("*.json"))}
    assert want == {"google/gemma-4-31b": 160, "openai/gpt-6.2-sol": 159, "anthropic/claude-sonnet-5-5": 158, "anthropic/claude-haiku-5-5": 146,
                    "openai/gpt-6-luna": 144, "google/gemini-3.5-flash-lite": 125}
    with db.sessions() as s:
        got = {x.model_name: round(x.overall * 160) for x in s.scalars(select(Submission).where(Submission.benchmark_slug == "sketchbench-hard"))}
        assert got == want
        assert all(x.notes and x.user.username == "recorded-runs" for x in s.scalars(select(Submission).where(Submission.benchmark_slug == "sketchbench-hard")))


def test_seeding_twice_adds_nothing(tmp_path, monkeypatch):
    fill(tmp_path, monkeypatch)
    db = fill(tmp_path, monkeypatch)
    with db.sessions() as s:
        assert s.scalar(select(func.count()).select_from(Submission)) == 8 and s.scalar(select(func.count()).select_from(User)) == 2


def test_a_name_that_somebody_has_is_left_alone(tmp_path, monkeypatch):
    db = Database(f"sqlite:///{tmp_path}/seed.db")
    with db.sessions() as s:
        s.add(User(username="Recorded-Runs", email="a@example.com", password_hash=hash_password("y" * 12)))
        s.commit()
    fill(tmp_path, monkeypatch)
    with db.sessions() as s:
        assert s.scalar(select(func.count()).select_from(Submission).where(Submission.benchmark_slug == "sketchbench-hard")) == 0


def test_the_set_is_complete():
    b = load_all(ROOT / "benchmarks")["sketchbench-hard"]
    assert len(b.items) == 160 and b.public_answers and {len([i for i in b.items if i.group == g]) for g in b.groups} == {40}
    assert "answer" not in b.public_item(b.items[0])


def test_a_report_links_every_drawing(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import create_app
    fill(tmp_path, monkeypatch)
    with TestClient(create_app()) as c:
        page = c.get("/b/sketchbench-hard").text
        assert page.index("google/gemma-4-31b") < page.index("google/gemini-3.5-flash-lite")
        report = c.get("/s/3").text
        assert report.count('title="Open the drawing"') == 160 and "/b/sketchbench-hard/images/sh2028-missing-004.png" in report
        assert c.get("/b/sketchbench-hard/images/sh2028-missing-004.png").headers["content-type"] == "image/png"
