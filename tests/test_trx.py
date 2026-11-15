""".NET TRX result parsing."""

from pathlib import Path

from encomm_synapse.runner.formats import parse_trx


def test_trx_matches_classes_and_outcomes(tmp_path: Path) -> None:
    report = tmp_path / "test.trx"
    report.write_text(
        """<TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010">
      <TestDefinitions><UnitTest id="1"><TestMethod className="Demo.ExampleTests" />
      </UnitTest></TestDefinitions>
      <Results><UnitTestResult testId="1" testName="Good" outcome="Passed"/>
      <UnitTestResult testId="1" testName="Bad" outcome="Failed"><Output><ErrorInfo>
      <Message>oops</Message><StackTrace>at Demo.Example.Bad() in Demo.cs:line 9</StackTrace>
      </ErrorInfo></Output></UnitTestResult>
      <UnitTestResult testId="1" testName="Later" outcome="NotExecuted"/>
      </Results></TestRun>""",
        encoding="utf-8",
    )
    cases = parse_trx(report)
    assert [case.status for case in cases] == ["passed", "failed", "skipped"]
    assert cases[1].classname == "Demo.ExampleTests"
    assert cases[1].message == "oops"
    assert "Demo.cs:line 9" in cases[1].text
