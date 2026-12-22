"""Task authoring and review: write, check, review, publish, and who sees what."""

import re

from sqlalchemy import select

from app.models import Membership
from app.tasks import next_version
from conftest import csrf, make_key, other_client, signup
from test_orgs import TEAM, auth, invite_link, join, make_team, owner_with_benchmark, upload

CALC = "d = 12e-3\nF = 0.75 * 600e6 * 84.3e-6\nanswer = 0.2 * F * d"
TASK = {"bench_slug": "bolts-v2", "item_id": "m12-torque", "group": "text",
        "topic": "bolts", "prompt": "An M12 8.8 bolt is preloaded to 75 % of proof load. "
        "K = 0.2. Give the torque in N·m.", "answer": "91.0", "units": "N·m",
        "tol_pct": "2", "calculation": CALC, "notes": "Shigley table 8-9."}


def team_of_three(app, client):
    """alice owns the team, bob reviews, carol is a member."""
    signup(client)
    make_team(client)
    bob = join(app, invite_link(client, role="reviewer"), "bob")
    carol = join(app, invite_link(client), "carol")
    return client, bob, carol


def write(c, **over):
    f = TASK | over
    r = c.post(f"/o/{TEAM}/tasks/new", data=f | {"csrf": csrf(c, f"/o/{TEAM}/tasks/new")})
    m = re.search(rf"/o/{TEAM}/tasks/(\d+)$", str(r.url))
    assert m, r.text
    return int(m.group(1)), r


def step(c, tid, what, **data):
    return c.post(f"/o/{TEAM}/tasks/{tid}/{what}",
                  data=data | {"csrf": csrf(c, f"/o/{TEAM}/tasks/{tid}")})


def publish(c, bench="bolts-v2"):
    return c.post(f"/o/{TEAM}/tasks/publish",
                  data={"bench": bench, "csrf": csrf(c, f"/o/{TEAM}/tasks")})


def test_full_flow_from_draft_to_graded_benchmark(app, client):
    alice, bob, carol = team_of_three(app, client)

    tid, r = write(carol, calculation="")
    assert "No calculation yet" in r.text
    assert "Not sent" in step(carol, tid, "submit").text          # check must pass first

    step(carol, tid, "edit", **TASK)
    page = step(carol, tid, "submit").text
    assert "Sent to review" in page and "in review" in page

    r = step(carol, tid, "review", decision="approve")
    assert "Only reviewers" in r.text                              # carol is a member

    assert "Review queue (1)" in bob.get(f"/o/{TEAM}/tasks").text
    assert "Say what should change" in step(bob, tid, "review", decision="changes").text
    page = step(bob, tid, "review", decision="changes", comment="Name the thread pitch.").text
    assert "changes requested" in page and "Name the thread pitch." in page

    step(carol, tid, "edit", **TASK | {"prompt": TASK["prompt"] + " Coarse thread, 1.75 mm."})
    step(carol, tid, "submit")
    page = step(bob, tid, "review", decision="approve", comment="Good.").text
    assert "Approved." in page and "rev. 2" in page

    assert "Only team owners" in publish(bob).text
    page = publish(alice).text
    assert "Published 1 task to bolts-v2 v1." in page

    key = f"o.{TEAM}.bolts-v2"
    prompts = carol.get(f"/b/{key}/prompts.jsonl").text
    assert "Coarse thread" in prompts and "91" not in prompts and "0.75 * 600e6" not in prompts
    sub = carol.post(f"/api/v1/benchmarks/{key}/submissions", headers=auth(make_key(carol)),
                     json={"model": "m", "answers": {"m12-torque": 90.5}}).json()
    assert sub["overall"] == 1.0 and sub["benchmark_version"] == "1"


def test_who_sees_which_tasks(app, client):
    alice, bob, carol = team_of_three(app, client)
    dave = join(app, invite_link(alice), "dave")
    tid, _ = write(carol)
    assert carol.get(f"/o/{TEAM}/tasks/{tid}").status_code == 200
    assert "m12-torque" in bob.get(f"/o/{TEAM}/tasks").text       # reviewer sees all
    assert "m12-torque" in alice.get(f"/o/{TEAM}/tasks").text     # owner too
    assert "m12-torque" not in dave.get(f"/o/{TEAM}/tasks").text  # other member: no
    assert dave.get(f"/o/{TEAM}/tasks/{tid}").status_code == 404
    outsider = signup(other_client(app), "eve")
    assert outsider.get(f"/o/{TEAM}/tasks").status_code == 404
    assert outsider.get(f"/o/{TEAM}/tasks/{tid}").status_code == 404
    assert "Only the author can edit" in step(bob, tid, "edit", **TASK).text


def test_nobody_reviews_their_own_task(app, client):
    alice, bob, carol = team_of_three(app, client)
    tid, _ = write(alice)
    step(alice, tid, "submit")
    assert "cannot review your own" in step(alice, tid, "review", decision="approve").text
    assert "Approved." in step(bob, tid, "review", decision="approve").text


def test_publishing_into_an_uploaded_benchmark_bumps_its_version(app, client):
    owner_with_benchmark(client)                       # bolts v1 with m12, m16
    bob = join(app, invite_link(client, role="reviewer"), "bob")
    key = f"o.{TEAM}.bolts"
    old = client.post(f"/api/v1/benchmarks/{key}/submissions", headers=auth(make_key(client)),
                      json={"model": "m", "answers": {"m12": 91}}).json()

    r = client.post(f"/o/{TEAM}/tasks/new", data=TASK | {"bench_slug": "bolts", "item_id": "m12",
                                                        "csrf": csrf(client, f"/o/{TEAM}/tasks/new")})
    assert r.status_code == 400 and "already has an item m12" in r.text

    tid, _ = write(client, bench_slug="bolts", item_id="m20")
    step(client, tid, "submit")
    step(bob, tid, "review", decision="approve")
    assert "bolts v2" in publish(client, "bolts").text
    prompts = client.get(f"/b/{key}/prompts.jsonl").text
    assert prompts.count('"id"') == 3 and "M12 torque?" in prompts
    assert client.get(f"/api/v1/submissions/{old['id']}", headers=auth(make_key(client))
                      ).json()["benchmark_version"] == "1"


def test_editing_a_published_task_reopens_it(app, client):
    alice, bob, carol = team_of_three(app, client)
    tid, _ = write(carol)
    step(carol, tid, "submit")
    step(bob, tid, "review", decision="approve")
    publish(alice)
    key = f"o.{TEAM}.bolts-v2"

    assert "cannot be deleted" in step(carol, tid, "delete").text
    r = step(carol, tid, "edit", **TASK | {"item_id": "renamed"})
    assert r.status_code == 400 and "keeps its benchmark and id" in r.text
    page = step(carol, tid, "edit", **TASK | {"prompt": TASK["prompt"] + " Revised."}).text
    assert "reopened" in page and ">draft<" in page
    assert "Revised" not in carol.get(f"/b/{key}/prompts.jsonl").text   # reviewed version stays

    step(carol, tid, "submit")
    step(bob, tid, "review", decision="approve")
    assert "bolts-v2 v2" in publish(alice).text
    prompts = carol.get(f"/b/{key}/prompts.jsonl").text
    assert "Revised" in prompts and prompts.count('"id"') == 1


def test_wrong_answer_is_caught_before_review(app, client):
    alice, bob, carol = team_of_three(app, client)
    tid, r = write(carol, answer="9.1")                 # off by ×10
    assert "the calculation gives 91" in r.text
    assert "Not sent" in step(carol, tid, "submit").text
    tid2, r = write(carol, item_id="two", answer="91, 1", units="N·m, N")
    assert "gives 1 number(s), the answer has 2" in r.text


def test_withdraw_and_delete(app, client):
    alice, bob, carol = team_of_three(app, client)
    tid, _ = write(carol)
    step(carol, tid, "submit")
    assert "Withdraw the task" in step(carol, tid, "edit", **TASK).text
    assert "draft again" in step(carol, tid, "withdraw").text
    assert "Only the author or an owner" in step(bob, tid, "delete").text
    r = step(carol, tid, "delete")
    assert "Task deleted." in r.text and carol.get(f"/o/{TEAM}/tasks/{tid}").status_code == 404


def test_form_validation(app, client):
    signup(client)
    make_team(client)
    for over, msg in [({"bench_slug": "Bad Slug"}, "Benchmark:"), ({"item_id": ""}, "Task id"),
                      ({"answer": "abc"}, "Answer:"), ({"units": "N, m"}, "Units:"),
                      ({"tol_pct": "50"}, "Tolerance:"), ({"prompt": "short"}, "Prompt:")]:
        r = client.post(f"/o/{TEAM}/tasks/new",
                        data=TASK | over | {"csrf": csrf(client, f"/o/{TEAM}/tasks/new")})
        assert r.status_code == 400 and msg in r.text, over
    write(client)
    r = client.post(f"/o/{TEAM}/tasks/new", data=TASK | {"csrf": csrf(client, f"/o/{TEAM}/tasks/new")})
    assert r.status_code == 400 and "already a task m12-torque" in r.text


def test_reviewer_role_and_its_limits(app, client):
    alice, bob, carol = team_of_three(app, client)
    with app.state.db.sessions() as db:
        roles = {m.user.username: m.role for m in db.scalars(select(Membership))}
    assert roles == {"alice": "owner", "bob": "reviewer", "carol": "member"}
    assert "Only team owners" in upload(bob).text           # reviewers do not manage the team
    team = alice.get(f"/o/{TEAM}").text
    assert team.index("alice") < team.index("bob") < team.index("carol")


def test_next_version():
    assert [next_version(v) for v in ("1", "9", "2026.1", "v3", "beta")] == \
        ["2", "10", "2026.2", "v4", "beta.1"]


def published_task(app, client):
    alice, bob, carol = team_of_three(app, client)
    tid, _ = write(carol)
    step(carol, tid, "submit")
    step(bob, tid, "review", decision="approve")
    assert "Published 1 task" in publish(alice).text
    return alice, bob, carol, tid


def test_reopened_task_still_belongs_to_its_benchmark(app, client):
    """Editing a published task makes it a draft again, but the benchmark still holds
    its item: it must not be possible to delete the draft or move it elsewhere."""
    alice, bob, carol, tid = published_task(app, client)
    step(carol, tid, "edit", **TASK | {"prompt": TASK["prompt"] + " Dry thread."})
    assert "cannot be deleted" in step(carol, tid, "delete").text
    assert carol.get(f"/o/{TEAM}/tasks/{tid}").status_code == 200
    assert "keeps its benchmark and id" in step(carol, tid, "edit", **TASK | {"item_id": "other"}).text
    assert "keeps its benchmark and id" in step(carol, tid, "edit", **TASK | {"bench_slug": "other-b"}).text
    # once the benchmark is gone, the task is free again
    alice.post(f"/o/{TEAM}/benchmarks/bolts-v2/delete", data={"csrf": csrf(alice, f"/o/{TEAM}")})
    assert "Task deleted" in step(carol, tid, "delete").text


def test_editing_keeps_every_digit_of_the_answer(app, client):
    _, _, carol = team_of_three(app, client)
    tid, _ = write(carol, answer="123456.789012, 0.1", units="N, mm")
    page = carol.get(f"/o/{TEAM}/tasks/{tid}/edit").text
    assert 'value="123456.789012, 0.1"' in page
