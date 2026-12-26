"""A small, safe formula language for company-defined pay rules.

Companies write expressions such as::

    basic * 0.20
    daily_rate * attendance_credits
    if(days_worked >= min_days, monthly_salary, monthly_salary / divisor * days_worked)
    progressive(taxable_income, paye_bands)

The language is parsed into a tree and evaluated by this module. It never calls Python
``eval`` and cannot reach attributes, imports, files or the network. All arithmetic is exact
``Decimal``.

Grammar (lowest to highest precedence)::

    expr    := or
    or      := and ("or" and)*
    and     := not ("and" not)*
    not     := "not" not | compare
    compare := sum (("==" | "!=" | "<" | "<=" | ">" | ">=") sum)?
    sum     := term (("+" | "-") term)*
    term    := unary (("*" | "/" | "%") unary)*
    unary   := ("-" | "+") unary | power
    power   := atom ("^" unary)?
    atom    := NUMBER | NAME | NAME "(" args ")" | "(" expr ")" | "true" | "false"
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

MAX_LENGTH = 2000
MAX_DEPTH = 60
MAX_EXPONENT = 12


class FormulaError(Exception):
    """A formula could not be parsed or evaluated. ``position`` is a 0-based offset."""

    def __init__(self, message: str, position: int | None = None) -> None:
        super().__init__(message if position is None else f"{message} (at position {position})")
        self.message = message
        self.position = position


# --------------------------------------------------------------------------- tokens

_TOKEN = re.compile(
    r"\s*(?:(?P<num>\d+(?:\.\d+)?)|(?P<name>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)"
    r"|(?P<op>==|!=|<=|>=|[-+*/%^()<>,]))"
)
KEYWORDS = {"and", "or", "not", "true", "false"}


@dataclass(frozen=True)
class Token:
    kind: str  # num | name | op | end
    text: str
    pos: int


def tokenize(source: str) -> list[Token]:
    if len(source) > MAX_LENGTH:
        raise FormulaError(f"Formula is longer than {MAX_LENGTH} characters")
    tokens, pos = [], 0
    while pos < len(source):
        if source[pos:].strip() == "":
            break
        m = _TOKEN.match(source, pos)
        if not m or m.end() == pos:
            bad = len(source[pos:]) - len(source[pos:].lstrip()) + pos
            raise FormulaError(f"Unexpected character {source[bad]!r}", bad)
        kind = m.lastgroup or "op"
        start = m.start(kind)
        tokens.append(Token(kind, m.group(kind), start))
        pos = m.end()
    tokens.append(Token("end", "", len(source)))
    return tokens


# --------------------------------------------------------------------------- tree


@dataclass(frozen=True)
class Num:
    value: Decimal


@dataclass(frozen=True)
class Bool:
    value: bool


@dataclass(frozen=True)
class Var:
    name: str
    pos: int


@dataclass(frozen=True)
class Unary:
    op: str
    operand: Any
    pos: int


@dataclass(frozen=True)
class Binary:
    op: str
    left: Any
    right: Any
    pos: int


@dataclass(frozen=True)
class Call:
    name: str
    args: tuple[Any, ...]
    pos: int


class _Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.i = 0
        self.depth = 0

    @property
    def tok(self) -> Token:
        return self.tokens[self.i]

    def advance(self) -> Token:
        t = self.tokens[self.i]
        self.i += 1
        return t

    def accept(self, text: str) -> bool:
        if self.tok.text == text and self.tok.kind in ("op", "name"):
            self.advance()
            return True
        return False

    def expect(self, text: str) -> None:
        if not self.accept(text):
            found = self.tok.text or "end of formula"
            raise FormulaError(f"Expected {text!r} but found {found!r}", self.tok.pos)

    def _enter(self) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise FormulaError("Formula is nested too deeply", self.tok.pos)

    def parse(self) -> Any:
        node = self.or_()
        if self.tok.kind != "end":
            raise FormulaError(f"Unexpected {self.tok.text!r}", self.tok.pos)
        return node

    def or_(self) -> Any:
        node = self.and_()
        while self.tok.text == "or":
            pos = self.advance().pos
            node = Binary("or", node, self.and_(), pos)
        return node

    def and_(self) -> Any:
        node = self.not_()
        while self.tok.text == "and":
            pos = self.advance().pos
            node = Binary("and", node, self.not_(), pos)
        return node

    def not_(self) -> Any:
        if self.tok.text == "not":
            pos = self.advance().pos
            self._enter()
            node = Unary("not", self.not_(), pos)
            self.depth -= 1
            return node
        return self.compare()

    def compare(self) -> Any:
        node = self.sum_()
        if self.tok.kind == "op" and self.tok.text in ("==", "!=", "<", "<=", ">", ">="):
            t = self.advance()
            node = Binary(t.text, node, self.sum_(), t.pos)
            if self.tok.kind == "op" and self.tok.text in ("==", "!=", "<", "<=", ">", ">="):
                raise FormulaError("Chained comparisons are not allowed; use 'and'", self.tok.pos)
        return node

    def sum_(self) -> Any:
        node = self.term()
        while self.tok.kind == "op" and self.tok.text in ("+", "-"):
            t = self.advance()
            node = Binary(t.text, node, self.term(), t.pos)
        return node

    def term(self) -> Any:
        node = self.unary()
        while self.tok.kind == "op" and self.tok.text in ("*", "/", "%"):
            t = self.advance()
            node = Binary(t.text, node, self.unary(), t.pos)
        return node

    def unary(self) -> Any:
        if self.tok.kind == "op" and self.tok.text in ("-", "+"):
            t = self.advance()
            self._enter()
            node = Unary(t.text, self.unary(), t.pos)
            self.depth -= 1
            return node
        return self.power()

    def power(self) -> Any:
        node = self.atom()
        if self.tok.kind == "op" and self.tok.text == "^":
            t = self.advance()
            node = Binary("^", node, self.unary(), t.pos)
        return node

    def atom(self) -> Any:
        t = self.tok
        if t.kind == "num":
            self.advance()
            return Num(Decimal(t.text))
        if t.kind == "name":
            self.advance()
            if t.text == "true":
                return Bool(True)
            if t.text == "false":
                return Bool(False)
            if t.text in KEYWORDS:
                raise FormulaError(f"Unexpected {t.text!r}", t.pos)
            if self.tok.text == "(" and self.tok.kind == "op":
                self.advance()
                self._enter()
                args = []
                if not self.accept(")"):
                    args.append(self.or_())
                    while self.accept(","):
                        args.append(self.or_())
                    self.expect(")")
                self.depth -= 1
                if t.text not in FUNCTIONS:
                    raise FormulaError(f"Unknown function {t.text!r}", t.pos)
                return Call(t.text, tuple(args), t.pos)
            return Var(t.text, t.pos)
        if t.kind == "op" and t.text == "(":
            self.advance()
            self._enter()
            node = self.or_()
            self.expect(")")
            self.depth -= 1
            return node
        raise FormulaError(f"Unexpected {t.text or 'end of formula'!r}", t.pos)


# --------------------------------------------------------------------------- functions


def _num(v: Any, name: str) -> Decimal:
    if isinstance(v, bool) or not isinstance(v, Decimal):
        raise FormulaError(f"{name} needs numbers")
    return v


def _round(x: Any, places: Any = Decimal(0)) -> Decimal:
    p = int(_num(places, "round"))
    if not 0 <= p <= 10:
        raise FormulaError("round places must be between 0 and 10")
    return _num(x, "round").quantize(Decimal(1).scaleb(-p), rounding=ROUND_HALF_UP)


def _if(cond: Any, a: Any, b: Any) -> Any:  # evaluated lazily, see Evaluator
    raise AssertionError("handled by evaluator")


def _progressive(amount: Any, bands: Any) -> Decimal:
    """Progressive tax: bands are [[width_or_null, rate], ...]; a null width means 'the rest'.

    Example: [[800000, 0], [2200000, 0.15], [null, 0.25]] taxes the first 800,000 at 0%, the
    next 2,200,000 at 15% and anything above at 25%.
    """
    remaining = _num(amount, "progressive")
    if not isinstance(bands, (list, tuple)):
        raise FormulaError("progressive needs a band table")
    tax = Decimal(0)
    for band in bands:
        if remaining <= 0:
            break
        try:
            width, rate = band
        except (TypeError, ValueError):
            raise FormulaError("each band must be [width, rate]") from None
        rate = Decimal(str(rate))
        portion = remaining if width is None else min(remaining, Decimal(str(width)))
        tax += portion * rate
        remaining -= portion
    return tax


FUNCTIONS: dict[str, tuple[int, int, Callable[..., Any]]] = {
    # name: (min args, max args, implementation)
    "min": (1, 50, lambda *a: min(_num(x, "min") for x in a)),
    "max": (1, 50, lambda *a: max(_num(x, "max") for x in a)),
    "abs": (1, 1, lambda x: abs(_num(x, "abs"))),
    "round": (1, 2, _round),
    "floor": (1, 1, lambda x: _num(x, "floor").to_integral_value(rounding=ROUND_FLOOR)),
    "ceil": (1, 1, lambda x: _num(x, "ceil").to_integral_value(rounding=ROUND_CEILING)),
    "if": (3, 3, _if),
    "progressive": (2, 2, _progressive),
}


# --------------------------------------------------------------------------- formula


class Formula:
    """A parsed formula. Parse once, evaluate many times."""

    def __init__(self, source: str) -> None:
        self.source = source
        self.tree = _Parser(tokenize(source)).parse()
        self.variables = frozenset(_variables(self.tree))

    def __repr__(self) -> str:
        return f"Formula({self.source!r})"

    def evaluate(self, values: Mapping[str, Any]) -> Any:
        return _Evaluator(values).eval(self.tree)


def _variables(node: Any) -> set[str]:
    if isinstance(node, Var):
        return {node.name}
    if isinstance(node, Unary):
        return _variables(node.operand)
    if isinstance(node, Binary):
        return _variables(node.left) | _variables(node.right)
    if isinstance(node, Call):
        out: set[str] = set()
        for a in node.args:
            out |= _variables(a)
        return out
    return set()


def to_value(v: Any) -> Any:
    """Normalise inputs: numbers to Decimal, keep bools and band tables."""
    if isinstance(v, bool) or isinstance(v, Decimal):
        return v
    if isinstance(v, int | float | str):
        try:
            return Decimal(str(v))
        except InvalidOperation:
            raise FormulaError(f"{v!r} is not a number") from None
    if isinstance(v, list | tuple):
        return v
    raise FormulaError(f"Unsupported value {v!r}")


class _Evaluator:
    def __init__(self, values: Mapping[str, Any]) -> None:
        self.values = values

    def eval(self, node: Any) -> Any:
        if isinstance(node, Num | Bool):
            return node.value
        if isinstance(node, Var):
            if node.name not in self.values:
                raise FormulaError(f"Unknown variable {node.name!r}", node.pos)
            return to_value(self.values[node.name])
        if isinstance(node, Unary):
            v = self.eval(node.operand)
            if node.op == "not":
                return not self._bool(v, node.pos)
            v = _num(v, node.op)
            return -v if node.op == "-" else v
        if isinstance(node, Binary):
            return self._binary(node)
        if isinstance(node, Call):
            return self._call(node)
        raise FormulaError("Invalid formula")

    def _bool(self, v: Any, pos: int) -> bool:
        if not isinstance(v, bool):
            raise FormulaError("Expected true or false", pos)
        return v

    def _binary(self, node: Binary) -> Any:
        op = node.op
        if op in ("and", "or"):
            left = self._bool(self.eval(node.left), node.pos)
            if op == "and" and not left:
                return False
            if op == "or" and left:
                return True
            return self._bool(self.eval(node.right), node.pos)
        a, b = self.eval(node.left), self.eval(node.right)
        if op in ("==", "!="):
            return (a == b) if op == "==" else (a != b)
        try:
            a, b = _num(a, op), _num(b, op)
        except FormulaError as exc:
            raise FormulaError(exc.message, node.pos) from None
        if op == "<":
            return a < b
        if op == "<=":
            return a <= b
        if op == ">":
            return a > b
        if op == ">=":
            return a >= b
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op in ("/", "%"):
            if b == 0:
                raise FormulaError("Division by zero", node.pos)
            return a / b if op == "/" else a % b
        if op == "^":
            if b != b.to_integral_value() or abs(b) > MAX_EXPONENT:
                raise FormulaError(f"Powers must be whole numbers up to {MAX_EXPONENT}", node.pos)
            return a ** int(b)
        raise FormulaError(f"Unknown operator {op}", node.pos)

    def _call(self, node: Call) -> Any:
        lo, hi, fn = FUNCTIONS[node.name]
        if not lo <= len(node.args) <= hi:
            raise FormulaError(f"{node.name} takes {lo}" + (f" to {hi}" if hi != lo else "")
                               + " arguments", node.pos)
        if node.name == "if":
            cond = self._bool(self.eval(node.args[0]), node.pos)
            return self.eval(node.args[1] if cond else node.args[2])
        try:
            return fn(*(self.eval(a) for a in node.args))
        except FormulaError as exc:
            raise FormulaError(exc.message, exc.position if exc.position is not None
                               else node.pos) from None


# --------------------------------------------------------------------------- sets of formulas


@dataclass
class Evaluation:
    values: dict[str, Any]
    order: list[str]


def evaluate_set(formulas: Mapping[str, str | Formula], inputs: Mapping[str, Any]) -> Evaluation:
    """Evaluate named formulas that may refer to each other, in dependency order.

    ``formulas`` maps component names to sources (e.g. ``{"housing": "basic * 0.2",
    "gross": "basic + housing"}``); ``inputs`` holds the known values. Every intermediate
    value is returned so a payslip line can be explained. Cycles are rejected.
    """
    parsed = {k: v if isinstance(v, Formula) else Formula(v) for k, v in formulas.items()}
    clash = set(parsed) & set(inputs)
    if clash:
        raise FormulaError(f"Names used as both input and formula: {', '.join(sorted(clash))}")
    order = dependency_order({k: f.variables for k, f in parsed.items()})
    values: dict[str, Any] = {k: to_value(v) for k, v in inputs.items()}
    for name in order:
        try:
            values[name] = parsed[name].evaluate(values)
        except FormulaError as exc:
            raise FormulaError(f"{name}: {exc.message}", exc.position) from None
    return Evaluation(values=values, order=order)


def dependency_order(deps: Mapping[str, frozenset[str] | set[str]]) -> list[str]:
    """Topological order of formula names; raises on cycles naming the loop."""
    order: list[str] = []
    state: dict[str, int] = {}  # 1 visiting, 2 done

    def visit(name: str, path: list[str]) -> None:
        if state.get(name) == 2:
            return
        if state.get(name) == 1:
            loop = path[path.index(name):] + [name]
            raise FormulaError("Circular reference: " + " -> ".join(loop))
        state[name] = 1
        for dep in sorted(deps[name]):
            if dep in deps:
                visit(dep, path + [name])
        state[name] = 2
        order.append(name)

    for name in sorted(deps):
        visit(name, [])
    return order


def validate(source: str, allowed_variables: set[str] | None = None) -> Formula:
    """Parse and optionally check variables against a catalogue; raises FormulaError."""
    f = Formula(source)
    if allowed_variables is not None:
        unknown = sorted(f.variables - allowed_variables)
        if unknown:
            raise FormulaError("Unknown variables: " + ", ".join(unknown))
    return f
