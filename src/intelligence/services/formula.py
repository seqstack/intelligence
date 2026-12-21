"""Formulas typed by the owner or written by Claude, read without evaluating anything as code.

The same language the lesson plots use (web/src/formula.ts): numbers, one variable, pi and e, + - * / ^, parentheses,
the functions below, and implicit multiplication ("2x", "3sin(x)", "x(x+1)"). "**" is read as ^, "π" as pi, "√" as
sqrt, "²" and "³" as powers, "·" and "×" as *.

Quizzes use it to mark number and formula answers: a number answer may be an expression ("pi/2", "1/3"); a formula
answer counts when it gives the same values as the right answer, wherever the right answer is defined.
"""

from __future__ import annotations

import math
import re
from typing import Callable

Fn = Callable[[float], float]


class FormulaError(ValueError):
    pass


def _safe(f: Callable[..., float]) -> Callable[..., float]:
    def g(*a: float) -> float:
        try:
            v = f(*a)
            return float(v) if isinstance(v, (int, float)) else math.nan
        except (ValueError, OverflowError, ZeroDivisionError, TypeError):
            return math.nan
    return g


FUNCS: dict[str, Callable[[float], float]] = {k: _safe(v) for k, v in {
    "sin": math.sin, "cos": math.cos, "tan": math.tan, "asin": math.asin, "acos": math.acos, "atan": math.atan,
    "sinh": math.sinh, "cosh": math.cosh, "tanh": math.tanh, "exp": math.exp, "ln": math.log, "log": math.log,
    "log10": math.log10, "sqrt": math.sqrt, "abs": abs, "floor": math.floor, "ceil": math.ceil,
    "sign": lambda v: math.copysign(1.0, v) if v else 0.0}.items()}
CONSTS = {"pi": math.pi, "e": math.e}
_pow = _safe(lambda a, b: a ** b if not (a < 0 and b != int(b)) else math.nan)
_div = _safe(lambda a, b: a / b)


def normalise(formula: str) -> str:
    s = re.sub(r"\s+", "", formula or "")
    for a, b in (("**", "^"), ("π", "pi"), ("√", "sqrt"), ("²", "^2"), ("³", "^3"), ("·", "*"), ("×", "*"),
                 ("÷", "/"), ("−", "-"), ("–", "-")):
        s = s.replace(a, b)
    return s


def compile_formula(formula: str, var: str | None = "x") -> Fn:
    """The formula as a function of ``var`` (None: a constant expression). Raises FormulaError if it can't be read."""
    s = normalise(formula)
    if not s:
        raise FormulaError("there is nothing to read")
    if len(s) > 300:
        raise FormulaError("that is too long")
    i = 0

    def fail() -> None:
        raise FormulaError(f"can't read “{formula.strip()}” at character {i + 1}")

    def starts_atom() -> bool:
        return i < len(s) and bool(re.match(r"[0-9.a-zA-Z(]", s[i]))

    def expr(depth: int = 0) -> Fn:
        nonlocal i
        if depth > 40:
            fail()
        f = term(depth)
        while i < len(s) and s[i] in "+-":
            op = s[i]
            i += 1
            a, b = f, term(depth)
            f = (lambda a, b: lambda x: a(x) + b(x))(a, b) if op == "+" else (lambda a, b: lambda x: a(x) - b(x))(a, b)
        return f

    def term(depth: int) -> Fn:
        nonlocal i
        f = unary(depth)
        while True:
            if i < len(s) and s[i] in "*/":
                op = s[i]
                i += 1
                a, b = f, unary(depth)
                f = ((lambda a, b: lambda x: a(x) * b(x))(a, b) if op == "*"
                     else (lambda a, b: lambda x: _div(a(x), b(x)))(a, b))
            elif starts_atom():
                a, b = f, power(depth)
                f = (lambda a, b: lambda x: a(x) * b(x))(a, b)
            else:
                return f

    def unary(depth: int) -> Fn:
        nonlocal i
        if i < len(s) and s[i] == "-":
            i += 1
            a = unary(depth)
            return lambda x: -a(x)
        if i < len(s) and s[i] == "+":
            i += 1
            return unary(depth)
        return power(depth)

    def power(depth: int) -> Fn:
        nonlocal i
        a = atom(depth)
        if i >= len(s) or s[i] != "^":
            return a
        i += 1
        b = unary(depth)
        return lambda x: _pow(a(x), b(x))

    def atom(depth: int) -> Fn:
        nonlocal i
        m = re.match(r"\d+\.?\d*|\.\d+", s[i:])
        if m:
            i += len(m.group(0))
            v = float(m.group(0))
            return lambda x: v
        if i < len(s) and s[i] == "(":
            i += 1
            a = expr(depth + 1)
            if i >= len(s) or s[i] != ")":
                fail()
            i += 1
            return a
        m = re.match(r"[a-zA-Z][a-zA-Z0-9]*", s[i:])
        if not m:
            fail()
        w = m.group(0).lower()
        # The longest known name the identifier starts with: "sinx" is sin(x).
        fns = sorted((k for k in FUNCS if w.startswith(k)), key=len, reverse=True)
        if fns and (s[i + len(fns[0]):i + len(fns[0]) + 1] == "(" or len(w) > len(fns[0])):
            i += len(fns[0])
            g = FUNCS[fns[0]]
            arg = atom(depth + 1) if i < len(s) and s[i] == "(" else power(depth + 1)
            return lambda x: g(arg(x))
        if var and w.startswith(var):
            i += len(var)
            return lambda x: x
        cs = sorted((k for k in CONSTS if w.startswith(k)), key=len, reverse=True)
        if cs:
            i += len(cs[0])
            v = CONSTS[cs[0]]
            return lambda x: v
        fail()
        raise AssertionError  # unreachable

    f = expr()
    if i != len(s):
        fail()
    return f


def answer_part(typed: str) -> str:
    """The formula in a typed answer: what follows the last "=", so "f'(x) = 2x" and "y = 3" read as "2x" and "3"."""
    return typed.rsplit("=", 1)[-1].strip() if "=" in typed else typed.strip()


def value(formula: str) -> float:
    """A constant expression's value ("pi/2", "1/3", "0.5")."""
    v = compile_formula(formula, None)(0.0)
    if not math.isfinite(v):
        raise FormulaError(f"“{formula.strip()}” has no value")
    return v


SAMPLES = (-2.7, -1.6, -0.9, -0.35, 0.3, 0.55, 0.85, 1.2, 1.7, 2.35, 3.1, 4.4)


def _close(a: float, b: float, rel: float = 1e-6) -> bool:
    return abs(a - b) <= max(1e-9, rel * max(abs(a), abs(b)))


def points(formula: str, var: str = "x") -> list[tuple[float, float]]:
    """Where a formula is defined among the sample points, and its values there."""
    f = compile_formula(formula, var)
    return [(x, y) for x in SAMPLES if math.isfinite(y := f(x)) and abs(y) < 1e12]


def strip_constant(formula: str) -> str:
    """An answer to an integral may end with "+ C": the constant is checked for, not read."""
    return re.sub(r"\+\s*c\s*$", "", formula.strip(), flags=re.I)


def same(answer: str, key: str, var: str = "x", plus_c: bool = False) -> bool:
    """Whether ``answer`` is the same function as ``key``: the same values wherever ``key`` is defined (up to a
    constant, for an integral)."""
    ref = points(key, var)
    if len(ref) < 3:
        raise FormulaError("the right answer can't be checked at enough points")
    f = compile_formula(strip_constant(answer) if plus_c else answer, var)
    got = [(f(x), y) for x, y in ref]
    if any(not math.isfinite(a) for a, _ in got):
        return False
    if plus_c:
        shift = got[0][0] - got[0][1]
        return all(_close(a - shift, y) for a, y in got)
    return all(_close(a, y) for a, y in got)
