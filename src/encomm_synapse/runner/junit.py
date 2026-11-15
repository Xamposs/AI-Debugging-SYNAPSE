"""Parse JUnit XML — the common output format of every runner adapter."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

CaseStatus = Literal["passed", "failed", "error", "skipped"]
_STATUS_TAGS: dict[str, CaseStatus] = {
    "failure": "failed",
    "error": "error",
    "skipped": "skipped",
}


@dataclass(frozen=True)
class CaseResult:
    """One ``<testcase>`` element, flattened."""

    classname: str
    name: str
    status: CaseStatus
    message: str | None
    text: str
    time_s: float


def parse_junit(path: Path) -> list[CaseResult]:
    """Return every test case under ``path`` in document order."""
    root = ET.parse(path).getroot()
    cases: list[CaseResult] = []
    for element in root.iter("testcase"):
        status: CaseStatus = "passed"
        message: str | None = None
        text = ""
        for child in element:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag not in _STATUS_TAGS:
                continue
            status = _STATUS_TAGS[tag]
            message = child.get("message")
            text = child.text or ""
            break
        if status in {"failed", "error"} and not text:
            text = "\n".join(
                child.text or ""
                for child in element
                if child.tag.rsplit("}", 1)[-1] in {"system-out", "system-err"}
            )
        try:
            time_s = float(element.get("time", "0") or 0)
        except ValueError:
            time_s = 0.0
        cases.append(
            CaseResult(
                classname=element.get("classname", ""),
                name=element.get("name", ""),
                status=status,
                message=message,
                text=text,
                time_s=time_s,
            )
        )
    return cases
