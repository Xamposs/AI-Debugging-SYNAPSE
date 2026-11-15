"""Rust libtest result parsing."""

from encomm_synapse.runner.formats import parse_libtest


def test_libtest_extracts_panic_and_statuses() -> None:
    text = """test tests::good ... ok
test tests::bad ... FAILED
test tests::later ... ignored

failures:

---- tests::bad stdout ----
thread 'tests::bad' panicked at src/lib.rs:8:5:
assertion failed

failures:
    tests::bad
"""
    cases = parse_libtest(text)
    assert [case.status for case in cases] == ["passed", "failed", "skipped"]
    assert cases[1].classname == "tests"
    assert cases[1].name == "bad"
    assert cases[1].message == "thread 'tests::bad' panicked at src/lib.rs:8:5:\nassertion failed"
