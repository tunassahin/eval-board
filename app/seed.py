"""Add the two synthetic baselines to the public leaderboard (idempotent,
once per version of the benchmark).

    python -m app.seed

They are submitted by a `baselines` account that cannot log in, and their
model names and notes say that no model produced them.
"""

from __future__ import annotations

import secrets

from sqlalchemy import select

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


def main() -> None:
    cfg = Settings.from_env()
    db = Database(cfg.database_url)
    bench = load_all(cfg.benchmarks_dir)["engineering-mech-v1"]
    with db.sessions() as s:
        user = s.scalar(select(User).where(User.username == "baselines"))
        if not user:
            user = User(username="baselines", email="baselines@invalid",
                        password_hash=hash_password(secrets.token_urlsafe(32)))
            s.add(user)
            s.commit()
        for model, fn, notes in RUNS:
            exists = s.scalar(select(Submission).where(Submission.user_id == user.id,
                                                       Submission.model_name == model,
                                                       Submission.benchmark_version == bench.version))
            if exists:
                continue
            services.submit(s, user, bench, fn(bench), model, is_public=True, notes=notes,
                            via="seed", per_hour=100, max_answers=cfg.max_answers)
            print(f"added {model}")


if __name__ == "__main__":
    main()
