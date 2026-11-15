"""Go JSON result parsing."""

import json

from encomm_synapse.runner.formats import parse_go_json


def test_go_events_group_test_output_and_ignore_package_events() -> None:
    events = [
        {
            "Action": "output",
            "Package": "example/p",
            "Test": "TestBad",
            "Output": "    x_test.go:9: mismatch\n",
        },
        {"Action": "fail", "Package": "example/p", "Test": "TestBad", "Elapsed": 0.2},
        {"Action": "pass", "Package": "example/p", "Test": "TestGood"},
        {"Action": "skip", "Package": "example/p", "Test": "TestSkip"},
        {"Action": "fail", "Package": "example/p"},
    ]
    cases = parse_go_json("\n".join(json.dumps(event) for event in events))
    assert [case.status for case in cases] == ["failed", "passed", "skipped"]
    assert cases[0].message == "x_test.go:9: mismatch"
    assert cases[0].classname == "example/p"
