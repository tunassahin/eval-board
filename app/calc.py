"""A small, safe calculator for checking a task's reference answer.

Authors write the calculation behind their answer as plain assignments:

    E = 207e9            # Pa
    d = 0.033            # m
    I = pi * d**4 / 64
    L = 1.5
    answer = pi**2 * E * I / L**2 / 1000     # kN

The last value of ``answer`` (a number, or a list for multi-part tasks) is
compared with the answer the author typed. Only arithmetic, variables, numbers
and a fixed set of math functions are allowed: no imports, attributes,
indexing, loops or function definitions, so nothing here can touch the server.
Every number is a float, so ``10**10**10`` overflows instead of hanging.
"""

from __future__ import annotations

import ast
import math
import operator

MAX_SOURCE = 4000
MAX_NODES = 2000

FUNCS = {name: getattr(math, name) for name in (
    "sqrt", "exp", "log", "log10", "log2", "sin", "cos", "tan", "asin", "acos", "atan",
    "atan2", "sinh", "cosh", "tanh", "hypot", "radians", "degrees", "floor", "ceil")}
FUNCS |= {"abs": abs, "min": min, "max": max, "cbrt": lambda x: math.copysign(abs(x) ** (1 / 3), x)}
CONSTS = {"pi": math.pi, "e": math.e, "g": 9.80665}

BINOPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
          ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod}
UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


class CalcError(ValueError):
    pass


def _line(node: ast.AST) -> str:
    return f"line {getattr(node, 'lineno', '?')}"


def _eval(node: ast.AST, env: dict[str, float]):
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise CalcError(f"{_line(node)}: only numbers are allowed")
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id in env:
            return env[node.id]
        if node.id in CONSTS:
            return CONSTS[node.id]
        raise CalcError(f"{_line(node)}: '{node.id}' is not defined yet")
    if isinstance(node, ast.BinOp) and type(node.op) in BINOPS:
        a, b = _eval(node.left, env), _eval(node.right, env)
        if isinstance(a, list) or isinstance(b, list):
            raise CalcError(f"{_line(node)}: lists are only allowed as the answer")
        v = BINOPS[type(node.op)](a, b)
        if isinstance(v, complex):      # e.g. (-8) ** (1/3); use cbrt() instead
            raise CalcError(f"{_line(node)}: result is not a real number")
        return v
    if isinstance(node, ast.UnaryOp) and type(node.op) in UNARY:
        v = _eval(node.operand, env)
        if isinstance(v, list):
            raise CalcError(f"{_line(node)}: lists are only allowed as the answer")
        return UNARY[type(node.op)](v)
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in FUNCS or node.keywords:
            allowed = ", ".join(sorted(FUNCS))
            raise CalcError(f"{_line(node)}: only these functions are allowed: {allowed}")
        args = [_eval(a, env) for a in node.args]
        if any(isinstance(a, list) for a in args):
            raise CalcError(f"{_line(node)}: lists are only allowed as the answer")
        return float(FUNCS[node.func.id](*args))
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_eval(el, env) for el in node.elts]
    raise CalcError(f"{_line(node)}: {type(node).__name__} is not allowed here")


def run(source: str) -> list[float]:
    """Run the calculation and return ``answer`` as a list of floats."""
    if len(source) > MAX_SOURCE:
        raise CalcError(f"Calculation is longer than {MAX_SOURCE} characters.")
    try:
        tree = ast.parse(source, mode="exec")
    except SyntaxError as e:
        raise CalcError(f"line {e.lineno}: syntax error") from None
    except (RecursionError, MemoryError, ValueError):
        raise CalcError("Calculation is nested too deeply.") from None
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise CalcError("Calculation is too long.")

    env: dict[str, float | list] = {}
    for stmt in tree.body:
        if not (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)):
            raise CalcError(f"{_line(stmt)}: write each line as  name = expression")
        name = stmt.targets[0].id
        if name in FUNCS or name in CONSTS:
            raise CalcError(f"{_line(stmt)}: '{name}' is a built-in name")
        try:
            env[name] = _eval(stmt.value, env)
        except CalcError:
            raise
        except RecursionError:
            raise CalcError(f"{_line(stmt)}: nested too deeply") from None
        except (ArithmeticError, ValueError, TypeError) as e:
            raise CalcError(f"{_line(stmt)}: {e}") from None
        if isinstance(env[name], list) and name != "answer":
            raise CalcError(f"{_line(stmt)}: lists are only allowed as the answer")

    if "answer" not in env:
        raise CalcError("Set the result with a line  answer = ...")
    ans = env["answer"]
    out = ans if isinstance(ans, list) else [ans]
    if not out or not all(isinstance(v, float) and math.isfinite(v) for v in out):
        raise CalcError("answer must be a finite number or a list of finite numbers")
    return out
