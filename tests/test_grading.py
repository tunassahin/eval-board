import math

from app import grading
from scripts.baselines import image_blind, reference


def test_reference_answers_score_100(bench):
    r = grading.grade(bench, reference(bench))
    assert r["overall"] == 1.0
    assert r["scores"]["perturbation_gap"] == 0.0


def test_image_blind_baseline_shows_full_gap(bench):
    s = grading.grade(bench, image_blind(bench))["scores"]
    assert s["original"] == 1.0 and s["perturbed"] == 0.0
    assert s["perturbation_gap"] == 1.0


def test_empty_submission_scores_zero(bench):
    r = grading.grade(bench, {})
    assert r["overall"] == 0.0 and r["answered"] == 0


def test_tolerance_edges(bench):
    item = bench.item_map()["bolt-torque-m12"]
    a = item.answer[0]
    assert grading.check(item, a * (1 + 0.99 * item.rel_tol))
    assert not grading.check(item, a * (1 + 1.05 * item.rel_tol))
    assert grading.check(item, [a])          # list of one is the same as a scalar


def test_malformed_answers_are_wrong_not_errors(bench):
    item = bench.item_map()["beam-01"]
    good = list(item.answer)
    for bad in (None, "9.17", True, [True, 1.0], good[:1], good + [1.0],
                [math.nan, good[1]], [math.inf, good[1]], {"a": 1}):
        assert not grading.check(item, bad), bad
    assert grading.check(item, good)


def test_unknown_ids_are_reported_not_scored(bench):
    r = grading.grade(bench, {"not-a-task": 1.0})
    assert r["unknown_ids"] == ["not-a-task"] and r["overall"] == 0.0
