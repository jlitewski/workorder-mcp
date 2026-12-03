from __future__ import annotations

import pytest

from workorder_mcp.shorthand import (
    index_to_shorthand,
    is_shorthand,
    shorthand_to_index,
)


@pytest.mark.parametrize(
    ("index", "expected"),
    [
        (1, "A"),
        (2, "B"),
        (26, "Z"),
        (27, "AA"),
        (28, "AB"),
        (52, "AZ"),
        (53, "BA"),
        (702, "ZZ"),
        (703, "AAA"),
    ],
)
def test_index_to_shorthand_boundaries(index: int, expected: str) -> None:
    assert index_to_shorthand(index) == expected


@pytest.mark.parametrize(
    ("shorthand", "expected"),
    [
        ("A", 1),
        ("B", 2),
        ("Z", 26),
        ("AA", 27),
        ("AB", 28),
        ("AZ", 52),
        ("BA", 53),
        ("ZZ", 702),
        ("AAA", 703),
    ],
)
def test_shorthand_to_index_boundaries(shorthand: str, expected: int) -> None:
    assert shorthand_to_index(shorthand) == expected


def test_shorthand_conversion_round_trips() -> None:
    for index in range(1, 1_001):
        assert shorthand_to_index(index_to_shorthand(index)) == index


def test_shorthand_decode_is_case_insensitive() -> None:
    assert shorthand_to_index("aA") == shorthand_to_index("AA")


@pytest.mark.parametrize("index", [0, -1, 1.5, True])
def test_index_to_shorthand_rejects_invalid_values(index: object) -> None:
    with pytest.raises(ValueError):
        index_to_shorthand(index)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", ["", " ", "A1", "-A", "A A"])
def test_shorthand_decode_rejects_invalid_values(value: str) -> None:
    with pytest.raises(ValueError):
        shorthand_to_index(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("A", True),
        ("aa", True),
        (" AA ", True),
        ("", False),
        ("A1", False),
    ],
)
def test_is_shorthand(value: str, expected: bool) -> None:
    assert is_shorthand(value) is expected
