"""Benchmarks are folders with a benchmark.json; they are loaded at startup.

Item answers stay on the server: everything sent to clients goes through
`public_item`, which drops them. For a held-out test set, keep its folder
out of the repository and point BENCHMARKS_DIR at it.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")


@dataclass(frozen=True)
class Item:
    id: str
    group: str
    prompt: str
    answer: tuple[float, ...]
    rel_tol: float
    units: tuple[str, ...]
    topic: str = ""
    image: str | None = None


@dataclass(frozen=True)
class Derived:
    name: str
    minus: tuple[str, str]
    help: str = ""


@dataclass(frozen=True)
class Benchmark:
    slug: str
    name: str
    version: str
    description: str
    source: str
    public_answers: bool
    groups: tuple[str, ...]
    derived: tuple[Derived, ...]
    items: tuple[Item, ...]
    folder: Path | None = field(compare=False)
    org: str | None = None          # organization slug for uploaded, team-only benchmarks
    local_slug: str = ""             # slug inside the organization

    def item_map(self) -> dict[str, Item]:
        return {i.id: i for i in self.items}

    def public_item(self, item: Item) -> dict:
        d = {"id": item.id, "group": item.group, "topic": item.topic,
             "prompt": item.prompt, "units": list(item.units),
             "n_answers": len(item.answer)}
        if item.image:
            d["image_url"] = f"/b/{self.slug}/{item.image}"
        return d

    @property
    def private(self) -> bool:
        return self.org is not None


class BenchmarkError(ValueError):
    pass


def load(folder: Path) -> Benchmark:
    spec = json.loads((folder / "benchmark.json").read_text())
    if not SLUG.match(str(spec.get("slug", ""))):
        raise BenchmarkError(f"bad slug {spec.get('slug')!r}")
    return parse(spec, folder)


def parse(spec: dict, folder: Path | None, slug: str | None = None) -> Benchmark:
    """Validate a benchmark.json document. `folder` is None for benchmarks kept in
    the database (organization uploads), which cannot reference images."""
    try:
        return _parse(spec, folder, slug or spec["slug"])
    except BenchmarkError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as e:
        raise BenchmarkError(f"malformed benchmark.json ({type(e).__name__}: {e})") from None


def _parse(spec: dict, folder: Path | None, slug: str) -> Benchmark:
    items, seen = [], set()
    groups = tuple(spec["groups"])
    for raw in spec["items"]:
        if raw["id"] in seen:
            raise BenchmarkError(f"{slug}: duplicate item id {raw['id']}")
        seen.add(raw["id"])
        if raw["group"] not in groups:
            raise BenchmarkError(f"{slug}: item {raw['id']} has unknown group {raw['group']}")
        if not isinstance(raw["id"], str) or not raw["id"] or len(raw["id"]) > 64:
            raise BenchmarkError(f"{slug}: item ids must be strings of 1–64 characters")
        if not isinstance(raw["answer"], list) or not raw["answer"]:
            raise BenchmarkError(f"{slug}: item {raw['id']} needs a non-empty answer list")
        if any(isinstance(a, bool) for a in raw["answer"]):
            raise BenchmarkError(f"{slug}: item {raw['id']}: answers must be numbers")
        answer = tuple(float(a) for a in raw["answer"])
        if not all(math.isfinite(a) for a in answer):
            raise BenchmarkError(f"{slug}: item {raw['id']}: answers must be finite numbers")
        rel_tol = float(raw.get("rel_tol", 0.01))
        if not 0 <= rel_tol <= 1:           # also False for NaN
            raise BenchmarkError(f"{slug}: item {raw['id']}: rel_tol must be between 0 and 1")
        if not isinstance(raw["prompt"], str):
            raise BenchmarkError(f"{slug}: item {raw['id']}: the prompt must be text")
        units = tuple(raw.get("units", [""] * len(answer)))
        if len(units) != len(answer):
            raise BenchmarkError(f"{slug}: item {raw['id']} units/answer length mismatch")
        image = raw.get("image")
        if image and folder is None:
            raise BenchmarkError(f"{slug}: item {raw['id']} has an image; uploaded "
                                 "benchmarks are text-only for now")
        if image and not (folder / image).is_file():
            raise BenchmarkError(f"{slug}: missing image {image}")
        items.append(Item(raw["id"], raw["group"], raw["prompt"], answer,
                          rel_tol, units, raw.get("topic", ""), image))
    derived = tuple(Derived(d["name"], tuple(d["minus"]), d.get("help", ""))
                    for d in spec.get("derived", []))
    for d in derived:
        if len(d.minus) != 2 or not set(d.minus) <= set(groups):
            raise BenchmarkError(f"{slug}: derived metric {d.name} needs two of the groups in \"minus\"")
    return Benchmark(slug, str(spec["name"])[:120], str(spec["version"])[:16], spec.get("description", ""),
                     spec.get("source", ""), bool(spec.get("public_answers", False)),
                     groups, derived, tuple(items), folder)


def load_all(root: Path) -> dict[str, Benchmark]:
    out = {}
    for spec in sorted(root.glob("*/benchmark.json")):
        b = load(spec.parent)
        if b.slug in out:
            raise BenchmarkError(f"duplicate benchmark slug {b.slug}")
        out[b.slug] = b
    return out
