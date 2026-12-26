import json

import pytest

from app.benchmarks import BenchmarkError, load, load_all
from conftest import BENCH_DIR


def test_all_benchmarks_load():
    assert "engineering-mech-v1" in load_all(BENCH_DIR)


def test_every_perturbed_item_has_an_original_twin(bench):
    ids = {i.id for i in bench.items}
    perturbed = [i for i in bench.items if i.group == "perturbed"]
    assert perturbed
    for i in perturbed:
        assert i.id.removesuffix("-perturbed") in ids
        twin = bench.item_map()[i.id.removesuffix("-perturbed")]
        assert twin.prompt == i.prompt            # same text: only the image differs
        assert all(abs(a - b) > 0.1 * abs(b) for a, b in zip(i.answer, twin.answer))


def test_public_view_never_contains_answers(bench):
    for i in bench.items:
        pub = bench.public_item(i)
        assert "answer" not in pub
        for a in i.answer:
            assert f"{a:g}" not in json.dumps(pub)


def test_bad_spec_is_rejected(tmp_path, bench):
    spec = json.loads((bench.folder / "benchmark.json").read_text())
    spec["items"] = [i for i in spec["items"] if "image" not in i]
    spec["items"].append(dict(spec["items"][0]))      # duplicate id
    (tmp_path / "benchmark.json").write_text(json.dumps(spec))
    with pytest.raises(BenchmarkError, match="duplicate"):
        load(tmp_path)
    spec["items"].pop()
    spec["items"].append(dict(spec["items"][0], id="new", image="images/missing.png"))
    (tmp_path / "benchmark.json").write_text(json.dumps(spec))
    with pytest.raises(BenchmarkError, match="missing image"):
        load(tmp_path)


def test_the_baselines_follow_a_new_version_of_the_benchmark(tmp_path, monkeypatch):
    """Scores of an older version are not ranked, so the demo needs its two rows again."""
    import shutil

    from sqlalchemy import func, select

    from app import seed
    from app.db import Database
    from app.models import Submission

    shutil.copytree(BENCH_DIR, tmp_path / "b")
    spec = tmp_path / "b" / "engineering-mech-v1" / "benchmark.json"
    monkeypatch.setenv("BENCHMARKS_DIR", str(tmp_path / "b"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/seed.db")
    monkeypatch.setenv("SECRET_KEY", "x")
    seed.main()
    seed.main()                                    # a restart adds nothing
    spec.write_text(spec.read_text().replace('"version": "1.1"', '"version": "1.2"'))
    seed.main()
    with Database(f"sqlite:///{tmp_path}/seed.db").sessions() as s:
        n = dict(s.execute(select(Submission.benchmark_version, func.count()).where(Submission.benchmark_slug == "engineering-mech-v1").group_by(Submission.benchmark_version)).all())
        assert n == {"1.1": 2, "1.2": 2}
        assert max(s.scalars(select(Submission.overall)).all()) == 1.0
