from pkg.service import run


def test_run() -> None:
    assert run({"a": 1, "b": -2}) == 1
