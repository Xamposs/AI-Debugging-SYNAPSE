"""Apply model changes and produce a reproducible canonical unified diff."""

from __future__ import annotations

import difflib
import subprocess
import time
from pathlib import Path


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
        if normalized.count(old) != 1:
            raise ValueError("old text must occur exactly once")
        newline = "\r\n" if "\r\n" in data else "\n"
        path.write_bytes(normalized.replace(old, new, 1).replace("\n", newline).encode("utf-8"))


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
        for label, flags in strategies:
            base = [*git, "apply", *flags]
            for check in (True, False):
                command = [*base, *(["--check"] if check else []), "-"]
                result = subprocess.run(
                    command,
                    cwd=work,
                    input=variant.encode("utf-8"),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=max(0.1, deadline - time.monotonic()),
                    check=False,
                )
                if result.returncode:
                    output = result.stdout.decode("utf-8", "replace")[-4000:]
                    break
            else:
                return prefix + label
    raise ValueError(output)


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
