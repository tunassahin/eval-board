"""JSON API, authenticated with `Authorization: Bearer eb_...` keys."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from . import services
from .benchmarks import Benchmark
from .models import Submission, User

router = APIRouter(prefix="/api/v1", tags=["api"])
bearer = HTTPBearer(auto_error=False)


def get_db(request: Request):
    yield from request.app.state.db.session()


DB = Annotated[Session, Depends(get_db)]


def get_bench(slug: str, request: Request) -> Benchmark:
    bench = request.app.state.benchmarks.get(slug)
    if not bench:
        raise HTTPException(404, "Unknown benchmark")
    return bench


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


class SubmissionIn(BaseModel):
    model: str = Field(..., max_length=80, examples=["my-model-2026-12"])
    answers: dict[str, Any] = Field(..., examples=[{"bolt-torque-m12": 91.0,
                                                    "beam-01": [9.17, 22.92]}])
    public: bool = False
    notes: str = Field("", max_length=500)


def _bench_summary(b: Benchmark) -> dict:
    return {"slug": b.slug, "name": b.name, "version": b.version,
            "description": b.description, "items": len(b.items),
            "groups": list(b.groups), "derived": [d.name for d in b.derived],
            "public_answers": b.public_answers}


@router.get("/benchmarks")
def list_benchmarks(request: Request) -> list[dict]:
    return [_bench_summary(b) for b in request.app.state.benchmarks.values()]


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
        raise HTTPException(e.status, e.message) from None
    return services.submission_json(sub, bench) | {
        "answered": report["answered"], "unknown_ids": report["unknown_ids"]}


@router.get("/submissions/{sub_id}")
def get_submission(sub_id: int, request: Request, db: DB,
                   user: Annotated[User | None, Depends(optional_user)]) -> dict:
    sub = db.get(Submission, sub_id)
    if not sub or not services.can_view(sub, user):
        raise HTTPException(404, "Submission not found")
    return services.submission_json(sub, request.app.state.benchmarks.get(sub.benchmark_slug))
