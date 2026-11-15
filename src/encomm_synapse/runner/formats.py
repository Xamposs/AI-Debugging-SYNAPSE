"""Convert Go, Rust libtest and .NET TRX output into shared test cases."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from encomm_synapse.runner.junit import CaseResult, CaseStatus


def parse_go_json(text: str) -> list[CaseResult]:
    """Parse `go test -json` event lines, grouping output by package and test."""
    output: dict[tuple[str, str], list[str]] = {}
    results: list[CaseResult] = []
    status_map: dict[str, CaseStatus] = {"pass": "passed", "fail": "failed", "skip": "skipped"}
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or not isinstance(event.get("Test"), str):
            continue
        name = event["Test"]
        package = str(event.get("Package", ""))
        key = (package, name)
        if isinstance(event.get("Output"), str):
            output.setdefault(key, []).append(event["Output"])
        action = event.get("Action")
        status = status_map.get(action) if isinstance(action, str) else None
        if status is not None:
            detail = "".join(output.get(key, []))
            message = next((row.strip() for row in detail.splitlines() if "_test.go:" in row), None)
            elapsed = event.get("Elapsed", 0)
            results.append(CaseResult(package, name, status, message, detail, float(elapsed)))
    return results


_LIB_CASE = re.compile(r"^test (.+?) \.\.\. (ok|FAILED|ignored)\s*$", re.MULTILINE)
_LIB_BLOCK = re.compile(r"^---- (.+?) stdout ----\s*$", re.MULTILINE)


def parse_libtest(text: str) -> list[CaseResult]:
    """Parse Rust libtest case lines and their captured panic blocks."""
    blocks: dict[str, str] = {}
    matches = list(_LIB_BLOCK.finditer(text))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        block = text[match.end() : end]
        block = re.split(r"(?m)^failures:\s*$|^---- .* ----\s*$", block, maxsplit=1)[0].strip()
        blocks[match.group(1)] = block
    statuses: dict[str, CaseStatus] = {"ok": "passed", "FAILED": "failed", "ignored": "skipped"}
    cases: list[CaseResult] = []
    for match in _LIB_CASE.finditer(text):
        full = match.group(1)
        classname, _, name = full.rpartition("::")
        detail = blocks.get(full, "")
        lines = detail.splitlines()
        message = None
        for index, line in enumerate(lines):
            if "panicked at" in line:
                message = "\n".join(lines[index : index + 2])
                break
        cases.append(CaseResult(classname, name, statuses[match.group(2)], message, detail, 0.0))
    return cases


def parse_trx(path: Path) -> list[CaseResult]:
    """Parse TRX results and join each test to its class by test ID."""
    root = ET.parse(path).getroot()
    ns = {"t": "http://microsoft.com/schemas/VisualStudio/TeamTest/2010"}
    classes: dict[str, str] = {}
    for test in root.findall(".//t:UnitTest", ns):
        method = test.find("t:TestMethod", ns)
        if method is not None:
            classes[test.get("id", "")] = method.get("className", "")
    status_map: dict[str, CaseStatus] = {
        "Passed": "passed",
        "Failed": "failed",
        "NotExecuted": "skipped",
    }
    cases: list[CaseResult] = []
    for result in root.findall(".//t:UnitTestResult", ns):
        message = result.findtext("t:Output/t:ErrorInfo/t:Message", namespaces=ns)
        stack = result.findtext("t:Output/t:ErrorInfo/t:StackTrace", default="", namespaces=ns)
        detail = "\n".join(part for part in (message, stack) if part)
        cases.append(
            CaseResult(
                classes.get(result.get("testId", ""), ""),
                result.get("testName", ""),
                status_map.get(result.get("outcome", ""), "error"),
                message,
                detail,
                0.0,
            )
        )
    return cases
