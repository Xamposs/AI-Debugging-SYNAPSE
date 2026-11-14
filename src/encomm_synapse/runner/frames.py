"""Extract ``(path, line)`` frames from native tracebacks and generic stack text."""

from __future__ import annotations

import re
from typing import NamedTuple


class Frame(NamedTuple):
    """One source location named by a failure."""

    path: str
    line: int


_EXTENSIONS = "pyi|py|jsx|js|mjs|cjs|tsx|ts|go|rs|java|kt|cs|rb|php|cc|cpp|c|hpp|h"

_NATIVE = re.compile(r'File "(?P<path>[^"]+)", line (?P<line>\d+)')
_GENERIC = re.compile(
    r"(?:^|[\s(])"
    r"(?P<path>(?:[A-Za-z]:)?[^\s:()]*\."
    rf"(?:{_EXTENSIONS}))"
    r":(?P<line>\d+)",
    re.MULTILINE,
)


def extract_frames(text: str) -> list[Frame]:
    """Return every frame in ``text`` in order of appearance, without duplicates."""
    native = list(_NATIVE.finditer(text))
    spans = [(match.start(), match.end()) for match in native]
    frames: list[tuple[int, Frame]] = [
        (
            match.start(),
            Frame(path=match.group("path"), line=int(match.group("line"))),
        )
        for match in native
    ]
    for match in _GENERIC.finditer(text):
        start, end = match.span("path")
        if any(native_start <= start < native_end for native_start, native_end in spans):
            continue
        frames.append((start, Frame(path=match.group("path"), line=int(match.group("line")))))
    frames.sort(key=lambda item: item[0])
    return [frame for _start, frame in frames]
