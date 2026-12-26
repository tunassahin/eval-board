"""Build benchmarks/sketchbench-hard, with the recorded runs of real models, from a checkout of engineering-ai-evals.

    git clone https://github.com/tunassahin/engineering-ai-evals /tmp/eae
    python scripts/import_sketchbench_hard.py /tmp/eae            # needs matplotlib

Drawings, prompts and reference answers come from that repository's own code. A
run is only taken over if the model answered all 160 drawings. Its answers are
the numbers it gave, with one exception: an accepted answer that was read by
hand and judged wrong there is left out, so that the score here is the one that
is published there. The note on each run says how many.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "benchmarks" / "sketchbench-hard"
N, SEED = 40, 2028


def main(src: str) -> None:
    src_path = Path(src).resolve()
    sys.path.insert(0, str(src_path))
    from evals import hard, vision_tasks

    commit = subprocess.run(["git", "-C", str(src_path), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip() or "unknown"
    items = []
    for t in hard.build_hard(N, SEED):
        hard.render(t, OUT / "images")
        items.append({"id": t.id, "group": t.variant, "topic": hard.SAYS[t.variant], "prompt": vision_tasks.PROMPT, "image": f"images/{t.id}.png",
                      "units": ["kN", "kN*m"], "answer": [round(a, 6) for a in t.answers], "rel_tol": hard.REL_TOL})
    spec = {
        "slug": "sketchbench-hard", "name": "SketchBench hard", "version": hard.VERSION,
        "description": "160 beam drawings built around four ways to misread a figure: six loads with many short steps (crowded), almost symmetrical loads "
                       "(almost), dimensions taken from both ends (baselines) and one dimension without a number (missing). The numbers are only in the "
                       "drawing. Six real models have been through it, with every reply published in the source repository.",
        "source": f"https://github.com/tunassahin/engineering-ai-evals (commit {commit})",
        "public_answers": True, "groups": list(hard.KINDS), "derived": [], "items": items,
    }
    (OUT / "benchmark.json").write_text(json.dumps(spec, indent=1, ensure_ascii=False) + "\n")

    runs = OUT / "runs"
    runs.mkdir(exist_ok=True)
    for old in runs.glob("*.json"):
        old.unlink()
    for folder in sorted((src_path / "results").glob("*-hard")):
        r = hard.HardRun(folder)
        if not r.complete or r.meta.get("provider") != "kaggle":
            continue
        by_hand = [i for i, v in r.reviews.items() if not v["right"]]
        answers = {i: r.rows[i]["parsed"] for i in sorted(r.rows) if r.rows[i]["parsed"] is not None and i not in by_hand}
        note = f"Recorded on Kaggle on {r.meta['finished'][:10]}, one run with the default settings. Every reply: engineering-ai-evals, results/{folder.name}."
        if by_hand:
            note += (f" {len(by_hand)} answer{'s' if len(by_hand) > 1 else ''} inside the tolerance {'were' if len(by_hand) > 1 else 'was'} read by hand and judged wrong; "
                     f"{'they are' if len(by_hand) > 1 else 'it is'} entered here as missing.")
        name = r.name.split("@")[0]
        (runs / f"{name.replace('/', '_')}.json").write_text(json.dumps({"model": name, "notes": note, "right": sum(r.right.values()), "answers": answers}, indent=1) + "\n")
        print(f"{name}: {sum(r.right.values())} of {len(r.tasks)}")
    print(f"wrote {len(items)} items to {OUT}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
