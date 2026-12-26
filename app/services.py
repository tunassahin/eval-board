"""Operations shared by the JSON API and the web pages."""

from __future__ import annotations

import re
import secrets
from datetime import timedelta
from functools import cache
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import grading
from .benchmarks import Benchmark
from .models import ApiKey, Submission, User, utcnow
from .security import hash_api_key, hash_password, new_api_key, verify_password

USERNAME = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
EMAIL = re.compile(r"^[^@\s\0]+@[^@\s\0]+\.[^@\s\0]+$")


class ServiceError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message, self.status = message, status


# --- accounts ---------------------------------------------------------------

def register(db: Session, username: str, email: str, password: str) -> User:
    username, email = username.strip(), email.strip().lower()
    if not USERNAME.match(username):
        raise ServiceError("Username: 3–32 letters, digits, '-' or '_'.")
    if not EMAIL.match(email) or len(email) > 254:
        raise ServiceError("Please enter a valid email address.")
    if not 10 <= len(password) <= 200:
        raise ServiceError("Password must be 10 to 200 characters.")
    taken = db.scalar(select(User).where(
        (func.lower(User.username) == username.lower()) | (User.email == email)))
    if taken:
        raise ServiceError("That username or email is already registered.")
    user = User(username=username, email=email, password_hash=hash_password(password))
    db.add(user)
    db.commit()
    return user


def authenticate(db: Session, login: str, password: str) -> User | None:
    login = login.strip()
    user = db.scalar(select(User).where(
        (User.email == login.lower()) | (func.lower(User.username) == login.lower())))
    # Without an account the same work is done, so that the time doesn't tell who has one.
    ok = verify_password(password, user.password_hash if user else _nobody())
    return user if user and ok else None


@cache
def _nobody() -> str:
    return hash_password(secrets.token_urlsafe(16))


def create_key(db: Session, user: User, name: str) -> str:
    name = (name.strip() or "default")[:64]
    active = db.scalar(select(func.count()).select_from(ApiKey).where(
        ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None)))
    if active >= 5:
        raise ServiceError("You already have 5 active keys. Revoke one first.")
    key, prefix, digest = new_api_key()
    db.add(ApiKey(user_id=user.id, name=name, prefix=prefix, key_hash=digest))
    db.commit()
    return key


def revoke_key(db: Session, user: User, key_id: int) -> None:
    key = db.get(ApiKey, key_id)
    if not key or key.user_id != user.id:
        raise ServiceError("Key not found.", 404)
    if key.revoked_at is None:
        key.revoked_at = utcnow()
        db.commit()


def user_for_key(db: Session, key: str) -> User | None:
    row = db.scalar(select(ApiKey).where(ApiKey.key_hash == hash_api_key(key),
                                         ApiKey.revoked_at.is_(None)))
    if not row:
        return None
    row.last_used_at = utcnow()
    db.commit()
    return row.user


# --- submissions ------------------------------------------------------------

def submit(db: Session, user: User, bench: Benchmark, answers: Any, model_name: str,
           *, is_public: bool, notes: str, via: str, per_hour: int,
           max_answers: int) -> tuple[Submission, dict]:
    model_name = model_name.strip()
    if "\0" in model_name + notes:             # PostgreSQL can't store it
        raise ServiceError("Model name and notes must be plain text.", 422)
    if not 1 <= len(model_name) <= 80:
        raise ServiceError("Model name: 1–80 characters.", 422)
    if not isinstance(answers, dict):
        raise ServiceError("Answers must be a JSON object mapping item id to a number "
                           "or a list of numbers.", 422)
    if len(answers) > max_answers:
        raise ServiceError(f"Too many answers (limit {max_answers}).", 413)

    since = utcnow() - timedelta(hours=1)
    recent = db.scalar(select(func.count()).select_from(Submission).where(
        Submission.user_id == user.id, Submission.created_at >= since))
    if recent >= per_hour:
        raise ServiceError(f"Rate limit: {per_hour} submissions per hour.", 429)

    if bench.private:
        is_public = False   # team runs are shared with the team, never published
    report = grading.grade(bench, answers)
    sub = Submission(user_id=user.id, benchmark_slug=bench.slug,
                     benchmark_version=bench.version, model_name=model_name,
                     notes=notes.strip()[:500], is_public=is_public, via=via,
                     overall=report["overall"], scores=report["scores"],
                     results=report["results"])
    db.add(sub)
    db.commit()
    return sub, report


def leaderboard(db: Session, bench: Benchmark, limit: int = 50) -> list[Submission]:
    """Best run per (user, model), highest overall score first. Public runs only,
    except on a team benchmark, where every run counts (only members see it).
    Runs on another version answered different tasks, so they are not ranked here."""
    where = [Submission.benchmark_slug == bench.slug,
             Submission.benchmark_version == bench.version]
    if not bench.private:
        where.append(Submission.is_public.is_(True))
    rows = db.scalars(select(Submission).where(*where).order_by(Submission.overall.desc(), Submission.created_at.asc())).all()
    best, seen = [], set()
    for s in rows:
        k = (s.user_id, s.model_name.lower())
        if k not in seen:
            seen.add(k)
            best.append(s)
    return best[:limit]


def runs_on_other_versions(db: Session, bench: Benchmark) -> int:
    """How many runs the leaderboard leaves out because the tasks have changed since."""
    where = [Submission.benchmark_slug == bench.slug,
             Submission.benchmark_version != bench.version]
    if not bench.private:
        where.append(Submission.is_public.is_(True))
    return db.scalar(select(func.count()).select_from(Submission).where(*where))


def can_view(db: Session, sub: Submission, user: User | None) -> bool:
    """Public runs: everyone. Private runs: their owner. Team runs: the team."""
    from .orgs import is_member_for_key
    if sub.is_public or (user is not None and user.id == sub.user_id):
        return True
    return is_member_for_key(db, sub.benchmark_slug, user)


def submission_json(sub: Submission, bench: Benchmark | None) -> dict:
    """Per-item pass/fail without reference answers."""
    return {
        "id": sub.id,
        "benchmark": sub.benchmark_slug,
        "benchmark_version": sub.benchmark_version,
        "model": sub.model_name,
        "user": sub.user.username,
        "public": sub.is_public,
        "created_at": sub.created_at.isoformat() + "Z",
        "overall": sub.overall,
        "scores": sub.scores,
        "results": [{"id": r["id"], "group": r["group"], "correct": r["correct"],
                     "answered": r["answered"]} for r in sub.results],
        "url": f"/s/{sub.id}",
    }
