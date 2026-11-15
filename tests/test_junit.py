"""JUnit output details from toolchains that put failures in system-out."""

from pathlib import Path

from encomm_synapse.runner.junit import parse_junit


def test_ctest_failure_system_output_is_available_for_frames(tmp_path: Path) -> None:
    report = tmp_path / "ctest.xml"
    report.write_text(
        '<testsuite><testcase name="bad"><failure message="Failed"/>'
        "<system-out>src/core.c:2: broken</system-out></testcase></testsuite>",
        encoding="utf-8",
    )
    case = parse_junit(report)[0]
    assert case.status == "failed"
    assert case.text == "src/core.c:2: broken"
