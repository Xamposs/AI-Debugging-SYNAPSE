"""Centralized subprocess creation, with no surprise Windows consoles."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Sequence
from typing import Any


def _options(
    options: dict[str, Any],
    *,
    long_job: bool,
    visible: bool,
    prompt_stdin: bool = False,
    login_terminal: bool = False,
) -> dict[str, Any]:
    options = dict(options)
    if login_terminal and (not visible or prompt_stdin or sys.platform != "win32"):
        raise ValueError("an interactive login requires a visible Windows terminal")
    expected = None if login_terminal else subprocess.PIPE if prompt_stdin else subprocess.DEVNULL
    if options.get("stdin", expected) != expected:
        raise ValueError("child processes must not inherit or read standard input")
    if "input" in options:
        raise ValueError("child processes must not read standard input")
    options["stdin"] = expected
    flags = int(options.pop("creationflags", 0))
    if sys.platform == "win32":
        if login_terminal:
            flags |= getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
        if not visible:
            flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        if long_job:
            flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    elif long_job:
        options.setdefault("start_new_session", True)
    if flags:
        options["creationflags"] = flags
    return options


def popen(
    command: Sequence[str],
    *,
    long_job: bool = False,
    visible: bool = False,
    prompt_stdin: bool = False,
    login_terminal: bool = False,
    **options: Any,
) -> subprocess.Popen[Any]:
    """Launch a child with closed stdin, or an explicitly requested private prompt pipe."""
    return subprocess.Popen(
        command,
        **_options(
            options,
            long_job=long_job,
            visible=visible,
            prompt_stdin=prompt_stdin,
            login_terminal=login_terminal,
        ),
    )


def run(
    command: Sequence[str], *, long_job: bool = False, **options: Any
) -> subprocess.CompletedProcess[Any]:
    """Run a child with the same console and stdin policy as :func:`popen`."""
    return subprocess.run(command, **_options(options, long_job=long_job, visible=False))
