"""Centralized subprocess creation, with no surprise Windows consoles."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from typing import Any


def _options(options: dict[str, Any], *, long_job: bool, visible: bool) -> dict[str, Any]:
    options = dict(options)
    if options.get("stdin", subprocess.DEVNULL) != subprocess.DEVNULL:
        raise ValueError("child processes must not inherit or read standard input")
    if "input" in options:
        raise ValueError("child processes must not read standard input")
    options["stdin"] = subprocess.DEVNULL
    flags = int(options.pop("creationflags", 0))
    if os.name == "nt":
        if not visible:
            flags |= subprocess.CREATE_NO_WINDOW
        if long_job:
            flags |= subprocess.CREATE_NEW_PROCESS_GROUP
    elif long_job:
        options.setdefault("start_new_session", True)
    if flags:
        options["creationflags"] = flags
    return options


def popen(
    command: Sequence[str], *, long_job: bool = False, visible: bool = False, **options: Any
) -> subprocess.Popen[Any]:
    """Launch a child with a closed stdin and, on Windows, no console by default."""
    return subprocess.Popen(command, **_options(options, long_job=long_job, visible=visible))


def run(
    command: Sequence[str], *, long_job: bool = False, **options: Any
) -> subprocess.CompletedProcess[Any]:
    """Run a child with the same console and stdin policy as :func:`popen`."""
    return subprocess.run(command, **_options(options, long_job=long_job, visible=False))
