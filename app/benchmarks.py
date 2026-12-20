"""Benchmarks are folders with a benchmark.json; they are loaded at startup.

Item answers stay on the server: everything sent to clients goes through
`public_item`, which drops them. For a held-out test set, keep its folder
out of the repository and point BENCHMARKS_DIR at it.
"""

from __future__ import annotations

import json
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
    folder: Path = field(compare=False)

    def item_map(self) -> dict[str, Item]:
        return {i.id: i for i in self.items}

    def public_item(self, item: Item) -> dict:
        d = {"id": item.id, "group": item.group, "topic": item.topic,
             "prompt": item.prompt, "units": list(item.units),
             "n_answers": len(item.answer)}
        if item.image:
            d["image_url"] = f"/b/{self.slug}/{item.image}"
        return d


class BenchmarkError(ValueError):
    pass


def load(folder: Path) -> Benchmark:
    spec = json.loads((folder / "benchmark.json").read_text())
    slug = spec["slug"]
    if not SLUG.match(slug):
        raise BenchmarkError(f"bad slug {slug!r}")
    items, seen = [], set()
    groups = tuple(spec["groups"])
    for raw in spec["items"]:
        if raw["id"] in seen:
            raise BenchmarkError(f"{slug}: duplicate item id {raw['id']}")
        seen.add(raw["id"])
        if raw["group"] not in groups:
            raise BenchmarkError(f"{slug}: item {raw['id']} has unknown group {raw['group']}")
        answer = tuple(float(a) for a in raw["answer"])
        units = tuple(raw.get("units", [""] * len(answer)))
        if len(units) != len(answer):
            raise BenchmarkError(f"{slug}: item {raw['id']} units/answer length mismatch")
        image = raw.get("image")
        if image and not (folder / image).is_file():
            raise BenchmarkError(f"{slug}: missing image {image}")
        items.append(Item(raw["id"], raw["group"], raw["prompt"], answer,
                          float(raw.get("rel_tol", 0.01)), units, raw.get("topic", ""), image))
    derived = tuple(Derived(d["name"], tuple(d["minus"]), d.get("help", ""))
                    for d in spec.get("derived", []))
    for d in derived:
        if not set(d.minus) <= set(groups):
            raise BenchmarkError(f"{slug}: derived metric {d.name} uses unknown groups")
    return Benchmark(slug, spec["name"], spec["version"], spec.get("description", ""),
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
