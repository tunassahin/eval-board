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

from . import services
from .api import get_bench, get_db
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


@router.get("/")
def home(request: Request, user: CurrentUser):
    return render(request, "home.html", user)


@router.get("/b/{slug}")
def benchmark_page(request: Request, user: CurrentUser, db: DB,
                   bench: Annotated[Benchmark, Depends(get_bench)]):
    return render(request, "benchmark.html", user, bench=bench,
                  board=services.leaderboard(db, bench))


@router.get("/b/{slug}/prompts.jsonl")
def prompts(bench: Annotated[Benchmark, Depends(get_bench)]):
    body = "".join(json.dumps(bench.public_item(i)) + "\n" for i in bench.items)
    return PlainTextResponse(body, media_type="application/x-ndjson", headers={
        "Content-Disposition": f'attachment; filename="{bench.slug}-prompts.jsonl"'})


@router.get("/b/{slug}/images/{name}")
def image(name: str, bench: Annotated[Benchmark, Depends(get_bench)]):
    folder = (bench.folder / "images").resolve()
    path = (folder / name).resolve()
    if path.parent != folder or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


@router.get("/s/{sub_id}")
def submission_page(sub_id: int, request: Request, user: CurrentUser, db: DB):
    sub = db.get(Submission, sub_id)
    if not sub or not services.can_view(sub, user):
        raise HTTPException(404, "Submission not found")
    bench = request.app.state.benchmarks.get(sub.benchmark_slug)
    items = bench.item_map() if bench else {}
    return render(request, "submission.html", user, sub=sub, bench=bench, items=items)


@router.get("/api")
def api_page(request: Request, user: CurrentUser):
    return render(request, "api.html", user)


# --- accounts ---------------------------------------------------------------

@router.get("/register")
def register_form(request: Request, user: CurrentUser):
    return render(request, "register.html", user)


@router.post("/register")
def register(request: Request, db: DB, username: Annotated[str, Form()],
             email: Annotated[str, Form()], password: Annotated[str, Form()],
             csrf: Annotated[str, Form()]):
    check_csrf(request, csrf)
    try:
        new = services.register(db, username, email, password)
    except services.ServiceError as e:
        return render(request, "register.html", None, 400, error=e.message,
                      username=username, email=email)
    request.session.clear()
    request.session["uid"] = new.id
    return RedirectResponse("/account", 303)


@router.get("/login")
def login_form(request: Request, user: CurrentUser):
    return render(request, "login.html", user)


@router.post("/login")
def login(request: Request, db: DB, login: Annotated[str, Form()],
          password: Annotated[str, Form()], csrf: Annotated[str, Form()]):
    check_csrf(request, csrf)
    found = services.authenticate(db, login, password)
    if not found:
        return render(request, "login.html", None, 400,
                      error="Wrong username/email or password.", login=login)
    request.session.clear()
    request.session["uid"] = found.id
    return RedirectResponse("/account", 303)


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
    bench = get_bench(benchmark, request)
    raw = await file.read(MAX_UPLOAD + 1)
    try:
        if len(raw) > MAX_UPLOAD:
            raise services.ServiceError("File is larger than 1 MB.")
        try:
            answers = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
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
