"""Score a set of answers against a benchmark.

An answer is a number or a list of numbers; an item passes only if every
number is within the item's relative tolerance. Missing or malformed answers
count as wrong, so leaving items out can never raise a score.
"""

from __future__ import annotations

import math
from typing import Any

from .benchmarks import Benchmark, Item


def _as_numbers(got: Any) -> list[float] | None:
    if isinstance(got, bool):
        return None
    if isinstance(got, (int, float)):
        got = [got]
    if not isinstance(got, (list, tuple)):
        return None
    out = []
    for g in got:
        if isinstance(g, bool) or not isinstance(g, (int, float)):
            return None
        try:
            g = float(g)
        except OverflowError:       # JSON integers can be arbitrarily long
            return None
        if not math.isfinite(g):
            return None
        out.append(g)
    return out


def check(item: Item, got: Any) -> bool:
    nums = _as_numbers(got)
    if nums is None or len(nums) != len(item.answer):
        return False
    return all(math.isclose(g, e, rel_tol=item.rel_tol, abs_tol=1e-9)
               for g, e in zip(nums, item.answer))


def grade(bench: Benchmark, answers: dict[str, Any]) -> dict:
    results = []
    for item in bench.items:
        got = answers.get(item.id)
        results.append({"id": item.id, "group": item.group,
                        "correct": check(item, got),
                        "answered": item.id in answers,
                        "got": _as_numbers(got)})

    scores: dict[str, float | None] = {}
    for g in bench.groups:
        rows = [r for r in results if r["group"] == g]
        scores[g] = sum(r["correct"] for r in rows) / len(rows) if rows else None
    for d in bench.derived:
        a, b = (scores[d.minus[0]], scores[d.minus[1]])
        scores[d.name] = None if a is None or b is None else a - b

    known = bench.item_map()
    return {
        "overall": sum(r["correct"] for r in results) / len(results),
        "scores": scores,
        "results": results,
        "unknown_ids": sorted(k for k in answers if k not in known),
        "answered": sum(r["answered"] for r in results),
    }
