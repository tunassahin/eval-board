"""JSON API, authenticated with `Authorization: Bearer eb_...` keys."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from . import orgs, services
from .benchmarks import Benchmark
from .models import Submission, User

router = APIRouter(prefix="/api/v1", tags=["api"])
bearer = HTTPBearer(auto_error=False)


def get_db(request: Request):
    yield from request.app.state.db.session()


DB = Annotated[Session, Depends(get_db)]


def api_user(db: DB,
             cred: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> User:
    user = services.user_for_key(db, cred.credentials) if cred else None
    if not user:
        raise HTTPException(401, "Missing or invalid API key",
                            headers={"WWW-Authenticate": "Bearer"})
    return user


def optional_user(db: DB,
                  cred: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
                  ) -> User | None:
    return services.user_for_key(db, cred.credentials) if cred else None


def lookup(request: Request, db: Session, slug: str, user: User | None) -> Benchmark:
    bench = orgs.resolve(db, request.app.state.benchmarks, slug, user)
    if not bench:
        raise HTTPException(404, "Unknown benchmark")
    return bench


def get_bench(slug: str, request: Request, db: DB,
              user: Annotated[User | None, Depends(optional_user)]) -> Benchmark:
    """A file benchmark, or a team benchmark if the API key's user is a member."""
    return lookup(request, db, slug, user)


def _err(e: services.ServiceError) -> HTTPException:
    return HTTPException(e.status, e.message)


class SubmissionIn(BaseModel):
    model: str = Field(..., max_length=80, examples=["my-model-2026-12"])
    answers: dict[str, Any] = Field(..., examples=[{"bolt-torque-m12": 88.0,
                                                    "beam-01": [9.17, 22.92]}])
    public: bool = False
    notes: str = Field("", max_length=500)


def _bench_summary(b: Benchmark) -> dict:
    return {"slug": b.slug, "name": b.name, "version": b.version,
            "description": b.description, "items": len(b.items),
            "groups": list(b.groups), "derived": [d.name for d in b.derived],
            "public_answers": b.public_answers, "team": b.org}


@router.get("/benchmarks")
def list_benchmarks(request: Request, db: DB,
                    user: Annotated[User | None, Depends(optional_user)]) -> list[dict]:
    """Public benchmarks, plus your teams' benchmarks when you send an API key."""
    benches = list(request.app.state.benchmarks.values()) + orgs.visible_benchmarks(db, user)
    return [_bench_summary(b) for b in benches]


@router.get("/benchmarks/{slug}")
def get_benchmark(bench: Annotated[Benchmark, Depends(get_bench)]) -> dict:
    """Benchmark details and prompts. Reference answers are never included."""
    return _bench_summary(bench) | {"tasks": [bench.public_item(i) for i in bench.items]}


@router.get("/benchmarks/{slug}/leaderboard")
def get_leaderboard(bench: Annotated[Benchmark, Depends(get_bench)], db: DB) -> list[dict]:
    return [{"rank": n, "model": s.model_name, "user": s.user.username,
             "overall": s.overall, "scores": s.scores, "submission": s.id,
             "created_at": s.created_at.isoformat() + "Z"}
            for n, s in enumerate(services.leaderboard(db, bench), 1)]


@router.post("/benchmarks/{slug}/submissions", status_code=201)
def create_submission(body: SubmissionIn, request: Request, db: DB,
                      bench: Annotated[Benchmark, Depends(get_bench)],
                      user: Annotated[User, Depends(api_user)]) -> dict:
    cfg = request.app.state.settings
    try:
        sub, report = services.submit(
            db, user, bench, body.answers, body.model, is_public=body.public,
            notes=body.notes, via="api", per_hour=cfg.submissions_per_hour,
            max_answers=cfg.max_answers)
    except services.ServiceError as e:
        raise _err(e) from None
    return services.submission_json(sub, bench) | {
        "answered": report["answered"], "unknown_ids": report["unknown_ids"]}


@router.get("/submissions/{sub_id}")
def get_submission(sub_id: int, request: Request, db: DB,
                   user: Annotated[User | None, Depends(optional_user)]) -> dict:
    sub = db.get(Submission, sub_id)
    if not sub or not services.can_view(db, sub, user):
        raise HTTPException(404, "Submission not found")
    return services.submission_json(sub, None)


# --- teams -----------------------------------------------------------------------

@router.get("/orgs")
def list_orgs(db: DB, user: Annotated[User, Depends(api_user)]) -> list[dict]:
    """Teams you belong to, with your role and their benchmarks."""
    return [{"slug": m.org.slug, "name": m.org.name, "role": m.role,
             "benchmarks": [b.slug for b in orgs.benchmarks_of(db, m.org)]}
            for m in orgs.of_user(db, user)]


@router.put("/orgs/{org_slug}/benchmarks")
def upload_benchmark(org_slug: str, spec: dict[str, Any], db: DB,
                     user: Annotated[User, Depends(api_user)]) -> dict:
    """Add or replace a team benchmark (owners only). The body is a
    `benchmark.json` document; text-only items, up to 500. It is stored on the
    server and visible only to the team, so it can serve as a held-out set."""
    try:
        org, m = orgs.get_for(db, org_slug, user)
        row, created = orgs.upload_benchmark(db, org, m, spec)
    except services.ServiceError as e:
        raise _err(e) from None
    bench = orgs.resolve(db, {}, orgs.bench_key(org.slug, row.slug), user)
    return _bench_summary(bench) | {"created": created}
