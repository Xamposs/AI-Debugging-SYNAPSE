"""Apply model changes and produce a reproducible canonical unified diff."""

from __future__ import annotations

import difflib
import os
import re
import tempfile
import time
from pathlib import Path

from encomm_synapse import jobs


def normalize_patch(patch: str) -> str:
    """Extract a fenced diff and normalize matching unprefixed file headers."""
    fenced = re.search(r"(?ms)^```(?:diff|patch)?[ \t]*\r?\n(.*?)^```[ \t]*\r?$", patch)
    if fenced:
        patch = fenced.group(1)
    lines = patch.splitlines(keepends=True)
    for index in range(len(lines) - 1):
        if not lines[index].startswith("--- ") or not lines[index + 1].startswith("+++ "):
            continue
        old = lines[index][4:].split("\t", 1)[0].rstrip("\r\n")
        new = lines[index + 1][4:].split("\t", 1)[0].rstrip("\r\n")
        if old.startswith("a/") and (new == "/dev/null" or new == "b/" + old[2:]):
            continue
        if new.startswith("b/") and old == "/dev/null":
            continue
        if old != "/dev/null" and new != "/dev/null" and old != new:
            continue
        if old != "/dev/null":
            lines[index] = "--- a/" + lines[index][4:]
        if new != "/dev/null":
            lines[index + 1] = "+++ b/" + lines[index + 1][4:]
    return "".join(lines)


def _hunk_positions(source: list[str], old_lines: list[str], *, ignore_trailing: bool) -> list[int]:
    def comparable(value: str) -> str:
        if not ignore_trailing:
            return value
        return value.removesuffix("\n").rstrip() + ("\n" if value.endswith("\n") else "")

    return [
        pos
        for pos in range(len(source) - len(old_lines) + 1)
        if all(
            comparable(source[pos + offset]) == comparable(expected)
            for offset, expected in enumerate(old_lines)
        )
    ]


def _search_hunks(work: Path, patch: str) -> None:
    """Apply uniquely located hunks atomically, preserving existing context bytes."""
    lines = patch.replace("\r\n", "\n").splitlines(keepends=True)
    files: dict[str, list[tuple[int, list[tuple[str, str]]]]] = {}
    current: str | None = None
    index = 0
    while index < len(lines):
        line = lines[index]
        if (
            line.startswith("--- ")
            and index + 1 < len(lines)
            and lines[index + 1].startswith("+++ ")
        ):
            old = line[4:].split("\t", 1)[0].rstrip("\n")
            new = lines[index + 1][4:].split("\t", 1)[0].rstrip("\n")
            if not old.startswith("a/") or new != "b/" + old[2:]:
                raise ValueError("hunk search requires existing files")
            current = old[2:]
            files.setdefault(current, [])
            index += 2
            continue
        if line.startswith("@@ "):
            match = re.match(r"@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@", line)
            if current is None or match is None:
                raise ValueError("invalid hunk header")
            header_line = int(match.group(1))
            body: list[tuple[str, str]] = []
            index += 1
            while index < len(lines):
                part = lines[index]
                if part.startswith(("@@ ", "diff --git ")) or (
                    part.startswith("--- ")
                    and index + 1 < len(lines)
                    and lines[index + 1].startswith("+++ ")
                ):
                    break
                if part.startswith("\\ No newline at end of file"):
                    if not body:
                        raise ValueError("invalid no-newline marker")
                    op, value = body[-1]
                    body[-1] = (op, value.removesuffix("\n"))
                elif part.startswith((" ", "+", "-")):
                    body.append((part[0], part[1:]))
                else:
                    raise ValueError("invalid hunk line")
                index += 1
            if not any(op in {" ", "-"} for op, _ in body):
                raise ValueError("hunk search requires existing context or removed lines")
            if not any(op in {"+", "-"} for op, _ in body):
                raise ValueError("hunk has no changes")
            files[current].append((header_line, body))
            continue
        index += 1

    if not files or any(not hunks for hunks in files.values()):
        raise ValueError("no searchable hunks")
    changes: dict[Path, bytes] = {}
    for name, hunks in files.items():
        path = work / name
        original = path.read_bytes().decode("utf-8")
        newline = "\r\n" if "\r\n" in original else "\n"
        source = original.splitlines(keepends=True)
        for header, body in hunks:
            old_lines = [text for op, text in body if op != "+"]
            normalized = [value.replace("\r\n", "\n") for value in source]

            positions = _hunk_positions(normalized, old_lines, ignore_trailing=False) or (
                _hunk_positions(normalized, old_lines, ignore_trailing=True)
            )
            if len(positions) == 2:
                distances = [abs(pos + 1 - header) for pos in positions]
                if distances[0] == distances[1]:
                    raise ValueError("hunk match is ambiguous")
                positions = [positions[distances.index(min(distances))]]
            if len(positions) != 1:
                raise ValueError("hunk match is missing or ambiguous")
            pos = positions[0]
            cursor = pos
            replacement: list[str] = []
            removed_endings: list[str] = []
            insertion_ending = newline
            for op, text in body:
                if op == " ":
                    context = source[cursor]
                    replacement.append(context)
                    if context.endswith("\r\n"):
                        insertion_ending = "\r\n"
                    elif context.endswith("\n"):
                        insertion_ending = "\n"
                    cursor += 1
                elif op == "-":
                    removed = source[cursor]
                    if removed.endswith("\r\n"):
                        removed_endings.append("\r\n")
                    elif removed.endswith("\n"):
                        removed_endings.append("\n")
                    cursor += 1
                else:
                    ending = removed_endings.pop(0) if removed_endings else insertion_ending
                    replacement.append(text.replace("\n", ending))
            source[pos:cursor] = replacement
        changes[path] = "".join(source).encode("utf-8")
    for path, data in changes.items():
        path.write_bytes(data)


def _raw_offset(data: str, normalized_offset: int) -> int:
    """Translate an LF-normalized offset without constructing a per-character map."""
    raw = 0
    while normalized_offset:
        crlf = data.find("\r\n", raw)
        if crlf < 0 or crlf - raw >= normalized_offset:
            return raw + normalized_offset
        normalized_offset -= crlf - raw + 1
        raw = crlf + 2
    return raw


def apply_edits(work: Path, edits: list[dict[str, str]]) -> None:
    """Apply exact, unique replacements after normalizing line endings."""
    for edit in edits:
        path = work / edit["path"]
        old, new = edit["old"].replace("\r\n", "\n"), edit["new"].replace("\r\n", "\n")
        if not path.exists():
            if old:
                raise ValueError("old text was not found")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(new.encode("utf-8"))
            continue
        if not old:
            raise ValueError("empty old text requires a new file")
        data = path.read_bytes().decode("utf-8")
        normalized = data.replace("\r\n", "\n")
        start = normalized.find(old)
        if start < 0 or normalized.find(old, start + 1) >= 0:
            raise ValueError("old text must occur exactly once")
        first, last = _raw_offset(data, start), _raw_offset(data, start + len(old))
        endings = re.findall(r"\r\n|\n", data[first:last])
        next_newline = data.find("\n", last)
        default_ending = "\r\n" if next_newline > 0 and data[next_newline - 1] == "\r" else "\n"
        if next_newline < 0 and "\r\n" in data:
            default_ending = "\r\n"
        parts = new.split("\n")
        replacement = parts[0] + "".join(
            (endings[index] if index < len(endings) else default_ending) + part
            for index, part in enumerate(parts[1:])
        )
        path.write_bytes((data[:first] + replacement + data[last:]).encode("utf-8"))


def apply_diff(work: Path, git: list[str], patch: str, deadline: float) -> str:
    """Try progressively more forgiving Git strategies in the work copy."""
    variants = [("", patch)]
    # Git expects CRLF context to match CRLF source files. Convert each file's hunk lines.
    lines = patch.splitlines(keepends=True)
    crlf = False
    converted: list[str] = []
    for line in lines:
        if line.startswith("--- "):
            name = line[4:].strip()
            crlf = (
                name.startswith("a/")
                and (work / name[2:]).is_file()
                and b"\r\n" in (work / name[2:]).read_bytes()
            )
        if crlf and line.startswith((" ", "+", "-")) and not line.startswith(("+++ ", "--- ")):
            line = line.rstrip("\r\n") + "\r\n" if line.endswith("\n") else line
        converted.append(line)
    crlf_patch = "".join(converted)
    if crlf_patch != patch:
        variants.append(("crlf+", crlf_patch))
    strategies = [
        ("git-apply", []),
        ("recount", ["--recount"]),
        ("recount-ignore-whitespace-C1", ["--recount", "--ignore-whitespace", "-C1"]),
    ]
    output = "patch did not apply"
    for prefix, variant in variants:
        descriptor, filename = tempfile.mkstemp(prefix="synapse-patch-", dir=work.parent)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(variant.encode("utf-8"))
            for label, flags in strategies:
                base = [*git, "apply", *flags]
                for check in (True, False):
                    command = [*base, *(["--check"] if check else []), "--", filename]
                    result = jobs.run(
                        command,
                        work,
                        cwd=work,
                        timeout=max(0.1, deadline - time.monotonic()),
                        merge_output=True,
                    )
                    if result.returncode:
                        output = result.stdout.decode("utf-8", "replace")[-4000:]
                        break
                else:
                    return prefix + label
        finally:
            Path(filename).unlink(missing_ok=True)
    try:
        _search_hunks(work, patch)
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError(f"{output}\nhunk search: {exc}") from exc
    return "hunk-search"


def canonical_diff(root: Path, work: Path, paths: list[str]) -> str:
    """Build a diff from untouched target bytes to work bytes, preserving line endings."""
    result: list[str] = []
    for name in sorted(set(paths)):
        before, after = root / name, work / name
        old = before.read_bytes().decode("utf-8") if before.is_file() else ""
        new = after.read_bytes().decode("utf-8") if after.is_file() else ""
        if old == new:
            continue
        lines = difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile="a/" + name if before.is_file() else "/dev/null",
            tofile="b/" + name if after.is_file() else "/dev/null",
            n=3,
        )
        for line in lines:
            result.append(line)
            if not line.endswith("\n"):
                result.append("\n\\ No newline at end of file\n")
    return "".join(result)
