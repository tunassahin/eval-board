"""Build benchmarks/engineering-mech-v1 from a checkout of engineering-ai-evals.

    git clone https://github.com/tunassahin/engineering-ai-evals /tmp/eae
    python scripts/import_engineering_ai_evals.py /tmp/eae

Reference answers are computed by that repository's own code, so this file
only converts them into Eval Board's benchmark format and copies the images.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "benchmarks" / "engineering-mech-v1"


def main(src: str) -> None:
    src_path = Path(src).resolve()
    sys.path.insert(0, str(src_path))
    from evals import grade, text_tasks, vision_tasks  # noqa: E402

    commit = subprocess.run(["git", "-C", str(src_path), "rev-parse", "--short", "HEAD"],
                            capture_output=True, text=True).stdout.strip() or "unknown"

    items = [{
        "id": t.id,
        "group": "text",
        "topic": t.topic,
        "prompt": t.prompt,
        "units": [t.unit],
        "answer": [round(t.answer, 6)],
        "rel_tol": t.rel_tol,
    } for t in text_tasks.TASKS]

    images = OUT / "images"
    images.mkdir(parents=True, exist_ok=True)
    for t in vision_tasks.build():
        name = Path(t.image).name
        shutil.copyfile(src_path / t.image, images / name)
        items.append({
            "id": t.id,
            "group": t.variant,            # "original" or "perturbed"
            "topic": "beam statics (image)",
            "prompt": vision_tasks.PROMPT,
            "image": f"images/{name}",
            "units": ["kN", "kN*m"],
            "answer": [round(a, 6) for a in t.answers],
            "rel_tol": grade.VISION_REL_TOL,
        })

    spec = {
        "slug": "engineering-mech-v1",
        "name": "Engineering Mechanics v1",
        "version": "1.1",         # 1.1: bolt, shaft and vessel tasks changed, see engineering-ai-evals
        "description": (
            "Mechanical engineering problems with answers computed from first "
            "principles: 5 text tasks (bolted joints, shafts, heat transfer, pressure "
            "vessels, vibrations) and 12 beam sketches where the values appear only "
            "in the image. Every original sketch has a perturbed twin, so a model "
            "that does not read the figure shows up as a perturbation gap."
        ),
        "source": f"https://github.com/tunassahin/engineering-ai-evals (commit {commit})",
        "public_answers": True,
        "groups": ["text", "original", "perturbed"],
        "derived": [{
            "name": "perturbation_gap",
            "minus": ["original", "perturbed"],
            "help": "accuracy on original sketches minus accuracy on their perturbed twins",
        }],
        "items": items,
    }
    (OUT / "benchmark.json").write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {len(items)} items to {OUT / 'benchmark.json'}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
