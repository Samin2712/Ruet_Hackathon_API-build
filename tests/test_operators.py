import pytest

from app.rules.evaluator import leaf_matches, matches


@pytest.mark.parametrize(
    ("fact", "op", "value", "expected"),
    [
        (True, "eq", True, True),
        (True, "eq", 1, False),
        (1, "eq", 1, True),
        ("x ", "eq", "x", False),
        ("X", "eq", "x", False),
        (None, "eq", None, False),
        (1, "neq", 2, True),
        (True, "neq", 1, False),
        (None, "neq", 1, False),
        (4294967297, "gt", 4294967296, True),
        (1, "gt", 1, False),
        (True, "gt", 0, False),
        (2, "gte", 2, True),
        (2, "gte", 3, False),
        (2, "gte", "2", False),
        (0, "lt", 1, True),
        ("0", "lt", 1, False),
        (None, "lt", 1, False),
        (-3, "lte", -3, True),
        (0, "lte", False, False),
        (1, "lte", 0, False),
        (1, "in", [True, 1], True),
        (True, "in", [1], False),
        (1, "in", [], False),
        (None, "in", [None], False),
        (1, "in", "1", False),
        (True, "not_in", [1], True),
        (1, "not_in", [], True),
        (1, "not_in", [1], False),
        (None, "not_in", [], False),
        (1, "not_in", "1", False),
        ("a\u0301BC", "contains_any", ["Áb"], True),
        ("  বিকাশ CASH ", "contains_any", ["cash", "অন্য"], True),
        ("", "contains_any", [""], True),
        ("x", "contains_any", [], False),
        ("x", "contains_any", [1], False),
        (1, "contains_any", [""], False),
        (None, "is_missing", 0, True),
        ("", "is_missing", None, False),
        (True, "is_missing", None, False),
        (2, "unknown", 2, False),
    ],
)
def test_operators(fact, op, value, expected):
    assert leaf_matches(fact, op, value) is expected


def test_missing_fact_negation_and_empty_groups():
    resolve = {}.get
    neq = {"fact": "event.rail", "op": "neq", "value": "RTGS"}
    assert not matches(neq, resolve)
    assert matches({"not": neq}, resolve)
    assert matches({"all": []}, resolve)
    assert not matches({"any": []}, resolve)
