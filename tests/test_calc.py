"""The answer-check calculator: right results, and nothing but arithmetic."""

import math

import pytest

from app.calc import CalcError, run


def test_euler_column():
    src = """
E = 207e9          # Pa
d = 0.033
I = pi * d**4 / 64
L = 1.5
answer = pi**2 * E * I / L**2 / 1000   # kN
"""
    (p,) = run(src)
    assert p == pytest.approx(52.87, rel=1e-3)


def test_list_answer_and_functions():
    got = run("a = sqrt(16)\nb = cbrt(-27)\nanswer = [a, b, degrees(atan2(1, 1)), max(2, 5)]")
    assert got == [4.0, -3.0, pytest.approx(45.0), 5.0]


@pytest.mark.parametrize("src, msg", [
    ("import os\nanswer = 1", "name = expression"),
    ("answer = ().__class__", "not allowed"),
    ("x = 'abc'\nanswer = 1", "only numbers"),
    ("answer = open('/etc/passwd')", "only these functions"),
    ("answer = (lambda: 1)()", "only these functions"),
    ("x = [1, 2]\nanswer = x[0]", "lists are only allowed"),
    ("answer = sqrt(x=4)", "only these functions"),
    ("answer = y + 1", "not defined"),
    ("x = 2", "answer = ..."),
    ("pi = 3\nanswer = pi", "built-in name"),
    ("answer = (-8) ** (1/3)", "not a real number"),
    ("answer = 10 ** 10 ** 10", "line 1"),
    ("answer = 1 / 0", "line 1"),
    ("answer = sqrt(-1)", "line 1"),
    ("answer = [", "syntax error"),
    ("answer = True", "only numbers"),
    ("a = b = 1\nanswer = a", "name = expression"),
    ("answer = []", "finite number"),
])
def test_rejected(src, msg):
    with pytest.raises(CalcError, match=msg.replace("(", r"\(").replace(".", r"\.")):
        run(src)


def test_size_limits():
    with pytest.raises(CalcError, match="longer than"):
        run("answer = 1\n" + "#" * 5000)
    with pytest.raises(CalcError, match="too long"):
        run("answer = " + "+".join(["1"] * 1500))


def test_infinity_is_not_an_answer():
    with pytest.raises(CalcError):
        run("answer = 1e308 * 10")
    assert math.isfinite(run("answer = 1e308")[0])
