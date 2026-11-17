"""Preflight folder choices before a project is added to the registry."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from encomm_synapse.graph.indexer import SKIP_DIRS

MAX_FILES = 20_000
MARKERS = {
    ".git",
    "pyproject.toml",
    "package.json",
    "go.mod",
    "Cargo.toml",
    "pom.xml",
    "CMakeLists.txt",
    "Gemfile",
}
SOURCE_SUFFIXES = {
    ".py",
    ".pyi",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".go",
    ".rs",
    ".java",
    ".cs",
    ".c",
    ".h",
    ".cc",
    ".cpp",
    ".hpp",
    ".rb",
    ".php",
    ".kt",
    ".kts",
    ".swift",
    ".scala",
    ".sh",
    ".ps1",
    ".lua",
    ".ex",
    ".exs",
    ".sql",
}


@dataclass(frozen=True)
class FolderWarning:
    """A reason to refuse a selection, with or without a confirmation option."""

    message: str
    confirmable: bool


def looks_like_project(path: Path, *, max_entries: int | None = None) -> bool:
    """Check project markers and source files at the top two levels."""
    count = 0
    children: list[Path] = []
    try:
        for entry in path.iterdir():
            count += 1
            if max_entries is not None and count > max_entries:
                return False
            if entry.name in MARKERS or entry.match("build.gradle*") or entry.match("*.sln"):
                return True
            if entry.is_file() and entry.suffix.lower() in SOURCE_SUFFIXES:
                return True
            if (
                entry.name not in SKIP_DIRS
                and not entry.is_symlink()
                and not entry.is_junction()
                and entry.is_dir()
            ):
                children.append(entry)
        for directory in children:
            for child in directory.iterdir():
                count += 1
                if max_entries is not None and count > max_entries:
                    return False
                if child.is_file() and child.suffix.lower() in SOURCE_SUFFIXES:
                    return True
    except OSError:
        return False
    return False


def _large_folder(path: Path) -> bool:
    count = 0
    pending = [path]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False) and not Path(entry.path).is_junction():
                    if entry.name not in {".git", ".hg", ".svn"}:
                        pending.append(Path(entry.path))
                else:
                    count += 1
                    if count > MAX_FILES:
                        return True
    return False


def inspect_folder(path: Path, config_dir: Path) -> FolderWarning | None:
    """Return a warning before mutation; never place SYNAPSE state inside its target."""
    resolved = path.expanduser().resolve()
    if not resolved.is_dir():
        raise ValueError(f"not a directory: {resolved}")
    config = config_dir.expanduser().resolve()
    reason = ""
    if resolved == Path(resolved.anchor):
        reason = "A drive root is not a safe project folder."
    elif resolved == Path.home().resolve():
        reason = "Your home folder is not a safe project folder."
    else:
        for variable, label in (
            ("WINDIR", "Windows"),
            ("ProgramFiles", "Program Files"),
            ("ProgramFiles(x86)", "Program Files"),
            ("ProgramW6432", "Program Files"),
        ):
            value = os.environ.get(variable)
            if value and resolved.is_relative_to(Path(value).resolve()):
                reason = f"The {label} directory is not a safe project folder."
                break
    if config.is_relative_to(resolved) or resolved.is_relative_to(config):
        prefix = f"{reason} " if reason else ""
        return FolderWarning(
            prefix + "SYNAPSE's configuration or state would be inside the selected folder; "
            "choose a different folder or state location.",
            False,
        )
    if reason:
        return FolderWarning(reason + " Confirm Add anyway to continue.", True)
    try:
        if _large_folder(resolved):
            return FolderWarning(
                "This folder contains more than 20,000 files. Confirm Add anyway to continue.", True
            )
    except OSError:
        return FolderWarning(
            "Cannot inspect this folder. Check its permissions and try again.", False
        )
    if not looks_like_project(resolved):
        return FolderWarning(
            "No project marker or source file was found. Confirm Add anyway to continue.", True
        )
    return None
