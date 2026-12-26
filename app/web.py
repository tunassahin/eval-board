"""Server-rendered pages: browse benchmarks, sign up, manage keys, upload runs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import orgs, services, tasks
from .api import get_db, lookup
from .benchmarks import Benchmark
from .models import ApiKey, Submission, User
from .security import csrf_ok, csrf_token

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["pct"] = lambda v: "—" if v is None else f"{100 * v:.1f} %"
templates.env.filters["signed_pct"] = (
    lambda v: "—" if v is None else f"{100 * v:+.1f} pp")

DB = Annotated[Session, Depends(get_db)]
MAX_UPLOAD = 1_000_000


def current_user(request: Request, db: DB) -> User | None:
    uid = request.session.get("uid")
    return db.get(User, uid) if uid else None


CurrentUser = Annotated[User | None, Depends(current_user)]


def render(request: Request, name: str, user: User | None, status: int = 200, **ctx):
    ctx |= {"user": user, "csrf": csrf_token(request.session),
            "benchmarks": request.app.state.benchmarks}
    return templates.TemplateResponse(request, name, ctx, status_code=status)


def require_user(user: User | None) -> User:
    if not user:
        raise HTTPException(303, headers={"Location": "/login"})
    return user


def check_csrf(request: Request, token: str) -> None:
    if not csrf_ok(request.session, token):
        raise HTTPException(400, "Form expired, please reload the page and try again.")


def web_bench(slug: str, request: Request, db: DB, user: CurrentUser) -> Benchmark:
    return lookup(request, db, slug, user)


Bench = Annotated[Benchmark, Depends(web_bench)]


def log_in(request: Request, user: User) -> RedirectResponse:
    """Start a fresh session; go back to an invite link if one sent us here."""
    nxt = request.session.get("next", "")
    request.session.clear()
    request.session["uid"] = user.id
    return RedirectResponse(nxt if nxt.startswith("/join/") else "/account", 303)


@router.get("/")
def home(request: Request, user: CurrentUser):
    return render(request, "home.html", user)


@router.get("/b/{slug}")
def benchmark_page(request: Request, user: CurrentUser, db: DB, bench: Bench):
    return render(request, "benchmark.html", user, bench=bench,
                  board=services.leaderboard(db, bench),
                  older_runs=services.runs_on_other_versions(db, bench))


@router.get("/b/{slug}/prompts.jsonl")
def prompts(bench: Bench):
    body = "".join(json.dumps(bench.public_item(i)) + "\n" for i in bench.items)
    return PlainTextResponse(body, media_type="application/x-ndjson", headers={
        "Content-Disposition": f'attachment; filename="{bench.slug}-prompts.jsonl"'})


@router.get("/b/{slug}/images/{name}")
def image(name: str, bench: Bench):
    if bench.folder is None:
        raise HTTPException(404)
    folder = (bench.folder / "images").resolve()
    path = (folder / name).resolve()
    if path.parent != folder or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


@router.get("/s/{sub_id}")
def submission_page(sub_id: int, request: Request, user: CurrentUser, db: DB):
    sub = db.get(Submission, sub_id)
    if not sub or not services.can_view(db, sub, user):
        raise HTTPException(404, "Submission not found")
    bench = orgs.resolve(db, request.app.state.benchmarks, sub.benchmark_slug, user)
    items = bench.item_map() if bench else {}
    return render(request, "submission.html", user, sub=sub, bench=bench, items=items)


@router.get("/api")
def api_page(request: Request, user: CurrentUser):
    return render(request, "api.html", user)


@router.get("/docs")
def docs_page(request: Request, user: CurrentUser):
    return render(request, "docs.html", user)


EXAMPLE_RUN = "baseline: image-blind"


@router.get("/example")
def example_report(db: DB):
    """A real, public report to look at before signing up: the synthetic
    image-blind baseline, which shows what a perturbation gap looks like."""
    sub = db.scalar(select(Submission).join(User)
                    .where(User.username == "baselines", Submission.model_name == EXAMPLE_RUN,
                           Submission.is_public.is_(True))
                    .order_by(Submission.id))
    if not sub:
        raise HTTPException(404, "No example report on this server yet. "
                                 "Run `python -m app.seed` to add the baselines.")
    return RedirectResponse(f"/s/{sub.id}", 303)


# --- accounts ---------------------------------------------------------------

@router.get("/register")
def register_form(request: Request, user: CurrentUser):
    return render(request, "register.html", user)


@router.post("/register")
def register(request: Request, db: DB, username: Annotated[str, Form()],
             email: Annotated[str, Form()], password: Annotated[str, Form()],
             csrf: Annotated[str, Form()]):
    check_csrf(request, csrf)
    signups = request.app.state.signups
    if signups.blocked(""):
        return render(request, "register.html", None, 429, username=username, email=email,
                      error="Too many sign-ups right now. Please try again in an hour.")
    try:
        new = services.register(db, username, email, password)
        signups.add("")
    except services.ServiceError as e:
        return render(request, "register.html", None, 400, error=e.message,
                      username=username, email=email)
    return log_in(request, new)


@router.get("/login")
def login_form(request: Request, user: CurrentUser):
    return render(request, "login.html", user)


@router.post("/login")
def login(request: Request, db: DB, login: Annotated[str, Form()],
          password: Annotated[str, Form()], csrf: Annotated[str, Form()]):
    check_csrf(request, csrf)
    wrong, name = request.app.state.wrong_logins, login.strip().lower()[:254]
    if wrong.blocked(name):
        return render(request, "login.html", None, 429, login=login,
                      error="Too many wrong passwords for this account. Try again in 15 minutes.")
    found = services.authenticate(db, login, password)
    if found:
        wrong.clear(name)
    else:
        wrong.add(name)
        return render(request, "login.html", None, 400,
                      error="Wrong username/email or password.", login=login)
    return log_in(request, found)


@router.post("/logout")
def logout(request: Request, csrf: Annotated[str, Form()]):
    check_csrf(request, csrf)
    request.session.clear()
    return RedirectResponse("/", 303)


@router.get("/account")
def account(request: Request, user: CurrentUser, db: DB):
    user = require_user(user)
    keys = db.scalars(select(ApiKey).where(ApiKey.user_id == user.id)
                      .order_by(ApiKey.created_at.desc())).all()
    subs = db.scalars(select(Submission).where(Submission.user_id == user.id)
                      .order_by(Submission.created_at.desc()).limit(50)).all()
    return render(request, "account.html", user, keys=keys, subs=subs,
                  teams=orgs.of_user(db, user), team_benches=orgs.visible_benchmarks(db, user),
                  new_key=request.session.pop("new_key", None),
                  error=request.session.pop("error", None))


@router.post("/account/keys")
def new_key(request: Request, user: CurrentUser, db: DB,
            name: Annotated[str, Form()] = "", csrf: Annotated[str, Form()] = ""):
    user = require_user(user)
    check_csrf(request, csrf)
    try:
        request.session["new_key"] = services.create_key(db, user, name)
    except services.ServiceError as e:
        request.session["error"] = e.message
    return RedirectResponse("/account", 303)


@router.post("/account/keys/{key_id}/revoke")
def revoke(key_id: int, request: Request, user: CurrentUser, db: DB,
           csrf: Annotated[str, Form()]):
    user = require_user(user)
    check_csrf(request, csrf)
    services.revoke_key(db, user, key_id)
    return RedirectResponse("/account", 303)


@router.post("/account/upload")
async def upload(request: Request, user: CurrentUser, db: DB,
                 benchmark: Annotated[str, Form()], model: Annotated[str, Form()],
                 file: Annotated[UploadFile, File()], csrf: Annotated[str, Form()],
                 public: Annotated[bool, Form()] = False,
                 notes: Annotated[str, Form()] = ""):
    user = require_user(user)
    check_csrf(request, csrf)
    bench = lookup(request, db, benchmark, user)
    raw = await file.read(MAX_UPLOAD + 1)
    try:
        if len(raw) > MAX_UPLOAD:
            raise services.ServiceError("File is larger than 1 MB.")
        try:
            answers = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            raise services.ServiceError("That file is not valid JSON.") from None
        cfg = request.app.state.settings
        sub, _ = services.submit(db, user, bench, answers, model, is_public=public,
                                 notes=notes, via="web",
                                 per_hour=cfg.submissions_per_hour,
                                 max_answers=cfg.max_answers)
    except services.ServiceError as e:
        request.session["error"] = e.message
        return RedirectResponse("/account", 303)
    return RedirectResponse(f"/s/{sub.id}", 303)


# --- teams -----------------------------------------------------------------------

MAX_SPEC = 1_000_000


def flash(request: Request, message: str, kind: str = "error") -> None:
    request.session[kind] = message


def team_page_redirect(slug: str) -> RedirectResponse:
    return RedirectResponse(f"/o/{slug}", 303)


def team_or_404(db: Session, slug: str, user: User):
    try:
        return orgs.get_for(db, slug, user)
    except services.ServiceError as e:
        raise HTTPException(404, e.message) from None


def public_base(request: Request) -> str:
    base = str(request.base_url)
    if request.app.state.settings.secure_cookies and base.startswith("http://"):
        base = "https://" + base[len("http://"):]
    return base


@router.get("/orgs")
def teams(request: Request, user: CurrentUser, db: DB):
    user = require_user(user)
    return render(request, "teams.html", user, teams=orgs.of_user(db, user),
                  error=request.session.pop("error", None),
                  ok=request.session.pop("ok", None))


@router.post("/orgs")
def create_team(request: Request, user: CurrentUser, db: DB,
                slug: Annotated[str, Form()], name: Annotated[str, Form()],
                csrf: Annotated[str, Form()]):
    user = require_user(user)
    check_csrf(request, csrf)
    try:
        org = orgs.create(db, user, slug, name)
    except services.ServiceError as e:
        return render(request, "teams.html", user, 400, teams=orgs.of_user(db, user),
                      error=e.message, form_slug=slug, form_name=name)
    return team_page_redirect(org.slug)


@router.get("/o/{slug}")
def team_page(slug: str, request: Request, user: CurrentUser, db: DB):
    user = require_user(user)
    org, me = team_or_404(db, slug, user)
    benches = orgs.benchmarks_of(db, org)
    token = request.session.pop("invite", None)
    return render(request, "team.html", user, org=org, me=me,
                  members=orgs.members(db, org), benches=benches,
                  invites=orgs.open_invites(db, org) if me.role == "owner" else [],
                  invite_link=public_base(request) + "join/" + token if token else None,
                  error=request.session.pop("error", None),
                  ok=request.session.pop("ok", None), limits=orgs,
                  queue=tasks.review_queue(db, org, me))


def team_action(request: Request, user: User | None, db: Session, slug: str,
                csrf: str, action) -> RedirectResponse:
    """Run an owner/member action and come back to the team page with a message."""
    user = require_user(user)
    check_csrf(request, csrf)
    org, me = team_or_404(db, slug, user)
    try:
        done = action(org, me)
    except services.ServiceError as e:
        flash(request, e.message)
        return team_page_redirect(slug)
    if isinstance(done, RedirectResponse):
        return done
    if done:
        flash(request, done, "ok")
    return team_page_redirect(slug)


@router.post("/o/{slug}/invites")
def new_invite(slug: str, request: Request, user: CurrentUser, db: DB,
               csrf: Annotated[str, Form()], role: Annotated[str, Form()] = "member"):
    def act(org, me):
        request.session["invite"] = orgs.create_invite(db, org, me, role)
    return team_action(request, user, db, slug, csrf, act)


@router.post("/o/{slug}/invites/{invite_id}/revoke")
def revoke_invite(slug: str, invite_id: int, request: Request, user: CurrentUser, db: DB,
                  csrf: Annotated[str, Form()]):
    return team_action(request, user, db, slug, csrf,
                       lambda org, me: orgs.revoke_invite(db, org, me, invite_id))


@router.post("/o/{slug}/members/{user_id}/role")
def change_role(slug: str, user_id: int, request: Request, user: CurrentUser, db: DB,
                role: Annotated[str, Form()], csrf: Annotated[str, Form()]):
    return team_action(request, user, db, slug, csrf,
                       lambda org, me: orgs.set_role(db, org, me, user_id, role))


@router.post("/o/{slug}/members/{user_id}/remove")
def remove_member(slug: str, user_id: int, request: Request, user: CurrentUser, db: DB,
                  csrf: Annotated[str, Form()]):
    def act(org, me):
        leaving = me.user_id == user_id
        orgs.remove_member(db, org, me, user_id)
        if leaving:
            flash(request, f"You left {org.name}.", "ok")
            return RedirectResponse("/orgs", 303)
        return "Member removed."
    return team_action(request, user, db, slug, csrf, act)


@router.post("/o/{slug}/benchmarks")
async def upload_team_benchmark(slug: str, request: Request, user: CurrentUser, db: DB,
                                file: Annotated[UploadFile, File()],
                                csrf: Annotated[str, Form()]):
    raw = await file.read(MAX_SPEC + 1)

    def act(org, me):
        if len(raw) > MAX_SPEC:
            raise services.ServiceError("File is larger than 1 MB.")
        try:
            spec = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            raise services.ServiceError("That file is not valid JSON.") from None
        row, created = orgs.upload_benchmark(db, org, me, spec)
        return (f"{'Added' if created else 'Replaced'} {row.slug} v{row.version}.")
    return team_action(request, user, db, slug, csrf, act)


@router.post("/o/{slug}/benchmarks/{bench_slug}/delete")
def delete_team_benchmark(slug: str, bench_slug: str, request: Request, user: CurrentUser,
                          db: DB, csrf: Annotated[str, Form()]):
    def act(org, me):
        orgs.delete_benchmark(db, org, me, bench_slug)
        return f"Deleted {bench_slug}. Its past runs are kept."
    return team_action(request, user, db, slug, csrf, act)


@router.get("/join/{token}")
def join_page(token: str, request: Request, user: CurrentUser, db: DB):
    invite = orgs.find_invite(db, token)
    if not invite:
        raise HTTPException(404, "This invite link is invalid, expired or already used.")
    if not user:
        request.session["next"] = f"/join/{token}"
    already = bool(user and orgs.membership(db, invite.org, user))
    return render(request, "join.html", user, invite=invite, token=token, already=already)


@router.post("/join/{token}")
def join(token: str, request: Request, user: CurrentUser, db: DB,
         csrf: Annotated[str, Form()]):
    user = require_user(user)
    check_csrf(request, csrf)
    request.session.pop("next", None)
    try:
        org = orgs.accept_invite(db, token, user)
    except services.ServiceError as e:
        raise HTTPException(e.status, e.message) from None
    return team_page_redirect(org.slug)


# --- task authoring and review ---------------------------------------------------

TASK_FIELDS = ("bench_slug", "item_id", "group", "topic", "prompt", "answer", "units",
               "tol_pct", "calculation", "notes")


def task_form(t) -> dict[str, str]:
    """The edit form's fields for an existing task."""
    return {"bench_slug": t.bench_slug, "item_id": t.item_id, "group": t.group,
            "topic": t.topic, "prompt": t.prompt,
            "answer": ", ".join(f"{a:.15g}" for a in t.answer),
            "units": ", ".join(t.units) if any(t.units) else "",
            "tol_pct": f"{100 * t.rel_tol:g}", "calculation": t.calculation,
            "notes": t.notes}


async def read_form(request: Request) -> dict[str, str]:
    form = await request.form()
    return {k: v for k, v in form.items() if isinstance(v, str)}


def team_member(request: Request, user: User | None, db: Session, slug: str):
    user = require_user(user)
    org, me = team_or_404(db, slug, user)
    return user, org, me


def task_or_404(db: Session, org, me, task_id: int):
    try:
        return tasks.get(db, org, me, task_id)
    except services.ServiceError as e:
        raise HTTPException(404, e.message) from None


@router.get("/o/{slug}/tasks")
def task_list(slug: str, request: Request, user: CurrentUser, db: DB, status: str = ""):
    user, org, me = team_member(request, user, db, slug)
    status = status if status in tasks.STATE_LABELS else ""
    return render(request, "tasks.html", user, org=org, me=me, state=status,
                  rows=tasks.visible(db, org, me, status or None),
                  queue=tasks.review_queue(db, org, me),
                  ready=tasks.ready_to_publish(db, org) if me.role == "owner" else {},
                  versions={b.local_slug: b.version for b in orgs.benchmarks_of(db, org)},
                  labels=tasks.STATE_LABELS, reviewer=tasks.can_review(me),
                  error=request.session.pop("error", None),
                  ok=request.session.pop("ok", None))


@router.get("/o/{slug}/tasks/new")
def new_task_form(slug: str, request: Request, user: CurrentUser, db: DB, bench: str = ""):
    user, org, me = team_member(request, user, db, slug)
    return render(request, "task_edit.html", user, org=org, me=me, task=None,
                  f={"bench_slug": bench, "group": "text", "tol_pct": "1"},
                  benches=orgs.benchmarks_of(db, org))


@router.post("/o/{slug}/tasks/new")
async def new_task(slug: str, request: Request, user: CurrentUser, db: DB):
    user, org, me = team_member(request, user, db, slug)
    f = await read_form(request)
    check_csrf(request, f.get("csrf", ""))
    try:
        t = tasks.create(db, org, me, tasks.parse_form(f))
    except services.ServiceError as e:
        return render(request, "task_edit.html", user, 400, org=org, me=me, task=None,
                      f=f, error=e.message, benches=orgs.benchmarks_of(db, org))
    flash(request, "Saved as a draft.", "ok")
    return RedirectResponse(f"/o/{slug}/tasks/{t.id}", 303)


@router.get("/o/{slug}/tasks/{task_id}")
def task_page(slug: str, task_id: int, request: Request, user: CurrentUser, db: DB):
    user, org, me = team_member(request, user, db, slug)
    t = task_or_404(db, org, me, task_id)
    return render(request, "task.html", user, org=org, me=me, t=t, check=tasks.check(t),
                  labels=tasks.STATE_LABELS, reviewer=tasks.can_review(me),
                  editable=t.status in tasks.EDITABLE,
                  error=request.session.pop("error", None),
                  ok=request.session.pop("ok", None))


@router.get("/o/{slug}/tasks/{task_id}/edit")
def edit_task_form(slug: str, task_id: int, request: Request, user: CurrentUser, db: DB):
    user, org, me = team_member(request, user, db, slug)
    t = task_or_404(db, org, me, task_id)
    if t.author_id != me.user_id or t.status not in tasks.EDITABLE:
        return RedirectResponse(f"/o/{slug}/tasks/{t.id}", 303)
    return render(request, "task_edit.html", user, org=org, me=me, task=t, f=task_form(t),
                  benches=orgs.benchmarks_of(db, org))


@router.post("/o/{slug}/tasks/{task_id}/edit")
async def edit_task(slug: str, task_id: int, request: Request, user: CurrentUser, db: DB):
    user, org, me = team_member(request, user, db, slug)
    t = task_or_404(db, org, me, task_id)
    f = await read_form(request)
    check_csrf(request, f.get("csrf", ""))
    try:
        tasks.update(db, org, me, t, tasks.parse_form(f))
    except services.ServiceError as e:
        db.rollback()
        return render(request, "task_edit.html", user, 400, org=org, me=me, task=t, f=f,
                      error=e.message, benches=orgs.benchmarks_of(db, org))
    flash(request, "Saved.", "ok")
    return RedirectResponse(f"/o/{slug}/tasks/{t.id}", 303)


def task_step(request: Request, user, db: Session, slug: str, task_id: int, csrf: str,
              action, done: str) -> RedirectResponse:
    user, org, me = team_member(request, user, db, slug)
    check_csrf(request, csrf)
    t = task_or_404(db, org, me, task_id)
    try:
        action(org, me, t)
    except services.ServiceError as e:
        db.rollback()
        flash(request, e.message)
        return RedirectResponse(f"/o/{slug}/tasks/{task_id}", 303)
    flash(request, done, "ok")
    return RedirectResponse(f"/o/{slug}/tasks/{task_id}", 303)


@router.post("/o/{slug}/tasks/{task_id}/submit")
def submit_task(slug: str, task_id: int, request: Request, user: CurrentUser, db: DB,
                csrf: Annotated[str, Form()]):
    return task_step(request, user, db, slug, task_id, csrf,
                     lambda org, me, t: tasks.submit(db, org, me, t), "Sent to review.")


@router.post("/o/{slug}/tasks/{task_id}/withdraw")
def withdraw_task(slug: str, task_id: int, request: Request, user: CurrentUser, db: DB,
                  csrf: Annotated[str, Form()]):
    return task_step(request, user, db, slug, task_id, csrf,
                     lambda org, me, t: tasks.withdraw(db, org, me, t),
                     "Withdrawn. It is a draft again.")


@router.post("/o/{slug}/tasks/{task_id}/review")
def review_task(slug: str, task_id: int, request: Request, user: CurrentUser, db: DB,
                decision: Annotated[str, Form()], csrf: Annotated[str, Form()],
                comment: Annotated[str, Form()] = ""):
    done = "Approved." if decision == "approve" else "Sent back to the author."
    return task_step(request, user, db, slug, task_id, csrf,
                     lambda org, me, t: tasks.review(db, org, me, t, decision, comment), done)


@router.post("/o/{slug}/tasks/{task_id}/delete")
def delete_task(slug: str, task_id: int, request: Request, user: CurrentUser, db: DB,
                csrf: Annotated[str, Form()]):
    user, org, me = team_member(request, user, db, slug)
    check_csrf(request, csrf)
    t = task_or_404(db, org, me, task_id)
    try:
        tasks.delete(db, org, me, t)
    except services.ServiceError as e:
        flash(request, e.message)
        return RedirectResponse(f"/o/{slug}/tasks/{task_id}", 303)
    flash(request, "Task deleted.", "ok")
    return RedirectResponse(f"/o/{slug}/tasks", 303)


@router.post("/o/{slug}/tasks/publish")
def publish_tasks(slug: str, request: Request, user: CurrentUser, db: DB,
                  bench: Annotated[str, Form()], csrf: Annotated[str, Form()]):
    user, org, me = team_member(request, user, db, slug)
    check_csrf(request, csrf)
    try:
        version, n = tasks.publish(db, org, me, bench)
    except services.ServiceError as e:
        flash(request, e.message)
    else:
        flash(request, f"Published {n} task{'s' if n != 1 else ''} to {bench} v{version}.", "ok")
    return RedirectResponse(f"/o/{slug}/tasks", 303)
