"""Parsers for the output formats emitted by supported static tools."""

from __future__ import annotations

import json
import re
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any


class Diagnostic(dict[str, Any]):
    """A checker finding before it is attached to a graph node."""


RUFF_ERROR_CODES = ("E9*", "F821", "F822", "F823", "F63*", "F7*", "F82*", "PLE*")


def _row(path: Any, line: Any, col: Any, severity: Any, code: Any, message: Any) -> Diagnostic:
    return Diagnostic(
        path=str(path or ""),
        line=int(line or 1),
        col=int(col) if col else None,
        severity="warning" if str(severity).lower() in {"warning", "warn", "2"} else "error",
        code=str(code) if code else None,
        message=str(message or "").strip(),
    )


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def _actionable(severity: Any) -> bool:
    return str(severity).lower() not in {"information", "info", "note", "help", "hint", "0"}


def parse(
    checker: str,
    text: str,
    pattern: str | None = None,
    ruff_error_codes: list[str] | None = None,
) -> list[Diagnostic]:
    """Parse one checker's complete stdout and stderr, accepting malformed lines safely."""
    found: list[Diagnostic] = []
    data = _json(text)
    if checker == "ruff" and isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                pos = item.get("location") or {}
                found.append(
                    _row(
                        item.get("filename"),
                        pos.get("row"),
                        pos.get("column"),
                        "error"
                        if any(
                            fnmatchcase(str(item.get("code") or ""), code)
                            for code in (
                                RUFF_ERROR_CODES if ruff_error_codes is None else ruff_error_codes
                            )
                        )
                        else "warning",
                        item.get("code"),
                        item.get("message"),
                    )
                )
    elif checker == "pyright" and isinstance(data, dict):
        for item in data.get("generalDiagnostics", []):
            if not _actionable(item.get("severity")):
                continue
            pos = (item.get("range") or {}).get("start") or {}
            found.append(
                _row(
                    item.get("file"),
                    int(pos.get("line", 0)) + 1,
                    int(pos.get("character", 0)) + 1,
                    item.get("severity"),
                    item.get("rule"),
                    item.get("message"),
                )
            )
    elif checker == "eslint" and isinstance(data, list):
        for file in data:
            for item in file.get("messages", []):
                if not _actionable(item.get("severity")):
                    continue
                found.append(
                    _row(
                        file.get("filePath"),
                        item.get("line"),
                        item.get("column"),
                        "error" if item.get("severity") == 2 else "warning",
                        item.get("ruleId"),
                        item.get("message"),
                    )
                )
    elif checker in {"mypy", "cargo-check"}:
        for line in text.splitlines():
            item = _json(line)
            if not isinstance(item, dict):
                continue
            if checker == "mypy":
                if not _actionable(item.get("severity")):
                    continue
                found.append(
                    _row(
                        item.get("file") or item.get("path"),
                        item.get("line"),
                        item.get("column"),
                        item.get("severity"),
                        item.get("code"),
                        item.get("message"),
                    )
                )
            elif item.get("reason") == "compiler-message":
                message = item.get("message") or {}
                if not _actionable(message.get("level")):
                    continue
                spans = message.get("spans") or []
                span = next((s for s in spans if s.get("is_primary")), spans[0] if spans else {})
                if span:
                    code = message.get("code") or {}
                    found.append(
                        _row(
                            span.get("file_name"),
                            span.get("line_start"),
                            span.get("column_start"),
                            message.get("level"),
                            code.get("code"),
                            message.get("message"),
                        )
                    )
    if checker in {"ruff", "pyright", "eslint", "cargo-check"}:
        return found
    if checker == "mypy" and found:
        return found
    patterns = {
        "mypy": (
            r"^(?P<path>.+?):(?P<line>\d+)(?::(?P<col>\d+))?:\s*"
            r"(?P<severity>error|warning):\s*(?P<message>.*?)(?:\s+\[(?P<code>[^]]+)\])?$"
        ),
        "tsc": (
            r"^(?P<path>.+?)\((?P<line>\d+),(?P<col>\d+)\):\s*"
            r"(?P<severity>error|warning)\s+(?P<code>TS\d+):\s*(?P<message>.*)$"
        ),
        "go-vet": r"^(?P<path>.+?):(?P<line>\d+):(?P<col>\d+):\s*(?P<message>.*)$",
        "javac": (
            r"^(?:\[ERROR\]\s*)?(?P<path>.+?\.java)(?::\[(?P<line>\d+),"
            r"(?P<col>\d+)\]\s*|:(?P<jline>\d+):\s*(?P<severity>error|warning):\s*)"
            r"(?P<message>.*)$"
        ),
        "dotnet-build": (
            r"^(?P<path>.+?)\((?P<line>\d+),(?P<col>\d+)\):\s*"
            r"(?P<severity>error|warning)\s+(?P<code>CS\d+):\s*"
            r"(?P<message>.*?)(?:\s+\[.*\])?$"
        ),
        "c-cpp": (
            r"^(?P<path>.+?):(?P<line>\d+):(?P<col>\d+):\s*"
            r"(?P<severity>error|warning):\s*(?P<message>.*)$"
        ),
    }
    expression = pattern or patterns.get(checker)
    if not expression:
        return found
    regex = re.compile(expression, re.IGNORECASE)
    for line in text.splitlines():
        match = regex.search(line)
        if match:
            value = match.groupdict()
            if not _actionable(value.get("severity")):
                continue
            found.append(
                _row(
                    value.get("path"),
                    value.get("line") or value.get("jline"),
                    value.get("col"),
                    value.get("severity"),
                    value.get("code"),
                    value.get("message"),
                )
            )
    return found


def relative_path(value: str, root: Path, shadow: Path | None = None) -> str | None:
    """Map a checker location to a safe POSIX path inside the observed target."""
    path = Path(value)
    if not path.is_absolute():
        path = (shadow or root) / path
    resolved = path.resolve()
    for base in [shadow, root] if shadow is not None else [root]:
        if base is not None and resolved.is_relative_to(base.resolve()):
            return resolved.relative_to(base.resolve()).as_posix()
    return None
