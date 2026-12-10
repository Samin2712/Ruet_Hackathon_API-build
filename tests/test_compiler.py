from dataclasses import asdict

from app.rules.ast import validate_condition
from app.rules.compiler import Compiler, crosscheck
from app.rules.outcome import parse_outcome
from app.rules.prompt import examples


def test_golden_outcomes_and_conditions():
    for row in examples():
        expected = row["expected"]
        then, stop = parse_outcome(row["text"])
        assert asdict(then) == expected["then"], row["note"]
        assert stop is expected["stop"], row["note"]
        assert validate_condition(expected["when"]) == expected["when"]
        assert crosscheck(row["text"], expected["when"]) is None, row["note"]
    assert len(Compiler().cache) >= 28
