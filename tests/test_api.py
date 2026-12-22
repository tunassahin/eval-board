from conftest import SLUG, csrf, make_key, other_client, signup
from scripts.baselines import image_blind, reference

URL = f"/api/v1/benchmarks/{SLUG}/submissions"


def auth(key):
    return {"Authorization": f"Bearer {key}"}


def test_benchmark_endpoint_hides_answers(client, bench):
    body = client.get(f"/api/v1/benchmarks/{SLUG}").json()
    assert len(body["tasks"]) == len(bench.items)
    assert all("answer" not in t for t in body["tasks"])


def test_submission_requires_valid_key(client):
    r = client.post(URL, json={"model": "m", "answers": {}})
    assert r.status_code == 401
    r = client.post(URL, json={"model": "m", "answers": {}}, headers=auth("eb_wrong"))
    assert r.status_code == 401


def test_submit_and_read_back(client, bench):
    key = make_key(signup(client))
    r = client.post(URL, json={"model": "blind", "answers": image_blind(bench)},
                    headers=auth(key))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["scores"]["perturbation_gap"] == 1.0
    assert body["answered"] == len(bench.items)
    # the report says pass/fail but never what the right answer was
    assert all(set(x) == {"id", "group", "correct", "answered"} for x in body["results"])
    again = client.get(f"/api/v1/submissions/{body['id']}", headers=auth(key))
    assert again.status_code == 200 and again.json()["overall"] == body["overall"]


def test_private_runs_are_private(app, client, bench):
    key = make_key(signup(client))
    sid = client.post(URL, json={"model": "secret", "answers": {}},
                      headers=auth(key)).json()["id"]
    stranger = other_client(app)
    assert stranger.get(f"/api/v1/submissions/{sid}").status_code == 404
    assert stranger.get(f"/s/{sid}").status_code == 404
    bob_key = make_key(signup(stranger, "bob"))
    assert stranger.get(f"/api/v1/submissions/{sid}", headers=auth(bob_key)).status_code == 404
    assert client.get(f"/api/v1/benchmarks/{SLUG}/leaderboard").json() == []


def test_leaderboard_keeps_best_run_per_model(client, bench):
    key = make_key(signup(client))
    for answers in ({}, reference(bench), image_blind(bench)):
        client.post(URL, json={"model": "m1", "answers": answers, "public": True},
                    headers=auth(key))
    client.post(URL, json={"model": "m2", "answers": image_blind(bench), "public": True},
                headers=auth(key))
    board = client.get(f"/api/v1/benchmarks/{SLUG}/leaderboard").json()
    assert [(b["model"], b["overall"]) for b in board][0] == ("m1", 1.0)
    assert [b["model"] for b in board] == ["m1", "m2"]


def test_rate_limit(client):
    key = make_key(signup(client))
    codes = [client.post(URL, json={"model": "m", "answers": {}}, headers=auth(key)).status_code
             for _ in range(6)]
    assert codes == [201] * 5 + [429]


def test_validation(client):
    key = make_key(signup(client))
    assert client.post(URL, json={"model": "m", "answers": [1, 2]},
                       headers=auth(key)).status_code == 422
    assert client.post(URL, json={"model": "", "answers": {}},
                       headers=auth(key)).status_code == 422
    assert client.post("/api/v1/benchmarks/nope/submissions", json={"model": "m", "answers": {}},
                       headers=auth(key)).status_code == 404


def test_revoked_key_stops_working(client):
    key = make_key(signup(client))
    page = client.get("/account").text
    import re
    kid = re.search(r'/account/keys/(\d+)/revoke', page).group(1)
    tok = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    client.post(f"/account/keys/{kid}/revoke", data={"csrf": tok})
    assert client.post(URL, json={"model": "m", "answers": {}},
                       headers=auth(key)).status_code == 401


def test_absurd_numbers_are_wrong_not_a_crash(client):
    key = make_key(signup(client))
    r = client.post(f"/api/v1/benchmarks/{SLUG}/submissions",
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    content='{"model": "m", "answers": {"bolt-torque-m12": 1' + "0" * 400 + "}}")
    assert r.status_code == 201 and r.json()["overall"] == 0


def test_deeply_nested_upload_is_rejected(client):
    signup(client)
    r = client.post("/account/upload", data={"benchmark": SLUG, "model": "m", "csrf": csrf(client, "/account")},
                    files={"file": ("a.json", b"[" * 200_000)})
    assert r.status_code == 200 and "not valid JSON" in r.text
