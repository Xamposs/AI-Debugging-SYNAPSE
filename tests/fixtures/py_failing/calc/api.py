from calc.core import add_all


def total(values: list[int]) -> int:
    return add_all(values)


def average(values: list[int]) -> float:
    return total(values) / len(values)
