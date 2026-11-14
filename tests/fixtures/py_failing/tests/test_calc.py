from calc.api import average, total


def test_total() -> None:
    assert total([1, 2, 3]) == 6


def test_average() -> None:
    assert average([2, 4]) == 3


def test_total_rejects_negative_values() -> None:
    assert total([1, -2, 3]) == 2
