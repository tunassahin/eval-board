"""Settings, read once from environment variables."""

from __future__ import annotations

import os
import secrets
import warnings
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _database_url(raw: str) -> str:
    # Render/Heroku-style URLs say postgres://; SQLAlchemy wants a driver name.
    if raw.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://"):]
    if raw.startswith("postgresql://"):
        raw = "postgresql+psycopg://" + raw[len("postgresql://"):]
    return raw


@dataclass(frozen=True)
class Settings:
    database_url: str
    secret_key: str
    benchmarks_dir: Path
    submissions_per_hour: int
    secure_cookies: bool
    max_answers: int = 5000

    @classmethod
    def from_env(cls) -> "Settings":
        secret = os.environ.get("SECRET_KEY")
        if not secret:
            warnings.warn("SECRET_KEY not set: using a random key, sessions reset on restart")
            secret = secrets.token_urlsafe(32)
        return cls(
            database_url=_database_url(os.environ.get("DATABASE_URL", "sqlite:///./evalboard.db")),
            secret_key=secret,
            benchmarks_dir=Path(os.environ.get("BENCHMARKS_DIR", ROOT / "benchmarks")),
            submissions_per_hour=int(os.environ.get("SUBMISSIONS_PER_HOUR", "20")),
            secure_cookies=os.environ.get("SECURE_COOKIES", "0") == "1",
        )
