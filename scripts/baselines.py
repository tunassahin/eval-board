"""Write answer files for two synthetic baselines (no model involved).

    python scripts/baselines.py out/

* reference.json   – the reference answers themselves (sanity check: 100 %)
* image-blind.json – answers every perturbed sketch as if it were its
                     original twin: what a model that ignores the figure and
                     anchors on a familiar version of the problem would do.

They exist to show what the grader reports at the two extremes; they are
labelled as baselines wherever they appear.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.benchmarks import load  # noqa: E402

BENCH = Path(__file__).resolve().parent.parent / "benchmarks" / "engineering-mech-v1"


def reference(bench) -> dict:
    return {i.id: list(i.answer) for i in bench.items}


def image_blind(bench) -> dict:
    ans = reference(bench)
    for i in bench.items:
        if i.group == "perturbed":
            ans[i.id] = ans[i.id.removesuffix("-perturbed")]
    return ans


def main(out: str) -> None:
    bench = load(BENCH)
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, fn in (("reference", reference), ("image-blind", image_blind)):
        (out_dir / f"{name}.json").write_text(json.dumps(fn(bench), indent=1) + "\n")
        print(f"wrote {out_dir / name}.json")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "baselines")
