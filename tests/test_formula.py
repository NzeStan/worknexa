from decimal import Decimal

import pytest

from apps.rules.formula import Formula, FormulaError, evaluate_set, validate


def ev(src, **values):
    return Formula(src).evaluate(values)


def test_precedence_and_exact_decimals():
    assert ev("1 + 2 * 3") == 7
    assert ev("(1 + 2) * 3") == 9
    assert ev("0.1 + 0.2") == Decimal("0.3")  # exact, unlike floats
    assert ev("-2 ^ 2") == -4
    assert ev("2 ^ 3 ^ 2") == 512
    assert ev("10 % 3") == 1


def test_variables_and_functions():
    assert ev("basic * 0.2", basic=300000) == Decimal("60000.0")
    assert ev("round(300000 / 22, 2)") == Decimal("13636.36")
    assert ev("min(a, b, 5)", a=7, b=3) == 3
    assert ev("max(a, 0)", a=-4) == 0
    assert ev("floor(2.7) + ceil(2.1) + abs(-1)") == 6


def test_daily_pay_example_from_the_plan():
    # 20 full days + 2 half days at NGN 15,000
    assert ev("daily_rate * credits", daily_rate=15000, credits=Decimal("21")) == 315000


def test_conditionals_are_lazy():
    assert ev("if(days >= 20, salary, salary / 22 * days)", days=21, salary=300000) == 300000
    # the untaken branch would divide by zero
    assert ev("if(d == 0, 0, 100 / d)", d=0) == 0
    assert ev("x > 1 and x < 5", x=3) is True
    assert ev("not (x > 1) or false", x=3) is False


def test_progressive_bands():
    bands = [[800000, 0], [2200000, "0.15"], [None, "0.25"]]
    assert ev("progressive(income, bands)", income=500000, bands=bands) == 0
    assert ev("progressive(income, bands)", income=3000000, bands=bands) == Decimal("330000.00")
    assert ev("progressive(income, bands)", income=4000000,
              bands=bands) == Decimal("580000.00")


def test_set_with_dependencies_in_any_order():
    result = evaluate_set({"gross": "basic + housing + transport", "housing": "basic * 0.2",
                           "transport": "basic * 0.1", "net": "gross - pension",
                           "pension": "(basic + housing + transport) * 0.08"},
                          {"basic": 100000})
    assert result.values["gross"] == Decimal("130000.0")
    assert result.values["net"] == Decimal("119600.000")
    assert result.order.index("housing") < result.order.index("gross")


def test_cycles_are_rejected():
    with pytest.raises(FormulaError, match="Circular reference"):
        evaluate_set({"a": "b + 1", "b": "a + 1"}, {})


@pytest.mark.parametrize("src", [
    "__import__('os')",           # unknown function, not Python
    "basic.__class__",            # dotted names are just names, never attributes
    "open('x')",
    "1 +",
    "(1 + 2",
    "1 < 2 < 3",
    "2 ^ 100",
    "5 / 0",
    "a $ b",
])
def test_unsafe_or_broken_formulas_fail_cleanly(src):
    with pytest.raises(FormulaError):
        Formula(src).evaluate({"basic": 1, "a": 1, "b": 1})


def test_unknown_variables_and_catalogue_check():
    with pytest.raises(FormulaError, match="Unknown variable"):
        ev("missing * 2")
    with pytest.raises(FormulaError, match="Unknown variables: bonus"):
        validate("basic + bonus", {"basic"})


def test_limits():
    with pytest.raises(FormulaError):
        Formula("1+" * 1500 + "1")
    with pytest.raises(FormulaError, match="nested"):
        Formula("(" * 100 + "1" + ")" * 100)


def test_error_positions_point_at_the_problem():
    with pytest.raises(FormulaError) as exc:
        Formula("basic * ")
    assert exc.value.position == 8
