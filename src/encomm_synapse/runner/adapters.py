"""Per-project test configuration and adapter detection."""

from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_TIMEOUT_S = 1200.0
"""Limit for runs SYNAPSE starts on its own (auto-run, agent checks, verification)."""
USER_TRIGGERS = frozenset({"manual", "full", "map", "affected", "failed"})
"""Runs the user starts from the UI or CLI; they have no time limit unless one is set."""
LIMIT_CHOICES_S = (None, 600.0, 1800.0, 3600.0, 7200.0)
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
    rerun_failed: int = 1
    manual_limit_s: float | None = None


def run_limit(config: TestConfig, trigger: str) -> float | None:
    """Return the time limit for a run: none for user runs unless the user set one."""
    return config.manual_limit_s if trigger in USER_TRIGGERS else config.timeout_s


def format_limit(seconds: float) -> str:
    """Describe a time limit in words for banners and logs."""
    minutes = seconds / 60
    if minutes >= 1 and abs(minutes - round(minutes)) < 1e-9:
        return f"{int(round(minutes))} min"
    return f"{seconds:g} s"


@dataclass(frozen=True)
class Adapter:
    """A detected toolchain and the steps needed to run its tests."""

    name: str
    command: tuple[str, ...]
    python: str
    env: dict[str, str] = field(default_factory=dict)
    steps: list[list[str]] = field(default_factory=list)
    mode: str = "in_place"
    report: str = "junit"
    report_glob: str | None = None
    supports_selection: bool = False
    available: bool = True
    missing_tool: str | None = None

    def resolve(
        self,
        junit: Path,
        root: Path | None = None,
        state: Path | None = None,
        shadow: Path | None = None,
        trx: Path | None = None,
    ) -> tuple[list[str], dict[str, str]]:
        """Substitute ``{junit}``, ``{python}`` and ``{root}`` in the command."""
        text = str(junit)
        root_text = str(root) if root is not None else ""
        replacements = {
            "{junit}": text,
            "{python}": self.python,
            "{root}": root_text,
            "{state}": str(state or ""),
            "{shadow}": str(shadow or ""),
            "{trx}": str(trx or ""),
        }

        def expand(value: str) -> str:
            for key, replacement in replacements.items():
                value = value.replace(key, replacement)
            return value

        return [expand(arg) for arg in self.command], {
            key: expand(value) for key, value in self.env.items()
        }

    def resolved_steps(
        self, junit: Path, root: Path, state: Path, shadow: Path, trx: Path
    ) -> list[list[str]]:
        """Resolve all placeholders in each command step."""
        result = []
        for step in self.steps or [list(self.command)]:
            partial = Adapter(self.name, tuple(step), self.python)
            command, _ = partial.resolve(junit, root, state, shadow, trx)
            result.append(command)
        return result


def outside_hermes(path: str) -> bool:
    """Reject paths inside the Hermes installation and profile trees."""
    roots = [Path.home() / ".hermes"]
    if os.environ.get("LOCALAPPDATA"):
        roots.append(Path(os.environ["LOCALAPPDATA"]) / "hermes")
    try:
        resolved = Path(path).resolve()
        return not any(resolved.is_relative_to(root.resolve()) for root in roots)
    except OSError:
        return False


def independent_node_path() -> str:
    """Search system Node before non-Hermes PATH entries."""
    paths = [item for item in os.get_exec_path() if item and outside_hermes(item)]
    if os.environ.get("PROGRAMFILES"):
        paths.insert(0, str(Path(os.environ["PROGRAMFILES"]) / "nodejs"))
    return os.pathsep.join(paths)


def resolve_tool(name: str, config_dir: Path | None = None) -> list[str] | None:
    """Locate a tool, including official CLIs installed in the user prefix."""
    controlled = {"node", "npm", "codex", "claude", "gemini", "qwen"}
    if name in {"codex", "claude", "gemini", "qwen"}:
        # A copy SYNAPSE installed on request is kept current by SYNAPSE: it wins over an
        # older copy another program put on PATH (for example a desktop app's bundled CLI).
        own = _prefix_tool(name, config_dir)
        if own is not None:
            return own
    if name in controlled:
        found = shutil.which(name, path=independent_node_path())
        if found is not None and not outside_hermes(found):
            found = None
    else:
        found = shutil.which(name)
    if found is not None:
        return [found]
    if name not in controlled:
        return None
    return _prefix_tool(name, config_dir)


def _prefix_tool(name: str, config_dir: Path | None) -> list[str] | None:
    """A tool in the SYNAPSE npm prefix (where SYNAPSE installs official CLIs)."""
    from encomm_synapse.paths import default_config_dir

    prefix = (config_dir or default_config_dir()) / "npm"
    directory = prefix if sys.platform == "win32" else prefix / "bin"
    for suffix in [".exe", ".cmd"] if sys.platform == "win32" else [""]:
        candidate = directory / (name + suffix)
        if candidate.is_file() and outside_hermes(str(candidate)):
            return [str(candidate)]
    return None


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
    rerun = raw.get("rerun_failed", 1)
    rerun_failed = (
        rerun if isinstance(rerun, int) and not isinstance(rerun, bool) and rerun >= 0 else 1
    )
    manual = raw.get("manual_limit_s")
    manual_limit_s = (
        float(manual)
        if isinstance(manual, (int, float)) and not isinstance(manual, bool) and manual > 0
        else None
    )
    return TestConfig(
        command=command,
        auto_run=auto_run,
        timeout_s=timeout_s,
        rerun_failed=rerun_failed,
        manual_limit_s=manual_limit_s,
    )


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
        "rerun_failed": config.rerun_failed,
        "manual_limit_s": config.manual_limit_s,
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


def _dependencies(root: Path) -> set[str]:
    try:
        raw = json.loads((root / "package.json").read_text("utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(raw, dict):
        return set()
    found: set[str] = set()
    for key in ("dependencies", "devDependencies"):
        block = raw.get(key)
        if isinstance(block, dict):
            found.update(block)
    return found


def detect_adapters(root: Path, config: TestConfig) -> list[Adapter]:
    """Return every matching adapter in deterministic order, including unavailable tools."""
    python = python_for(root)
    if config.command is not None:
        return [
            Adapter(
                name="custom", command=tuple(config.command), python=python, steps=[config.command]
            )
        ]

    found: list[Adapter] = []

    def add(
        name: str,
        tool: str,
        args: list[str],
        *,
        mode: str = "in_place",
        report: str = "junit",
        report_glob: str | None = None,
        env: dict[str, str] | None = None,
        selection: bool = False,
        prefix: list[str] | None = None,
    ) -> None:
        tool_prefix = prefix if prefix is not None else resolve_tool(tool)
        command = [*(tool_prefix or [tool]), *args]
        found.append(
            Adapter(
                name=name,
                command=tuple(command),
                python=python,
                env=env or {},
                steps=[command],
                mode=mode,
                report=report,
                report_glob=report_glob,
                supports_selection=selection,
                available=tool_prefix is not None,
                missing_tool=tool if tool_prefix is None else None,
            )
        )

    if _has_pytest(root):
        command = [
            "{python}",
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-q",
            "--rootdir={root}",
            "--junitxml={junit}",
        ]
        found.append(
            Adapter(
                name="pytest",
                command=tuple(command),
                steps=[command],
                python=python,
                env={"PYTHONDONTWRITEBYTECODE": "1"},
                supports_selection=True,
            )
        )

    dependencies = _dependencies(root)
    if "vitest" in dependencies:
        add(
            "vitest",
            "npx",
            ["vitest", "run", "--reporter=junit", "--no-cache", "--outputFile={junit}"],
            selection=True,
            env={
                "npm_config_offline": "true",
                "npm_config_cache": "{state}/npm-cache",
                "VITEST_FS_MODULE_CACHE": "false",
                "NODE_DISABLE_COMPILE_CACHE": "1",
            },
        )
    if {"jest", "jest-junit"} <= dependencies:
        add(
            "jest",
            "npx",
            [
                "jest",
                "--ci",
                "--reporters=default",
                "--reporters=jest-junit",
                "--cacheDirectory={state}/jest-cache",
            ],
            selection=True,
            env={
                "JEST_JUNIT_OUTPUT_FILE": "{junit}",
                "npm_config_offline": "true",
                "npm_config_cache": "{state}/npm-cache",
            },
        )
    if (root / "pom.xml").is_file():
        add(
            "maven",
            "mvn",
            ["-B", "-q", "-o", "test", "-Dmaven.test.failure.ignore=true"],
            mode="shadow",
            report_glob="**/target/surefire-reports/TEST-*.xml",
            selection=True,
        )
    if (root / "build.gradle").is_file() or (root / "build.gradle.kts").is_file():
        wrapper = root / ("gradlew.bat" if os.name == "nt" else "gradlew")
        prefix = ["{shadow}/" + wrapper.name] if wrapper.is_file() else None
        add(
            "gradle",
            "gradle",
            ["test", "--continue", "--offline"],
            mode="shadow",
            report_glob="**/build/test-results/test/*.xml",
            selection=True,
            prefix=prefix,
        )
    if (root / "go.mod").is_file():
        add(
            "go",
            "go",
            ["test", "-json", "./..."],
            report="go_json",
            selection=True,
            env={
                "GOPROXY": "off",
                "GOSUMDB": "off",
                "GOCACHE": "{state}/go-cache",
                "GOFLAGS": "-mod=readonly",
                "GOTOOLCHAIN": "local",
            },
        )
    if (root / "Cargo.toml").is_file():
        add(
            "cargo",
            "cargo",
            ["test", "--no-fail-fast", "--locked"],
            report="libtest",
            selection=True,
            env={
                "CARGO_TARGET_DIR": "{state}/cargo-target",
                "CARGO_NET_OFFLINE": "true",
                "RUSTUP_AUTO_INSTALL": "0",
            },
        )
    if (root / "CMakeLists.txt").is_file():
        cmake, ctest = resolve_tool("cmake"), resolve_tool("ctest")
        steps = [
            [
                *(cmake or ["cmake"]),
                "-S",
                "{root}",
                "-B",
                "{state}/cmake-build",
                "-DFETCHCONTENT_FULLY_DISCONNECTED=ON",
            ],
            [*(cmake or ["cmake"]), "--build", "{state}/cmake-build", "--config", "Debug"],
            [
                *(ctest or ["ctest"]),
                "--test-dir",
                "{state}/cmake-build",
                "--output-junit",
                "{junit}",
                "-C",
                "Debug",
            ],
        ]
        found.append(
            Adapter(
                "ctest",
                tuple(steps[-1]),
                python,
                steps=steps,
                mode="out_of_source",
                available=cmake is not None and ctest is not None,
                missing_tool="cmake" if cmake is None else "ctest" if ctest is None else None,
            )
        )
    lock = root / "Gemfile.lock"
    if lock.is_file() and "rspec_junit_formatter" in lock.read_text(
        encoding="utf-8", errors="replace"
    ):
        add(
            "rspec",
            "bundle",
            ["exec", "rspec", "--format", "RspecJunitFormatter", "--out", "{junit}"],
            env={"BUNDLE_FROZEN": "true", "BUNDLE_APP_CONFIG": "{state}/bundle"},
        )
    if any(root.glob("*.sln")) or any(root.glob("*.csproj")):
        add(
            "dotnet",
            "dotnet",
            [
                "test",
                "--no-restore",
                "--artifacts-path",
                "{state}/dotnet",
                "--logger",
                "trx;LogFileName={trx}",
                "--results-directory",
                "{state}/trx",
            ],
            report="trx",
        )
    return found


def detect_adapter(root: Path, config: TestConfig) -> Adapter | None:
    """Return the first available adapter for legacy callers."""
    return next((adapter for adapter in detect_adapters(root, config) if adapter.available), None)
