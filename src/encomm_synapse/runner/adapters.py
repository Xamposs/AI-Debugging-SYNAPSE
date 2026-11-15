"""Per-project test configuration and adapter detection."""

from __future__ import annotations

import json
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_TIMEOUT_S = 1200.0
CONFIG_NAME = "tests.json"
PYTEST_MARKERS = ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini", "conftest.py")
PYTEST_DIRS = ("tests", "test")


@dataclass(frozen=True)
class TestConfig:
    """The contents of ``state_dir / "tests.json"``."""

    __test__ = False

    command: list[str] | None = None
    auto_run: bool | None = None
    timeout_s: float = DEFAULT_TIMEOUT_S


@dataclass(frozen=True)
class Adapter:
    """A resolved way to run the target's tests and write a JUnit report."""

    name: str
    command: tuple[str, ...]
    python: str
    env: dict[str, str] = field(default_factory=dict)

    def resolve(self, junit: Path, root: Path | None = None) -> tuple[list[str], dict[str, str]]:
        """Substitute ``{junit}``, ``{python}`` and ``{root}`` in the command."""
        text = str(junit)
        root_text = str(root) if root is not None else ""
        args = [
            arg.replace("{junit}", text)
            .replace("{python}", self.python)
            .replace("{root}", root_text)
            for arg in self.command
        ]
        return args, dict(self.env)


def config_path(state_dir: Path) -> Path:
    """Return the per-project test configuration file."""
    return state_dir / CONFIG_NAME


def load_config(state_dir: Path) -> TestConfig:
    """Read ``tests.json``; missing or malformed values fall back to the defaults."""
    try:
        raw = json.loads(config_path(state_dir).read_text("utf-8"))
    except (OSError, ValueError):
        return TestConfig()
    if not isinstance(raw, dict):
        return TestConfig()

    command: list[str] | None = None
    value = raw.get("command")
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        command = [item for item in value if isinstance(item, str)]

    auto = raw.get("auto_run")
    auto_run = auto if isinstance(auto, bool) else None

    timeout = raw.get("timeout_s")
    timeout_s = (
        float(timeout) if isinstance(timeout, (int, float)) and timeout > 0 else (DEFAULT_TIMEOUT_S)
    )
    return TestConfig(command=command, auto_run=auto_run, timeout_s=timeout_s)


def auto_run_enabled(config: TestConfig, adapter: Adapter | None) -> bool:
    """Return the effective auto-run flag: explicit config wins, else on with an adapter."""
    if config.auto_run is not None:
        return config.auto_run
    return adapter is not None


def save_config(state_dir: Path, config: TestConfig) -> None:
    """Write ``tests.json`` under the state directory (never inside the target)."""
    state_dir.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "command": config.command,
        "auto_run": config.auto_run,
        "timeout_s": config.timeout_s,
    }
    config_path(state_dir).write_text(json.dumps(payload, indent=2) + "\n", "utf-8")


def python_for(root: Path) -> str:
    """Return the target's virtualenv interpreter when it has one, else this interpreter."""
    for relative in (Path(".venv") / "Scripts" / "python.exe", Path(".venv") / "bin" / "python"):
        candidate = root / relative
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def _has_pytest(root: Path) -> bool:
    if any((root / name).is_file() for name in PYTEST_MARKERS):
        return True
    for name in PYTEST_DIRS:
        directory = root / name
        if directory.is_dir() and any(
            candidate.is_file() for candidate in directory.rglob("test_*.py")
        ):
            return True
    return False


def _has_vitest(root: Path) -> bool:
    try:
        raw = json.loads((root / "package.json").read_text("utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(raw, dict):
        return False
    for key in ("dependencies", "devDependencies"):
        block = raw.get(key)
        if isinstance(block, dict) and "vitest" in block:
            return True
    return False


def detect_adapter(root: Path, config: TestConfig) -> Adapter | None:
    """Return the configured or detected adapter; None means runs are refused."""
    python = python_for(root)
    if config.command is not None:
        return Adapter(name="custom", command=tuple(config.command), python=python)

    if _has_pytest(root):
        return Adapter(
            name="pytest",
            command=(
                "{python}",
                "-m",
                "pytest",
                "-p",
                "no:cacheprovider",
                "-q",
                "--rootdir={root}",
                "--junitxml={junit}",
            ),
            python=python,
            env={"PYTHONDONTWRITEBYTECODE": "1"},
        )

    if _has_vitest(root):
        npx = shutil.which("npx")
        if npx is not None:
            return Adapter(
                name="vitest",
                command=(
                    npx,
                    "vitest",
                    "run",
                    "--reporter=junit",
                    "--outputFile={junit}",
                ),
                python=python,
            )
    return None
