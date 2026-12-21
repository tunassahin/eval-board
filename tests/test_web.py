import json

from sqlalchemy import select

from app.models import ApiKey, User
from conftest import SLUG, csrf, make_key, other_client, signup
from scripts.baselines import image_blind


def test_public_pages(client):
    for path in ("/", f"/b/{SLUG}", "/api", "/login", "/register", "/healthz"):
        assert client.get(path).status_code == 200, path
    assert client.get("/no-such-page").status_code == 404


def test_error_page_keeps_the_user_logged_in(client):
    r = client.get("/no-such-page")
    assert r.status_code == 404 and "Log in" in r.text
    signup(client)
    r = client.get("/no-such-page")
    assert r.status_code == 404 and "alice" in r.text and "Log out" in r.text


def test_account_needs_login(client):
    r = client.get("/account", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_forms_need_csrf_token(client):
    r = client.post("/register", data={"username": "eve", "email": "e@x.io",
                                       "password": "long-enough-pw", "csrf": "forged"})
    assert r.status_code == 400


def test_login_and_logout(app, client):
    signup(client)
    c2 = other_client(app)
    bad = c2.post("/login", data={"login": "alice", "password": "wrong-password",
                                  "csrf": csrf(c2, "/login")})
    assert bad.status_code == 400
    ok = c2.post("/login", data={"login": "ALICE@example.com", "password": "correct-horse-1",
                                 "csrf": csrf(c2, "/login")})
    assert ok.status_code == 200 and "/account" in str(ok.url)
    c2.post("/logout", data={"csrf": csrf(c2, "/account")})
    assert c2.get("/account", follow_redirects=False).status_code == 303


def test_duplicate_and_weak_signups_rejected(client):
    signup(client)
    for data in ({"username": "Alice", "email": "new@example.com", "password": "long-enough-pw"},
                 {"username": "carol", "email": "carol@example.com", "password": "short"},
                 {"username": "a b", "email": "ab@example.com", "password": "long-enough-pw"}):
        r = client.post("/register", data=data | {"csrf": csrf(client)})
        assert r.status_code == 400, data


def test_secrets_are_hashed(app, client):
    key = make_key(signup(client))
    with app.state.db.sessions() as db:
        user = db.scalar(select(User))
        assert "correct-horse-1" not in user.password_hash
        assert db.scalar(select(ApiKey)).key_hash != key
    assert key not in client.get("/account").text   # shown only once


def test_upload_through_web(client, bench):
    signup(client)
    r = client.post("/account/upload",
                    data={"benchmark": SLUG, "model": "web-run", "public": "true",
                          "csrf": csrf(client, "/account")},
                    files={"file": ("a.json", json.dumps(image_blind(bench)), "application/json")})
    assert r.status_code == 200 and "/s/" in str(r.url)
    assert "web-run" in r.text and "+100.0 pp" in r.text
    assert "web-run" in client.get(f"/b/{SLUG}").text


def test_upload_rejects_bad_json(client):
    signup(client)
    r = client.post("/account/upload",
                    data={"benchmark": SLUG, "model": "x", "csrf": csrf(client, "/account")},
                    files={"file": ("a.json", "not json", "application/json")})
    assert "not valid JSON" in r.text


def test_image_route_blocks_path_traversal(client):
    assert client.get(f"/b/{SLUG}/images/beam-01.png").status_code == 200
    assert client.get(f"/b/{SLUG}/images/..%2Fbenchmark.json").status_code == 404


def test_docs_and_example_report(app, client):
    r = client.get("/docs")
    assert r.status_code == 200 and "perturbation gap" in r.text.lower()
    assert client.get("/example", follow_redirects=False).status_code == 404
    from app import services
    from app.models import User
    with app.state.db.sessions() as db:
        u = User(username="baselines", email="b@invalid", password_hash="x")
        db.add(u)
        db.commit()
        bench = app.state.benchmarks[SLUG]
        sub, _ = services.submit(db, u, bench, image_blind(bench), "baseline: image-blind",
                              is_public=True, notes="", via="seed", per_hour=100,
                                 max_answers=5000)
        sub_id = sub.id
    r = client.get("/example", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/s/{sub_id}"
    assert client.get(f"/s/{sub_id}").status_code == 200
