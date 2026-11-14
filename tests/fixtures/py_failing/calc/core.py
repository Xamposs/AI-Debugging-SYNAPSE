def checked(value: int) -> int:
    if value < 0:
        raise ValueError(f"negative value: {value}")
    return value


def add_all(values: list[int]) -> int:
    return sum(checked(v) for v in values)
