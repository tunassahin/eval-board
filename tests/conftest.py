import os
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.benchmarks import load  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

BENCH_DIR = ROOT / "benchmarks"
SLUG = "engineering-mech-v1"


@pytest.fixture
def bench():
    return load(BENCH_DIR / SLUG)


@pytest.fixture
def app(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL")   # set in CI to run against PostgreSQL
    if url:
        from sqlalchemy import create_engine

        from app.models import Base
        engine = create_engine(url)
        Base.metadata.drop_all(engine)
        engine.dispose()
    else:
        url = f"sqlite:///{tmp_path / 'test.db'}"
    settings = Settings(database_url=url,
                        secret_key="test-secret", benchmarks_dir=BENCH_DIR,
                        submissions_per_hour=5, secure_cookies=False)
    return create_app(settings)


@pytest.fixture
def client(app):
    return TestClient(app)


def csrf(client, path="/register"):
    return re.search(r'name="csrf" value="([^"]+)"', client.get(path).text).group(1)


def signup(client, username="alice", password="correct-horse-1"):
    r = client.post("/register", data={"username": username, "email": f"{username}@example.com",
                                       "password": password, "csrf": csrf(client)})
    assert r.status_code == 200 and "/account" in str(r.url), r.text
    return client


def make_key(client):
    # the redirect after creation is the only page that shows the key
    page = client.post("/account/keys", data={"name": "test",
                                               "csrf": csrf(client, "/account")}).text
    return re.search(r'<code class="key">(eb_[^<]+)</code>', page).group(1)


def other_client(app):
    return TestClient(app)
