"""Fill the public leaderboards (idempotent, once per version of a benchmark).

    python -m app.seed

* two synthetic baselines, by a `baselines` account. Their names and notes say
  that no model produced them.
* the recorded runs of real models that lie in a benchmark's `runs` folder, by a
  `recorded-runs` account. Each note says where every reply can be read.

Nobody can log into either account.
"""

from __future__ import annotations

import json
import secrets

from sqlalchemy import func, select

from scripts.baselines import image_blind, reference

from . import services
from .benchmarks import load_all
from .config import Settings
from .db import Database
from .models import Submission, User
from .security import hash_password

RUNS = (
    ("baseline: reference answers", reference,
     "Synthetic baseline, not a model: the reference answers themselves. Shows the ceiling."),
    ("baseline: image-blind", image_blind,
     "Synthetic baseline, not a model: answers every perturbed sketch as if it were "
     "its original twin, i.e. ignores the figure. Shows what a perturbation gap looks like."),
)


def _account(s, name: str) -> User | None:
    """An account that nobody can log into: its password is thrown away, and its address is one that sign-up refuses."""
    user = s.scalar(select(User).where(User.email == f"{name}@invalid"))
    if user or s.scalar(select(User).where(func.lower(User.username) == name)):
        return user                                # None if somebody else has taken the name
    user = User(username=name, email=f"{name}@invalid", password_hash=hash_password(secrets.token_urlsafe(32)))
    s.add(user)
    s.commit()
    return user


def _add(s, user, bench, model, answers, notes, max_answers) -> None:
    if s.scalar(select(Submission).where(Submission.user_id == user.id, Submission.model_name == model, Submission.benchmark_slug == bench.slug,
                                         Submission.benchmark_version == bench.version)):
        return
    services.submit(s, user, bench, answers, model, is_public=True, notes=notes, via="seed", per_hour=100, max_answers=max_answers)
    print(f"added {model} to {bench.slug}")


def main() -> None:
    cfg = Settings.from_env()
    db = Database(cfg.database_url)
    benches = load_all(cfg.benchmarks_dir)
    with db.sessions() as s:
        if (bench := benches.get("engineering-mech-v1")) and (user := _account(s, "baselines")):
            for model, fn, notes in RUNS:
                _add(s, user, bench, model, fn(bench), notes, cfg.max_answers)
        for bench in benches.values():
            files = sorted((bench.folder / "runs").glob("*.json"))
            if files and (user := _account(s, "recorded-runs")):
                for f in files:
                    run = json.loads(f.read_text())
                    _add(s, user, bench, run["model"], run["answers"], run["notes"], cfg.max_answers)


if __name__ == "__main__":
    main()
