"""Organizations: teams with private benchmarks and team-only leaderboards.

Access rules, in one place:

* A team benchmark and every run on it are visible to members only. Everyone
  else gets the same 404 as for a benchmark that does not exist, so a team's
  benchmark names do not leak.
* Owners invite people, manage roles and upload, replace or delete benchmarks.
  Members download prompts and submit runs.
* Everyone in the team can write tasks. Reviewers and owners review them (never
  their own) and see every task with its answer; members see only their own
  tasks, so a held-out set stays held out from the people running models. See
  app/tasks.py.
* An organization always keeps at least one owner.

Team benchmarks are addressed as ``o.<org>.<slug>``. File benchmarks cannot
contain dots, so the two never collide.
"""

from __future__ import annotations

import dataclasses
import json
import re
import secrets
from datetime import timedelta

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from .benchmarks import Benchmark, BenchmarkError, parse
from .models import ROLES, Invite, Membership, Organization, OrgBenchmark, User, utcnow
from .security import hash_api_key
from .services import ServiceError

ORG_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,23}$")
BENCH_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")

MAX_OWNED_ORGS = 3
MAX_MEMBERS = 25
MAX_BENCHMARKS = 20
MAX_ITEMS = 500
MAX_OPEN_INVITES = 10
INVITE_DAYS = 7
INVITE_PREFIX = "ebi_"


def bench_key(org_slug: str, slug: str) -> str:
    return f"o.{org_slug}.{slug}"


def split_key(key: str) -> tuple[str, str] | None:
    parts = key.split(".")
    if len(parts) == 3 and parts[0] == "o":
        return parts[1], parts[2]
    return None


# --- organizations and members -------------------------------------------------

def create(db: Session, user: User, slug: str, name: str) -> Organization:
    slug, name = slug.strip().lower(), name.strip()
    if not ORG_SLUG.match(slug):
        raise ServiceError("Team URL: 2–24 lowercase letters, digits or '-', "
                           "starting with a letter or digit.")
    if not 1 <= len(name) <= 80 or "\0" in name:
        raise ServiceError("Team name: 1–80 characters.")
    owned = db.scalar(select(func.count()).select_from(Membership).where(
        Membership.user_id == user.id, Membership.role == "owner"))
    if owned >= MAX_OWNED_ORGS:
        raise ServiceError(f"You can own at most {MAX_OWNED_ORGS} teams.")
    if db.scalar(select(Organization).where(Organization.slug == slug)):
        raise ServiceError("That team URL is taken.")
    org = Organization(slug=slug, name=name, created_by=user.id)
    org.memberships.append(Membership(user_id=user.id, role="owner"))
    db.add(org)
    db.commit()
    return org


def membership(db: Session, org: Organization, user: User | None) -> Membership | None:
    if user is None:
        return None
    return db.scalar(select(Membership).where(Membership.org_id == org.id,
                                              Membership.user_id == user.id))


def get_for(db: Session, slug: str, user: User | None) -> tuple[Organization, Membership]:
    """The organization and the user's membership, or a 404 for everyone else."""
    org = db.scalar(select(Organization).where(Organization.slug == slug))
    m = membership(db, org, user) if org else None
    if not m:
        raise ServiceError("Team not found.", 404)
    return org, m


def require_owner(m: Membership) -> None:
    if m.role != "owner":
        raise ServiceError("Only team owners can do that.", 403)


def of_user(db: Session, user: User) -> list[Membership]:
    return list(db.scalars(select(Membership).join(Organization)
                           .where(Membership.user_id == user.id)
                           .order_by(Organization.name)).all())


def members(db: Session, org: Organization) -> list[Membership]:
    return list(db.scalars(select(Membership).join(User)
                           .where(Membership.org_id == org.id)
                           .order_by(case({r: i for i, r in enumerate(ROLES)}, value=Membership.role),
                                     User.username)).all())


def _owners(db: Session, org: Organization) -> int:
    return db.scalar(select(func.count()).select_from(Membership).where(
        Membership.org_id == org.id, Membership.role == "owner"))


def _target(db: Session, org: Organization, user_id: int) -> Membership:
    m = db.scalar(select(Membership).where(Membership.org_id == org.id,
                                           Membership.user_id == user_id))
    if not m:
        raise ServiceError("Member not found.", 404)
    return m


def remove_member(db: Session, org: Organization, actor: Membership, user_id: int) -> None:
    """Owners remove anyone; members can only remove themselves (leave)."""
    if actor.user_id != user_id:
        require_owner(actor)
    target = _target(db, org, user_id)
    if target.role == "owner" and _owners(db, org) == 1:
        raise ServiceError("A team needs at least one owner. Make someone else an "
                           "owner first.")
    db.delete(target)
    db.commit()


def set_role(db: Session, org: Organization, actor: Membership, user_id: int,
             role: str) -> None:
    require_owner(actor)
    if role not in ROLES:
        raise ServiceError("Unknown role.")
    target = _target(db, org, user_id)
    if target.role == "owner" and role != "owner" and _owners(db, org) == 1:
        raise ServiceError("A team needs at least one owner.")
    target.role = role
    db.commit()


# --- invites -------------------------------------------------------------------

def create_invite(db: Session, org: Organization, actor: Membership,
                  role: str = "member") -> str:
    """Return a single-use token. It is stored only as a hash and shown once."""
    require_owner(actor)
    if role not in ROLES:
        raise ServiceError("Unknown role.")
    if len(open_invites(db, org)) >= MAX_OPEN_INVITES:
        raise ServiceError(f"At most {MAX_OPEN_INVITES} open invites. Revoke one first.")
    token = INVITE_PREFIX + secrets.token_urlsafe(24)
    db.add(Invite(org_id=org.id, token_hash=hash_api_key(token), role=role,
                  created_by=actor.user_id,
                  expires_at=utcnow() + timedelta(days=INVITE_DAYS)))
    db.commit()
    return token


def open_invites(db: Session, org: Organization) -> list[Invite]:
    return list(db.scalars(select(Invite).where(
        Invite.org_id == org.id, Invite.used_at.is_(None), Invite.revoked_at.is_(None),
        Invite.expires_at > utcnow()).order_by(Invite.created_at.desc())).all())


def revoke_invite(db: Session, org: Organization, actor: Membership, invite_id: int) -> None:
    require_owner(actor)
    inv = db.get(Invite, invite_id)
    if not inv or inv.org_id != org.id:
        raise ServiceError("Invite not found.", 404)
    if inv.revoked_at is None:
        inv.revoked_at = utcnow()
        db.commit()


def find_invite(db: Session, token: str) -> Invite | None:
    """A usable invite for this token, or None (unknown, used, revoked, expired)."""
    if not token.startswith(INVITE_PREFIX):
        return None
    inv = db.scalar(select(Invite).where(Invite.token_hash == hash_api_key(token)))
    if (not inv or inv.used_at or inv.revoked_at or inv.expires_at <= utcnow()):
        return None
    return inv


def accept_invite(db: Session, token: str, user: User) -> Organization:
    inv = find_invite(db, token)
    if not inv:
        raise ServiceError("This invite link is invalid, expired or already used.", 404)
    org = inv.org
    if membership(db, org, user):
        return org      # already in: leave the link usable for the intended person
    count = db.scalar(select(func.count()).select_from(Membership).where(
        Membership.org_id == org.id))
    if count >= MAX_MEMBERS:
        raise ServiceError(f"This team is full ({MAX_MEMBERS} members).")
    db.add(Membership(org_id=org.id, user_id=user.id, role=inv.role))
    inv.used_by, inv.used_at = user.id, utcnow()
    db.commit()
    return org


# --- team benchmarks -----------------------------------------------------------

def _to_benchmark(org: Organization, row: OrgBenchmark) -> Benchmark:
    b = parse(row.spec, None, slug=bench_key(org.slug, row.slug))
    return dataclasses.replace(b, org=org.slug, local_slug=row.slug)


def upload_benchmark(db: Session, org: Organization, actor: Membership,
                     spec: object) -> tuple[OrgBenchmark, bool]:
    """Add or replace a team benchmark. Returns (row, created)."""
    require_owner(actor)
    if not isinstance(spec, dict):
        raise ServiceError("benchmark.json must be a JSON object.", 422)
    slug = spec.get("slug")
    if not isinstance(slug, str) or not BENCH_SLUG.match(slug):
        raise ServiceError("\"slug\": 2–32 lowercase letters, digits or '-'.", 422)
    if not isinstance(spec.get("items"), list) or not spec["items"]:
        raise ServiceError("\"items\" must be a non-empty list.", 422)
    if len(spec["items"]) > MAX_ITEMS:
        raise ServiceError(f"At most {MAX_ITEMS} items per team benchmark.", 413)
    try:
        json.dumps(spec, allow_nan=False)       # NaN is no JSON, PostgreSQL refuses to store it
    except (ValueError, RecursionError):
        raise ServiceError("benchmark.json contains NaN or infinity, or is nested too deeply.", 422) from None
    try:
        parse(spec, None, slug=bench_key(org.slug, slug))
    except BenchmarkError as e:
        raise ServiceError(str(e).replace(bench_key(org.slug, slug), slug), 422) from None

    row = db.scalar(select(OrgBenchmark).where(OrgBenchmark.org_id == org.id,
                                               OrgBenchmark.slug == slug))
    created = row is None
    if created:
        n = db.scalar(select(func.count()).select_from(OrgBenchmark).where(
            OrgBenchmark.org_id == org.id))
        if n >= MAX_BENCHMARKS:
            raise ServiceError(f"At most {MAX_BENCHMARKS} benchmarks per team.")
        row = OrgBenchmark(org_id=org.id, slug=slug, uploaded_by=actor.user_id)
        db.add(row)
    row.spec, row.version = spec, str(spec["version"])[:16]
    row.uploaded_by, row.updated_at = actor.user_id, utcnow()
    db.commit()
    return row, created


def delete_benchmark(db: Session, org: Organization, actor: Membership, slug: str) -> None:
    """Remove the benchmark. Its past runs stay visible to the team."""
    require_owner(actor)
    row = db.scalar(select(OrgBenchmark).where(OrgBenchmark.org_id == org.id,
                                               OrgBenchmark.slug == slug))
    if not row:
        raise ServiceError("Benchmark not found.", 404)
    db.delete(row)
    db.commit()


def benchmarks_of(db: Session, org: Organization) -> list[Benchmark]:
    rows = db.scalars(select(OrgBenchmark).where(OrgBenchmark.org_id == org.id)
                      .order_by(OrgBenchmark.slug)).all()
    return [_to_benchmark(org, r) for r in rows]


def visible_benchmarks(db: Session, user: User | None) -> list[Benchmark]:
    """Every team benchmark this user can use, across all their teams."""
    if user is None:
        return []
    out = []
    for m in of_user(db, user):
        out += benchmarks_of(db, m.org)
    return out


def resolve(db: Session, files: dict[str, Benchmark], key: str,
            user: User | None) -> Benchmark | None:
    """Look a benchmark up by key: a file benchmark, or a team benchmark the user
    belongs to. None for anything the user may not see."""
    if key in files:
        return files[key]
    parts = split_key(key)
    if not parts or user is None:
        return None
    org = db.scalar(select(Organization).where(Organization.slug == parts[0]))
    if not org or not membership(db, org, user):
        return None
    row = db.scalar(select(OrgBenchmark).where(OrgBenchmark.org_id == org.id,
                                               OrgBenchmark.slug == parts[1]))
    return _to_benchmark(org, row) if row else None


def is_member_for_key(db: Session, key: str, user: User | None) -> bool:
    """Whether a run on this benchmark key is visible to the user as a team member.
    Works even after the benchmark itself was deleted."""
    parts = split_key(key)
    if not parts or user is None:
        return False
    org = db.scalar(select(Organization).where(Organization.slug == parts[0]))
    return bool(org and membership(db, org, user))
