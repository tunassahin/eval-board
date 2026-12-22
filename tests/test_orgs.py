"""Teams: private benchmarks, invites, roles, and who can see what."""

import json
import re
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models import Invite, Submission
from conftest import SLUG, csrf, make_key, other_client, signup

TEAM = "lab"
KEY = f"o.{TEAM}.bolts"

SPEC = {
    "slug": "bolts", "name": "Bolted joints (held-out)", "version": "1",
    "description": "Two text tasks kept off GitHub.", "groups": ["text"],
    "items": [
        {"id": "m12", "group": "text", "prompt": "M12 torque?", "answer": [91.0],
         "units": ["N·m"], "rel_tol": 0.02},
        {"id": "m16", "group": "text", "prompt": "M16 torque?", "answer": [220.0],
         "units": ["N·m"]},
    ],
}


def auth(key):
    return {"Authorization": f"Bearer {key}"}


def make_team(client, slug=TEAM, name="Structures Lab"):
    r = client.post("/orgs", data={"slug": slug, "name": name, "csrf": csrf(client, "/orgs")})
    assert r.status_code == 200 and f"/o/{slug}" in str(r.url), r.text
    return r


def upload(client, spec=SPEC, team=TEAM):
    return client.post(f"/o/{team}/benchmarks", data={"csrf": csrf(client, f"/o/{team}")},
                       files={"file": ("b.json", json.dumps(spec), "application/json")})


def invite_link(client, team=TEAM, role="member"):
    page = client.post(f"/o/{team}/invites",
                       data={"role": role, "csrf": csrf(client, f"/o/{team}")}).text
    return re.search(r'<code class="key">https?://[^/]+(/join/ebi_[^<]+)</code>', page).group(1)


def join(app, link, username):
    c = signup(other_client(app), username)
    r = c.post(link, data={"csrf": csrf(c, link)})
    assert r.status_code == 200 and f"/o/{TEAM}" in str(r.url), r.text
    return c


def owner_with_benchmark(client):
    signup(client)
    make_team(client)
    r = upload(client)
    assert "Added bolts v1" in r.text, r.text
    return client


def test_create_team_and_validation(client):
    signup(client)
    page = make_team(client).text
    assert "Structures Lab" in page and "owner" in page
    for slug in ("Lab!", "x", "lab"):          # bad, too short, taken
        r = client.post("/orgs", data={"slug": slug, "name": "n", "csrf": csrf(client, "/orgs")})
        assert r.status_code == 400, slug
    make_team(client, "two")
    make_team(client, "three")
    r = client.post("/orgs", data={"slug": "four", "name": "n", "csrf": csrf(client, "/orgs")})
    assert r.status_code == 400 and "at most 3" in r.text


def test_team_benchmark_is_invisible_outside_the_team(app, client):
    owner_with_benchmark(client)
    assert client.get(f"/b/{KEY}").status_code == 200
    assert "M12 torque?" in client.get(f"/b/{KEY}/prompts.jsonl").text

    anon = other_client(app)
    outsider = signup(other_client(app), "mallory")
    for c in (anon, outsider):
        for path in (f"/b/{KEY}", f"/b/{KEY}/prompts.jsonl", f"/api/v1/benchmarks/{KEY}"):
            assert c.get(path).status_code in (303, 404), path
        assert c.get(f"/o/{TEAM}", follow_redirects=False).status_code in (303, 404)
    # the API lists team benchmarks only for members' keys
    assert KEY not in json.dumps(anon.get("/api/v1/benchmarks").json())
    assert KEY not in json.dumps(outsider.get("/api/v1/benchmarks",
                                              headers=auth(make_key(outsider))).json())
    assert KEY in json.dumps(client.get("/api/v1/benchmarks",
                                        headers=auth(make_key(client))).json())


def test_reference_answers_never_reach_members(client):
    owner_with_benchmark(client)
    body = client.get(f"/api/v1/benchmarks/{KEY}", headers=auth(make_key(client))).json()
    assert body["team"] == TEAM and len(body["tasks"]) == 2
    assert "91" not in json.dumps(body["tasks"]) and "220" not in json.dumps(body["tasks"])
    assert "220" not in client.get(f"/b/{KEY}/prompts.jsonl").text


def test_invite_flow_and_single_use(app, client):
    owner_with_benchmark(client)
    link = invite_link(client)
    with app.state.db.sessions() as db:      # only a hash is stored
        assert link.split("/")[-1] not in db.scalar(select(Invite)).token_hash

    # a visitor who is logged out signs up and lands back on the invite
    bob = other_client(app)
    assert "Sign up" in bob.get(link).text
    r = bob.post("/register", data={"username": "bob", "email": "bob@example.com",
                                    "password": "correct-horse-1", "csrf": csrf(bob)})
    assert link in str(r.url) and "Join as bob" in r.text
    r = bob.post(link, data={"csrf": csrf(bob, link)})
    assert f"/o/{TEAM}" in str(r.url) and "bob" in r.text
    assert bob.get(f"/b/{KEY}").status_code == 200

    carol = signup(other_client(app), "carol")
    assert carol.get(link).status_code == 404              # used up
    assert carol.post(link, data={"csrf": csrf(carol, "/account")}).status_code == 404


def test_revoked_and_expired_invites_do_not_work(app, client):
    owner_with_benchmark(client)
    revoked, expired = invite_link(client), invite_link(client)
    with app.state.db.sessions() as db:
        invites = db.scalars(select(Invite).order_by(Invite.id)).all()
        invites[1].expires_at -= timedelta(days=30)
        db.commit()
        rid = invites[0].id
    client.post(f"/o/{TEAM}/invites/{rid}/revoke", data={"csrf": csrf(client, f"/o/{TEAM}")})
    dave = signup(other_client(app), "dave")
    for link in (revoked, expired):
        assert dave.get(link).status_code == 404


def test_members_cannot_manage(app, client):
    owner_with_benchmark(client)
    bob = join(app, invite_link(client), "bob")
    page = bob.get(f"/o/{TEAM}").text
    assert "Create invite link" not in page and "Upload" not in page
    assert "Only team owners" in upload(bob).text
    r = bob.post(f"/o/{TEAM}/invites", data={"csrf": csrf(bob, f"/o/{TEAM}")})
    assert "Only team owners" in r.text
    r = bob.post(f"/o/{TEAM}/benchmarks/bolts/delete", data={"csrf": csrf(bob, f"/o/{TEAM}")})
    assert "Only team owners" in r.text and bob.get(f"/b/{KEY}").status_code == 200
    api = bob.put(f"/api/v1/orgs/{TEAM}/benchmarks", json=SPEC, headers=auth(make_key(bob)))
    assert api.status_code == 403


def test_team_runs_are_shared_with_the_team_only(app, client):
    owner_with_benchmark(client)
    bob = join(app, invite_link(client), "bob")
    r = bob.post(f"/api/v1/benchmarks/{KEY}/submissions", headers=auth(make_key(bob)),
                 json={"model": "bob-model", "public": True,
                       "answers": {"m12": 91.5, "m16": 100}})
    assert r.status_code == 201, r.text
    run = r.json()
    assert run["public"] is False and run["overall"] == 0.5   # never published

    # the owner sees bob's run on the team board; outsiders see nothing
    assert "bob-model" in client.get(f"/b/{KEY}").text
    assert client.get(f"/s/{run['id']}").status_code == 200
    mallory = signup(other_client(app), "mallory")
    assert mallory.get(f"/s/{run['id']}").status_code == 404
    assert mallory.get(f"/api/v1/submissions/{run['id']}",
                       headers=auth(make_key(mallory))).status_code == 404
    assert "bob-model" not in client.get(f"/b/{SLUG}").text
    assert "bob-model" not in client.get(f"/api/v1/benchmarks/{SLUG}/leaderboard").text


def test_web_upload_to_team_benchmark(client):
    owner_with_benchmark(client)
    assert "(team)" in client.get("/account").text
    r = client.post("/account/upload",
                    data={"benchmark": KEY, "model": "web-team", "public": "true",
                          "csrf": csrf(client, "/account")},
                    files={"file": ("a.json", json.dumps({"m12": 91, "m16": 220}),
                                    "application/json")})
    assert "/s/" in str(r.url) and "team only" in r.text and "100.0 %" in r.text


def test_leaving_and_removal_end_access(app, client):
    owner_with_benchmark(client)
    bob = join(app, invite_link(client), "bob")
    carol = join(app, invite_link(client), "carol")
    with app.state.db.sessions() as db:
        from app.models import User
        bob_id = db.scalar(select(User.id).where(User.username == "bob"))
        carol_id = db.scalar(select(User.id).where(User.username == "carol"))
    # a member cannot remove someone else
    r = bob.post(f"/o/{TEAM}/members/{carol_id}/remove", data={"csrf": csrf(bob, f"/o/{TEAM}")})
    assert "Only team owners" in r.text
    client.post(f"/o/{TEAM}/members/{carol_id}/remove", data={"csrf": csrf(client, f"/o/{TEAM}")})
    assert carol.get(f"/b/{KEY}").status_code == 404
    r = bob.post(f"/o/{TEAM}/members/{bob_id}/remove", data={"csrf": csrf(bob, f"/o/{TEAM}")})
    assert "You left" in r.text and bob.get(f"/b/{KEY}").status_code == 404


def test_team_always_keeps_an_owner(app, client):
    owner_with_benchmark(client)
    with app.state.db.sessions() as db:
        from app.models import User
        alice_id = db.scalar(select(User.id).where(User.username == "alice"))
    r = client.post(f"/o/{TEAM}/members/{alice_id}/remove",
                    data={"csrf": csrf(client, f"/o/{TEAM}")})
    assert "at least one owner" in r.text
    bob = join(app, invite_link(client), "bob")
    with app.state.db.sessions() as db:
        from app.models import User
        bob_id = db.scalar(select(User.id).where(User.username == "bob"))
    client.post(f"/o/{TEAM}/members/{bob_id}/role",
                data={"role": "owner", "csrf": csrf(client, f"/o/{TEAM}")})
    assert "Create invite link" in bob.get(f"/o/{TEAM}").text
    r = client.post(f"/o/{TEAM}/members/{alice_id}/remove",
                    data={"csrf": csrf(client, f"/o/{TEAM}")})
    assert "You left" in r.text


def test_bad_benchmark_files_are_rejected(client):
    signup(client)
    make_team(client)
    image = json.loads(json.dumps(SPEC))
    image["items"][0]["image"] = "images/x.png"
    many = SPEC | {"items": [SPEC["items"][1] | {"id": f"t{i}"} for i in range(501)]}
    cases = [
        (SPEC | {"slug": "Bad Slug"}, "slug"),
        (SPEC | {"items": []}, "non-empty"),
        (image, "text-only"),
        (many, "At most 500"),
        (SPEC | {"groups": ["other"]}, "unknown group"),
        ({k: v for k, v in SPEC.items() if k != "name"}, "malformed"),
    ]
    for spec, message in cases:
        assert message in upload(client, spec).text, message
    r = client.post(f"/o/{TEAM}/benchmarks", data={"csrf": csrf(client, f"/o/{TEAM}")},
                    files={"file": ("b.json", "{not json", "application/json")})
    assert "not valid JSON" in r.text
    assert "No team benchmarks yet" in client.get(f"/o/{TEAM}").text


def test_api_upload_replaces_and_keeps_old_runs(client):
    owner_with_benchmark(client)
    key = make_key(client)
    old = client.post(f"/api/v1/benchmarks/{KEY}/submissions", headers=auth(key),
                      json={"model": "m", "answers": {"m12": 91, "m16": 220}}).json()
    v2 = SPEC | {"version": "2", "items": SPEC["items"][:1]}
    r = client.put(f"/api/v1/orgs/{TEAM}/benchmarks", json=v2, headers=auth(key))
    assert r.status_code == 200 and r.json()["created"] is False
    assert r.json()["version"] == "2" and r.json()["items"] == 1
    assert client.get(f"/s/{old['id']}").status_code == 200
    teams = client.get("/api/v1/orgs", headers=auth(key)).json()
    assert teams == [{"slug": TEAM, "name": "Structures Lab", "role": "owner",
                      "benchmarks": [KEY]}]
    # deleting the benchmark keeps the run visible to the team
    client.post(f"/o/{TEAM}/benchmarks/bolts/delete", data={"csrf": csrf(client, f"/o/{TEAM}")})
    assert client.get(f"/b/{KEY}").status_code == 404
    assert client.get(f"/s/{old['id']}").status_code == 200


def test_rate_limit_counts_team_runs(client):
    owner_with_benchmark(client)
    key = make_key(client)
    codes = [client.post(f"/api/v1/benchmarks/{KEY}/submissions", headers=auth(key),
                         json={"model": "m", "answers": {}}).status_code for _ in range(6)]
    assert codes == [201] * 5 + [429]          # conftest sets 5 per hour


def test_new_tables_do_not_touch_existing_ones(app):
    # The live database was created before teams existed. create_all can add
    # tables but not columns, so the old tables must keep their exact shape.
    cols = {c.name for c in Submission.__table__.columns}
    assert cols == {"id", "user_id", "benchmark_slug", "benchmark_version", "model_name",
                    "notes", "is_public", "via", "overall", "scores", "results",
                    "created_at"}


@pytest.mark.parametrize("change", [
    {"rel_tol": -0.01}, {"rel_tol": float("nan")}, {"rel_tol": 5}, {"answer": [float("nan")]},
    {"answer": [10 ** 400]}, {"answer": [True]}, {"prompt": 5}])
def test_items_that_could_not_be_graded_are_rejected(client, change):
    signup(client)
    make_team(client)
    spec = json.loads(json.dumps(SPEC))
    spec["items"][0] |= change
    r = client.put(f"/api/v1/orgs/{TEAM}/benchmarks", headers=auth(make_key(client)) | {
        "Content-Type": "application/json"}, content=json.dumps(spec))
    assert r.status_code == 422, r.text


def test_derived_metric_needs_two_groups(client):
    signup(client)
    make_team(client)
    r = client.put(f"/api/v1/orgs/{TEAM}/benchmarks", headers=auth(make_key(client)),
                   json=SPEC | {"derived": [{"name": "gap", "minus": [SPEC["groups"][0]]}]})
    assert r.status_code == 422


def test_leaderboard_compares_runs_of_the_current_version_only(client):
    """After a new version is published the tasks differ, so old scores are not
    comparable. They stay visible as runs but leave the board."""
    owner_with_benchmark(client)
    key, h = f"o.{TEAM}.bolts", auth(make_key(client))
    old = client.post(f"/api/v1/benchmarks/{key}/submissions", headers=h,
                      json={"model": "m", "answers": {"m12": 91}}).json()
    assert [r["submission"] for r in client.get(f"/api/v1/benchmarks/{key}/leaderboard", headers=h).json()] == [old["id"]]
    client.put(f"/api/v1/orgs/{TEAM}/benchmarks", headers=h, json=SPEC | {"version": "2"})
    assert client.get(f"/api/v1/benchmarks/{key}/leaderboard", headers=h).json() == []
    page = client.get(f"/b/{key}").text
    assert "1 run on an earlier version" in page
    assert client.get(f"/s/{old['id']}").status_code == 200
