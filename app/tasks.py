"""Writing and reviewing tasks inside a team, then publishing them as a benchmark.

The flow, one task at a time:

    draft ──submit──▶ in_review ──approve──▶ approved ──publish──▶ published
      ▲                  │   │
      └────withdraw──────┘   └─request changes─▶ changes_requested ──submit──▶ …

Rules:

* Any member writes tasks. A task can only go to review when the author's own
  calculation (app/calc.py) reproduces the answer they typed, to within a
  quarter of the task's tolerance. That catches typos and unit slips before a
  reviewer spends time on it.
* Reviewers and owners review. Nobody reviews their own task, so every
  published task has been checked by a second person.
* Asking for changes needs a comment; the history keeps every decision with the
  revision it applied to.
* Owners publish: every approved task for a benchmark goes in at once as a new
  version (1 → 2 → …). Old runs keep the version they were graded on.
* Editing a published task sends it back to draft; the benchmark keeps the
  reviewed version until the new one is approved and published.
* Members see only their own tasks; reviewers and owners see all of them,
  answers included. The calculation never leaves the task: it is not copied
  into the benchmark.
"""

from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import calc, orgs
from .models import Membership, Organization, OrgBenchmark, OrgTask, TaskEvent, utcnow
from .services import ServiceError

ITEM_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
GROUP = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
MAX_TASKS = 1000
MAX_PROMPT = 6000
MAX_NOTES = 2000
MAX_COMMENT = 2000
EDITABLE = ("draft", "changes_requested", "published")
STATE_LABELS = {"draft": "draft", "in_review": "in review",
                "changes_requested": "changes requested", "approved": "approved",
                "published": "published"}


def can_review(m: Membership) -> bool:
    return m.role in ("owner", "reviewer")


# --- input ---------------------------------------------------------------------

@dataclass
class TaskInput:
    bench_slug: str
    item_id: str
    group: str
    topic: str
    prompt: str
    answer: list[float]
    units: list[str]
    rel_tol: float
    calculation: str
    notes: str


def _numbers(text: str) -> list[float]:
    parts = [p for p in re.split(r"[,;\s]+", text.strip()) if p]
    try:
        out = [float(p) for p in parts]
    except ValueError:
        raise ServiceError("Answer: numbers separated by commas, e.g. 52.9 or 16.6, 25.9.") from None
    if not out or not all(math.isfinite(v) for v in out):
        raise ServiceError("Answer: at least one finite number.")
    if len(out) > 10:
        raise ServiceError("Answer: at most 10 numbers.")
    return out


def parse_form(f: dict[str, str]) -> TaskInput:
    """Validate the fields of the task form (all strings)."""
    if any("\0" in v for v in f.values()):         # PostgreSQL can't store it
        raise ServiceError("The form contains characters that are not text.")
    bench = f.get("bench_slug", "").strip().lower()
    if not orgs.BENCH_SLUG.match(bench):
        raise ServiceError("Benchmark: 2–32 lowercase letters, digits or '-'.")
    item_id = f.get("item_id", "").strip()
    if not ITEM_ID.match(item_id):
        raise ServiceError("Task id: 1–64 letters, digits, '-', '_' or '.'.")
    group = (f.get("group", "").strip().lower() or "text")
    if not GROUP.match(group):
        raise ServiceError("Group: up to 32 lowercase letters, digits, '-' or '_'.")
    prompt = f.get("prompt", "").strip()
    if not 10 <= len(prompt) <= MAX_PROMPT:
        raise ServiceError(f"Prompt: 10–{MAX_PROMPT} characters.")
    answer = _numbers(f.get("answer", ""))
    units_raw = f.get("units", "").strip()
    units = [u.strip()[:24] for u in units_raw.split(",")] if units_raw else [""] * len(answer)
    if len(units) != len(answer):
        raise ServiceError(f"Units: give one per answer ({len(answer)}), separated by commas.")
    try:
        tol_pct = float(f.get("tol_pct", "1") or "1")
    except ValueError:
        raise ServiceError("Tolerance: a percentage such as 1 or 2.5.") from None
    if not 0.01 <= tol_pct <= 20:
        raise ServiceError("Tolerance: between 0.01 % and 20 %.")
    calculation = f.get("calculation", "").replace("\r\n", "\n").strip()
    if len(calculation) > calc.MAX_SOURCE:
        raise ServiceError(f"Calculation: at most {calc.MAX_SOURCE} characters.")
    notes = f.get("notes", "").strip()
    if len(notes) > MAX_NOTES:
        raise ServiceError(f"Note to reviewer: at most {MAX_NOTES} characters.")
    return TaskInput(bench, item_id, group, f.get("topic", "").strip()[:64], prompt,
                     answer, units, round(tol_pct / 100, 6), calculation, notes)


# --- the answer check ------------------------------------------------------------

@dataclass
class Check:
    ok: bool
    message: str
    computed: list[float] | None = None


def check(task: OrgTask) -> Check:
    """Does the author's calculation reproduce the stated answer?"""
    if not task.calculation.strip():
        return Check(False, "No calculation yet. Write the steps that give the answer, "
                            "ending with  answer = …")
    try:
        got = calc.run(task.calculation)
    except calc.CalcError as e:
        return Check(False, f"Calculation error, {e}")
    if len(got) != len(task.answer):
        return Check(False, f"The calculation gives {len(got)} number(s), the answer has "
                            f"{len(task.answer)}.", got)
    tol = task.rel_tol / 4
    for i, (g, a) in enumerate(zip(got, task.answer), 1):
        if not math.isclose(g, a, rel_tol=tol, abs_tol=1e-9):
            return Check(False, f"Answer {i}: the calculation gives {g:.6g}, the answer "
                                f"says {a:.6g} (must agree within {100 * tol:.3g} %).", got)
    return Check(True, "The calculation reproduces the answer.", got)


# --- reading -----------------------------------------------------------------------

def visible(db: Session, org: Organization, m: Membership,
            status: str | None = None) -> list[OrgTask]:
    q = select(OrgTask).where(OrgTask.org_id == org.id)
    if not can_review(m):
        q = q.where(OrgTask.author_id == m.user_id)
    if status:
        q = q.where(OrgTask.status == status)
    return list(db.scalars(q.order_by(OrgTask.updated_at.desc())).all())


def get(db: Session, org: Organization, m: Membership, task_id: int) -> OrgTask:
    t = db.get(OrgTask, task_id)
    if not t or t.org_id != org.id or not (can_review(m) or t.author_id == m.user_id):
        raise ServiceError("Task not found.", 404)
    return t


def review_queue(db: Session, org: Organization, m: Membership) -> int:
    """Tasks waiting for this person's review (0 for plain members)."""
    if not can_review(m):
        return 0
    return db.scalar(select(func.count()).select_from(OrgTask).where(
        OrgTask.org_id == org.id, OrgTask.status == "in_review",
        OrgTask.author_id != m.user_id))


# --- writing -----------------------------------------------------------------------

def _event(db: Session, t: OrgTask, m: Membership, kind: str, comment: str = "") -> None:
    db.add(TaskEvent(task_id=t.id, user_id=m.user_id, kind=kind, revision=t.revision,
                     comment=comment))


def _bench_row(db: Session, org: Organization, slug: str) -> OrgBenchmark | None:
    return db.scalar(select(OrgBenchmark).where(OrgBenchmark.org_id == org.id,
                                                OrgBenchmark.slug == slug))


def in_benchmark(db: Session, org: Organization, t: OrgTask) -> bool:
    """Whether the task's team benchmark still contains the item published from it.
    True for a reopened task too: its draft is a new revision of a live item."""
    if not t.published_version:
        return False
    row = _bench_row(db, org, t.bench_slug)
    return bool(row and any(i.get("id") == t.item_id for i in row.spec["items"]))


def _check_unique(db: Session, org: Organization, data: TaskInput,
                  task: OrgTask | None) -> None:
    task_id = task.id if task else None
    clash = db.scalar(select(OrgTask).where(
        OrgTask.org_id == org.id, OrgTask.bench_slug == data.bench_slug,
        OrgTask.item_id == data.item_id, OrgTask.id != (task_id or -1)))
    if clash:
        raise ServiceError(f"There is already a task {data.item_id} for {data.bench_slug}.")
    row = _bench_row(db, org, data.bench_slug)
    moved = task is None or (task.bench_slug, task.item_id) != (data.bench_slug, data.item_id)
    if row and moved and any(i.get("id") == data.item_id for i in row.spec["items"]):
        raise ServiceError(f"{data.bench_slug} already has an item {data.item_id} "
                           "(from an uploaded file). Pick another id.")


def _apply(t: OrgTask, data: TaskInput) -> None:
    for k, v in vars(data).items():
        setattr(t, k, v)
    t.updated_at = utcnow()


def create(db: Session, org: Organization, m: Membership, data: TaskInput) -> OrgTask:
    n = db.scalar(select(func.count()).select_from(OrgTask).where(OrgTask.org_id == org.id))
    if n >= MAX_TASKS:
        raise ServiceError(f"A team can have at most {MAX_TASKS} tasks.")
    _check_unique(db, org, data, None)
    t = OrgTask(org_id=org.id, author_id=m.user_id, status="draft", revision=0)
    _apply(t, data)
    db.add(t)
    db.commit()
    return t


def update(db: Session, org: Organization, m: Membership, t: OrgTask,
           data: TaskInput) -> None:
    if t.author_id != m.user_id:
        raise ServiceError("Only the author can edit a task.", 403)
    if t.status not in EDITABLE:
        raise ServiceError("Withdraw the task from review before editing it.", 409)
    if (data.bench_slug, data.item_id) != (t.bench_slug, t.item_id) and in_benchmark(db, org, t):
        raise ServiceError("A published task keeps its benchmark and id.", 409)
    _check_unique(db, org, data, t)
    if t.status == "published":
        t.status = "draft"
        _event(db, t, m, "reopened")
    _apply(t, data)
    db.commit()


def submit(db: Session, org: Organization, m: Membership, t: OrgTask) -> None:
    if t.author_id != m.user_id:
        raise ServiceError("Only the author can send a task to review.", 403)
    if t.status not in ("draft", "changes_requested"):
        raise ServiceError("This task is not a draft.", 409)
    c = check(t)
    if not c.ok:
        raise ServiceError("Not sent: " + c.message)
    t.status, t.revision, t.updated_at = "in_review", t.revision + 1, utcnow()
    t.approved_by = None
    _event(db, t, m, "submitted")
    db.commit()


def withdraw(db: Session, org: Organization, m: Membership, t: OrgTask) -> None:
    if t.author_id != m.user_id:
        raise ServiceError("Only the author can withdraw a task.", 403)
    if t.status not in ("in_review", "approved"):
        raise ServiceError("This task is not in review.", 409)
    t.status, t.updated_at = "draft", utcnow()
    _event(db, t, m, "withdrawn")
    db.commit()


def review(db: Session, org: Organization, m: Membership, t: OrgTask,
           decision: str, comment: str) -> None:
    if not can_review(m):
        raise ServiceError("Only reviewers and owners can review tasks.", 403)
    if t.author_id == m.user_id:
        raise ServiceError("You cannot review your own task.", 403)
    if t.status != "in_review":
        raise ServiceError("This task is not waiting for review.", 409)
    comment = comment.strip()
    if len(comment) > MAX_COMMENT:
        raise ServiceError(f"Comment: at most {MAX_COMMENT} characters.")
    if decision == "approve":
        if not check(t).ok:       # cannot happen through the UI; guard anyway
            raise ServiceError("The answer check fails; ask for changes instead.")
        t.status, t.approved_by = "approved", m.user_id
        _event(db, t, m, "approved", comment)
    elif decision == "changes":
        if not comment:
            raise ServiceError("Say what should change.")
        t.status = "changes_requested"
        _event(db, t, m, "changes_requested", comment)
    else:
        raise ServiceError("Unknown decision.")
    t.updated_at = utcnow()
    db.commit()


def delete(db: Session, org: Organization, m: Membership, t: OrgTask) -> None:
    if in_benchmark(db, org, t):
        raise ServiceError("Published tasks are part of a benchmark and cannot be deleted.", 409)
    if t.author_id != m.user_id and m.role != "owner":
        raise ServiceError("Only the author or an owner can delete a task.", 403)
    db.delete(t)
    db.commit()


# --- publishing ----------------------------------------------------------------------

def next_version(v: str) -> str:
    m = re.match(r"^(.*?)(\d+)$", v)
    return f"{m.group(1)}{int(m.group(2)) + 1}"[:16] if m else f"{v}.1"[:16]


def ready_to_publish(db: Session, org: Organization) -> dict[str, list[OrgTask]]:
    """Approved tasks per target benchmark."""
    out: dict[str, list[OrgTask]] = {}
    for t in db.scalars(select(OrgTask).where(OrgTask.org_id == org.id,
                                              OrgTask.status == "approved")
                        .order_by(OrgTask.bench_slug, OrgTask.item_id)):
        out.setdefault(t.bench_slug, []).append(t)
    return out


def item_of(t: OrgTask) -> dict:
    d = {"id": t.item_id, "group": t.group, "prompt": t.prompt, "answer": list(t.answer),
         "units": list(t.units), "rel_tol": t.rel_tol}
    if t.topic:
        d["topic"] = t.topic
    return d


def publish(db: Session, org: Organization, m: Membership, bench_slug: str) -> tuple[str, int]:
    """Put every approved task for this benchmark into it as one new version.
    Returns (new version, number of tasks)."""
    orgs.require_owner(m)
    tasks = ready_to_publish(db, org).get(bench_slug, [])
    if not tasks:
        raise ServiceError("No approved tasks for that benchmark.")
    for t in tasks:
        if not check(t).ok:
            raise ServiceError(f"{t.item_id}: the answer check no longer passes.")

    row = _bench_row(db, org, bench_slug)
    if row:
        spec = copy.deepcopy(row.spec)
        spec["version"] = next_version(str(spec["version"]))
    else:
        spec = {"slug": bench_slug, "name": bench_slug, "version": "1",
                "description": "Tasks written and reviewed in this team.",
                "groups": [], "items": []}
    for t in tasks:
        if t.group not in spec["groups"]:
            spec["groups"].append(t.group)
        items = [i for i in spec["items"] if i.get("id") != t.item_id]
        spec["items"] = items + [item_of(t)]

    try:
        for t in tasks:
            t.status, t.published_version, t.updated_at = "published", spec["version"], utcnow()
            db.add(TaskEvent(task_id=t.id, user_id=m.user_id, kind="published",
                             revision=t.revision, comment=f"{bench_slug} v{spec['version']}"))
        orgs.upload_benchmark(db, org, m, spec)     # validates and commits everything
    except ServiceError:
        db.rollback()
        raise
    return spec["version"], len(tasks)
