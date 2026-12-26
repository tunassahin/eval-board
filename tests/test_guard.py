"""Misuse: large requests, guessed passwords, scripts in names, input that isn't what it says."""

import html
import re

import pytest

from app import calc, services
from app.guard import MAX_BODY, Throttle
from conftest import SLUG, csrf, make_key, other_client, signup


def wrong_login(client, login, token):
    return client.post("/login", data={"login": login, "password": "wrong-password", "csrf": token})


def test_every_page_has_the_headers(client):
    for path in ("/", "/login", "/no-such-page", "/api/v1/benchmarks", "/static/app.js"):
        h = client.get(path).headers
        assert "script-src 'self'" in h["content-security-policy"], path
        assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"
        assert h["referrer-policy"] == "same-origin"
        assert "strict-transport-security" not in h             # this app runs without https


def test_no_script_is_written_into_the_pages(client):
    """The policy above blocks inline scripts, so the pages must not need any."""
    signup(client)
    client.post("/orgs", data={"slug": "team", "name": "Team", "csrf": csrf(client, "/account")})
    for path in ("/", "/account", "/orgs", "/o/team", "/o/team/tasks/new", "/docs", "/api", f"/b/{SLUG}"):
        page = client.get(path).text
        assert not re.search(r"\son\w+=|<script(?! src=)|<style|\sstyle=|javascript:", page), path


def test_a_script_in_a_team_name_stays_text(client):
    """Until 26 December 2026 the name went into onsubmit="return confirm('Leave ...?')". The browser decodes
    the quotes in an attribute before it runs it, so a team name could run code for everybody in the team."""
    signup(client)
    name = "x');alert(1);('"
    page = client.post("/orgs", data={"slug": "evil", "name": name, "csrf": csrf(client, "/account")}).text
    assert html.unescape(re.search(r'data-confirm="([^"]*)"', page).group(1)) == f"Leave {name}?"
    assert "onsubmit" not in page and name not in page


def test_large_requests_are_refused(client):
    key = make_key(signup(client))
    url, head = f"/api/v1/benchmarks/{SLUG}/submissions", {"Authorization": f"Bearer {key}"}
    assert client.post(url, headers=head, json={"model": "m", "answers": {"a": "x" * MAX_BODY}}).status_code == 413
    chunks = (b"x" * 100_000 for _ in range(MAX_BODY // 100_000 + 2))        # sent without a length
    assert client.post(url, headers=head | {"content-type": "application/json"}, content=chunks).status_code in (400, 413)
    assert client.post(url, headers=head | {"content-length": "-1"}, content=b"{}").status_code in (400, 413)


def test_guessing_a_password_is_stopped(app, client):
    signup(client)
    c = other_client(app)
    token = csrf(c, "/login")
    assert [wrong_login(c, "alice", token).status_code for _ in range(10)] == [400] * 10
    assert wrong_login(c, " ALICE ", token).status_code == 429
    right = c.post("/login", data={"login": "alice", "password": "correct-horse-1", "csrf": token})
    assert right.status_code == 429                              # or the brake would tell which guess was right
    assert wrong_login(c, "bob", token).status_code == 400       # other accounts are not affected
    assert client.get("/account").status_code == 200             # nor is a session that is already open


def test_unknown_accounts_cost_the_same_work(app, monkeypatch):
    calls = []
    monkeypatch.setattr(services, "verify_password", lambda *a: calls.append(a) or False)
    with app.state.db.sessions() as db:
        assert services.authenticate(db, "nobody", "some-password") is None
    assert len(calls) == 1


def test_throttle_forgets():
    now = [0.0]
    t = Throttle(2, 60, max_keys=2, clock=lambda: now[0])
    t.add("a"), t.add("a")
    assert t.blocked("a") and not t.blocked("b")
    now[0] = 61
    assert not t.blocked("a")
    t.add("b"), t.add("c"), t.add("d")
    assert len(t.seen) == 2                                      # many names can't fill the memory


@pytest.mark.parametrize("source", ["answer=" + "(" * 400 + "1" + ")" * 400, "answer=" + "-" * 995 + "1",
                                    "answer=" + "abs(" * 450 + "1" + ")" * 450, "answer=" + "9" * 3900,
                                    "answer=" + "9**" * 900 + "9"])
def test_the_calculator_survives_deep_nesting(source):
    try:
        calc.run(source)
    except calc.CalcError:
        pass


def test_nan_in_a_benchmark_is_refused(client):
    key = make_key(signup(client))
    client.post("/orgs", data={"slug": "team", "name": "Team", "csrf": csrf(client, "/account")})
    spec = ('{"slug": "nn", "name": "n", "version": "1", "source": NaN, "groups": ["text"], '
            '"items": [{"id": "a", "group": "text", "prompt": "p", "answer": [1]}]}')
    r = client.put("/api/v1/orgs/team/benchmarks", content=spec,
                   headers={"Authorization": f"Bearer {key}", "content-type": "application/json"})
    assert r.status_code == 422 and "NaN" in r.text


def test_zero_bytes_are_refused(client):
    key = make_key(signup(client))
    r = client.post(f"/api/v1/benchmarks/{SLUG}/submissions", headers={"Authorization": f"Bearer {key}"},
                    json={"model": "a\0b", "answers": {}})
    assert r.status_code == 422
