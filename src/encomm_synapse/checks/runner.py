"""Detect and run configured static checkers without writing into the target."""

from __future__ import annotations

import configparser
import contextlib
import json
import os
import re
import subprocess
import time
import tomllib
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from encomm_synapse import jobs, proc
from encomm_synapse.checks.parsers import parse, relative_path
from encomm_synapse.llm.config import load_config as load_llm_config
from encomm_synapse.llm.config import redact, secrets
from encomm_synapse.paths import db_path
from encomm_synapse.runner import adapters
from encomm_synapse.runner.run import RunLock, _kill_tree
from encomm_synapse.runner.shadow import sync_shadow
from encomm_synapse.store import Store


@dataclass(frozen=True)
class Checker:
    name: str
    tool: str
    prefix: list[str] | None
    args: list[str]
    mode: str = "in_place"
    env: dict[str, str] = field(default_factory=dict)
    regex: str | None = None
    timeout: float = 120.0

    @property
    def available(self) -> bool:
        return self.prefix is not None


def _config(state: Path) -> dict[str, Any]:
    try:
        data = json.loads((state / "checks.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _toml(root: Path) -> dict[str, Any]:
    try:
        with (root / "pyproject.toml").open("rb") as stream:
            value = tomllib.load(stream).get("tool", {})
            return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def detect(root: Path, state: Path) -> list[Checker]:
    """List configured checkers, including configured tools that are unavailable."""
    config, toml = _config(state), _toml(root)
    settings = config.get("checkers", {})
    settings = settings if isinstance(settings, dict) else {}
    timeout = config.get("timeout_s", 120)
    timeout = float(timeout) if isinstance(timeout, (int, float)) and timeout > 0 else 120.0
    found: list[Checker] = []

    def add(
        name: str,
        tool: str,
        args: list[str],
        *,
        mode: str = "in_place",
        env: dict[str, str] | None = None,
        regex: str | None = None,
        prefix: list[str] | None = None,
    ) -> None:
        option = settings.get(name, config.get(name, True))
        if option is False or isinstance(option, dict) and option.get("enabled") is False:
            return
        limit = option.get("timeout_s", timeout) if isinstance(option, dict) else timeout
        limit = float(limit) if isinstance(limit, (int, float)) and limit > 0 else timeout
        found.append(
            Checker(
                name,
                tool,
                prefix if prefix is not None else adapters.resolve_tool(tool),
                args,
                mode,
                env or {},
                regex,
                limit,
            )
        )

    if any((root / item).is_file() for item in ("ruff.toml", ".ruff.toml")) or "ruff" in toml:
        add(
            "ruff",
            "ruff",
            ["check", "--output-format", "json", "--cache-dir", "{state}/ruff-cache", "."],
        )
    ini = configparser.ConfigParser()
    with contextlib.suppress(configparser.Error):
        ini.read([root / "setup.cfg", root / "mypy.ini", root / ".mypy.ini"], encoding="utf-8")
    if (
        any((root / item).is_file() for item in ("mypy.ini", ".mypy.ini"))
        or "mypy" in toml
        or ini.has_section("mypy")
    ):
        files: Any = ini.get("mypy", "files", fallback=".")
        if isinstance(toml.get("mypy"), dict):
            files = toml["mypy"].get("files", files)
        if isinstance(files, str):
            files = [part.strip() for part in files.split(",") if part.strip()]
        if not isinstance(files, list) or not all(isinstance(item, str) for item in files):
            files = ["."]
        add(
            "mypy",
            "mypy",
            ["--cache-dir", "{state}/mypy-cache", "--output", "json", *files],
            env={"PYTHONDONTWRITEBYTECODE": "1"},
        )
    if (root / "pyrightconfig.json").is_file() or "pyright" in toml:
        add("pyright", "pyright", ["--outputjson"], env={"NODE_DISABLE_COMPILE_CACHE": "1"})
    npm_env = {
        "npm_config_offline": "true",
        "npm_config_cache": "{state}/npm-cache",
        "NODE_DISABLE_COMPILE_CACHE": "1",
    }
    if (root / "tsconfig.json").is_file():
        add(
            "tsc",
            "npx",
            [
                "--no-install",
                "tsc",
                "--noEmit",
                "--pretty",
                "false",
                "--incremental",
                "--tsBuildInfoFile",
                "{state}/tsbuildinfo",
            ],
            env=npm_env,
        )
    if any(root.glob(".eslintrc*")) or any(root.glob("eslint.config.*")):
        add("eslint", "npx", ["--no-install", "eslint", "-f", "json", "."], env=npm_env)
    if (root / "Cargo.toml").is_file():
        add(
            "cargo-check",
            "cargo",
            ["check", "--offline", "--locked", "--message-format", "json"],
            env={
                "CARGO_TARGET_DIR": "{state}/cargo-target",
                "CARGO_HOME": "{state}/cargo-home",
                "CARGO_NET_OFFLINE": "true",
                "RUSTUP_AUTO_INSTALL": "0",
            },
        )
    if (root / "go.mod").is_file():
        add(
            "go-vet",
            "go",
            ["vet", "./..."],
            env={
                "GOPROXY": "off",
                "GOSUMDB": "off",
                "GOCACHE": "{state}/go-cache",
                "GOMODCACHE": "{state}/go-mod-cache",
                "GOFLAGS": "-mod=readonly",
                "GOTOOLCHAIN": "local",
            },
        )
    if (root / "pom.xml").is_file():
        add(
            "javac",
            "mvn",
            ["-B", "-q", "-o", "-Dmaven.repo.local={state}/maven-repo", "compile"],
            mode="shadow",
        )
    elif (root / "build.gradle").is_file() or (root / "build.gradle.kts").is_file():
        wrapper = root / ("gradlew.bat" if os.name == "nt" else "gradlew")
        wrapper_prefix = adapters.resolve_tool(str(wrapper)) if wrapper.is_file() else None
        if wrapper_prefix and len(wrapper_prefix) == 1:
            wrapper_prefix = ["{shadow}/" + wrapper.name]
        add(
            "javac",
            "gradle",
            ["compileJava", "--offline"],
            mode="shadow",
            env={"GRADLE_USER_HOME": "{state}/gradle-home"},
            prefix=wrapper_prefix,
        )
    if any(root.glob("*.sln")) or any(root.glob("*.csproj")):
        add(
            "dotnet-build",
            "dotnet",
            ["build", "--no-restore", "--artifacts-path", "{state}/dotnet"],
            env={
                "DOTNET_CLI_HOME": "{state}/dotnet-home",
                "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
            },
        )
    if (root / "CMakeLists.txt").is_file():
        add("c-cpp", "cmake", ["--build", "{state}/cmake-build", "--config", "Debug"], mode="cmake")
    custom = config.get("custom", [])
    if isinstance(custom, list):
        for item in custom:
            if not isinstance(item, dict):
                continue
            name, command, regex = item.get("name"), item.get("command"), item.get("regex")
            if (
                isinstance(name, str)
                and isinstance(command, list)
                and command
                and all(isinstance(x, str) for x in command)
                and isinstance(regex, str)
            ):
                try:
                    compiled = re.compile(regex)
                    if not {"path", "line", "message"} <= set(compiled.groupindex):
                        continue
                except re.error:
                    continue
                add(name, command[0], command[1:], mode="shadow", regex=regex)
    return found


def _identity(row: dict[str, Any]) -> tuple[str, str, str, str]:
    return (str(row["checker"]), str(row["path"]), str(row.get("code") or ""), str(row["message"]))


Baselines = dict[str, tuple[int, frozenset[tuple[str, str, str]]]]


def _findings(conn: Any, checker: str, run_seq: int) -> list[list[str]]:
    """Identities (path, code, message) recorded for one checker run; lines are ignored."""
    rows = conn.execute(
        "SELECT path, code, message FROM diagnostics WHERE checker = ? AND run_seq = ?",
        (checker, run_seq),
    )
    unique = {(str(row[0]), str(row[1] or ""), str(row[2])) for row in rows}
    return [list(item) for item in sorted(unique)]


def _baselines(store: Store, *, reset: bool = False) -> Baselines:
    """Return each checker's baseline: the run it was taken from and the findings it holds.

    A baseline is created from the checker's latest completed run when none exists, when
    the user resets it, or when an older SYNAPSE recorded one without its findings (such a
    baseline can point at a run whose rows no longer match, so it is taken again).
    """
    conn = store._db()
    conn.execute("BEGIN IMMEDIATE")
    try:
        events = store.events_since(0)
        baselines: Baselines = {}
        legacy: set[str] = set()
        completed: dict[str, int] = {}
        for event in events:
            if event.type == "checks.baseline":
                findings = event.payload.get("findings")
                for name, seq in event.payload.get("checkers", {}).items():
                    if isinstance(findings, dict) and isinstance(findings.get(name), list):
                        identities = frozenset(
                            (str(item[0]), str(item[1]), str(item[2]))
                            for item in findings[name]
                            if isinstance(item, list) and len(item) == 3
                        )
                        baselines[name] = (int(seq), identities)
                        legacy.discard(name)
                    else:
                        legacy.add(name)
            elif event.type == "checks.finished":
                for name, info in event.payload.get("checkers", {}).items():
                    if info.get("complete"):
                        completed[name] = event.seq
        updates = {
            name: seq
            for name, seq in completed.items()
            if reset or name not in baselines or name in legacy
        }
        if updates:
            snapshot = {name: _findings(conn, name, seq) for name, seq in updates.items()}
            conn.execute(
                "INSERT INTO events (ts, type, payload) VALUES (?, ?, ?)",
                (
                    datetime.now(UTC).isoformat(),
                    "checks.baseline",
                    json.dumps({"checkers": updates, "findings": snapshot}),
                ),
            )
            for name, seq in updates.items():
                baselines[name] = (
                    seq,
                    frozenset((item[0], item[1], item[2]) for item in snapshot[name]),
                )
        conn.commit()
        return baselines
    except Exception:
        conn.rollback()
        raise


def reset_baseline(state: Path) -> dict[str, int]:
    """Treat each checker's latest completed snapshot as its new baseline."""
    with Store(db_path(state)) as store:
        return {name: seq for name, (seq, _) in _baselines(store, reset=True).items()}


def current(state: Path, path: str | None = None) -> list[dict[str, Any]]:
    """Return current diagnostics, including their first sequence and baseline status."""
    with Store(db_path(state)) as store:
        baselines = _baselines(store)
        events = [event for event in store.events_since(0) if event.type == "checks.finished"]
        rows = [
            dict(row)
            for row in store._db().execute(
                "SELECT * FROM diagnostics ORDER BY run_seq, checker, path, line"
            )
        ]
    latest: dict[str, int] = {}
    first: dict[tuple[str, str, str, str], int] = {}
    for event in events:
        for name, info in event.payload.get("checkers", {}).items():
            if not info.get("complete"):
                continue
            latest[name] = event.seq
            for item in info.get("fixed", []):
                first.pop(_identity(item), None)
            for item in info.get("new", []):
                first[_identity(item)] = event.seq
    result = []
    for row in rows:
        if latest.get(row["checker"]) != row["run_seq"] or (
            path is not None and row["path"] != path
        ):
            continue
        first_seq = first.get(_identity(row))
        if first_seq is None:
            first_seq = int(row["run_seq"])
        base_seq, base_findings = baselines.get(row["checker"], (0, frozenset()))
        identity = (str(row["path"]), str(row.get("code") or ""), str(row["message"]))
        result.append(
            {
                **row,
                "first_seq": first_seq,
                "baseline": identity in base_findings and first_seq <= base_seq,
            }
        )
    return result


def _execute(
    command: list[str], cwd: Path, env: dict[str, str], timeout: float
) -> tuple[bytes, bytes, int]:
    process = proc.popen(
        command,
        long_job=True,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=os.name != "nt",
    )
    jobs.register(process, Path(env["TMP"]))
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(process)
        process.communicate()
        raise
    finally:
        jobs.unregister(process)
    assert process.returncode is not None
    return stdout, stderr, process.returncode


def run(
    root: Path, state: Path, timeout: float | None = None, config_dir: Path | None = None
) -> dict[str, Any]:
    """Run configured checkers serially under the shared test lock and append one event."""
    root, state = root.resolve(), state.resolve()
    if state.is_relative_to(root):
        raise ValueError("checker state directory must be outside the target")
    checkers = detect(root, state)
    configured_codes = _config(state).get("ruff_error_codes")
    ruff_error_codes = (
        configured_codes
        if isinstance(configured_codes, list)
        and all(isinstance(code, str) for code in configured_codes)
        else None
    )
    if not checkers:
        return {"checkers": {}}
    state.mkdir(parents=True, exist_ok=True)
    lock = RunLock(
        state, "checks-" + uuid.uuid4().hex[:16], max(1200.0, sum(c.timeout for c in checkers))
    )
    lock.acquire()
    try:
        try:
            hidden = secrets(load_llm_config(config_dir))
        except (OSError, ValueError):
            hidden = []
        prior = current(state)
        with Store(db_path(state)) as store:
            nodes = store.nodes()
        results: dict[str, Any] = {}
        pending: dict[str, list[dict[str, Any]]] = {}
        deadline = time.monotonic() + timeout if timeout is not None else None
        for checker in checkers:
            safe_name = redact(checker.name, hidden)
            if not checker.available:
                results[safe_name] = {
                    "complete": False,
                    "error": "tool not found",
                    "new": [],
                    "fixed": [],
                }
                continue
            remaining = (
                checker.timeout
                if deadline is None
                else min(checker.timeout, deadline - time.monotonic())
            )
            if remaining <= 0:
                results[safe_name] = {
                    "complete": False,
                    "error": "timeout",
                    "new": [],
                    "fixed": [],
                }
                continue
            shadow = sync_shadow(root, state) if checker.mode == "shadow" else None
            cwd = shadow or root
            env = {
                key: value
                for key, value in os.environ.items()
                if not any(secret in value for secret in hidden)
            }
            env.update(
                {key: value.replace("{state}", str(state)) for key, value in checker.env.items()}
            )
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            temporary = state / "check-tmp"
            temporary.mkdir(parents=True, exist_ok=True)
            env.update(
                {
                    "TEMP": str(temporary),
                    "TMP": str(temporary),
                    "TMPDIR": str(temporary),
                    "XDG_CACHE_HOME": str(state / "cache"),
                }
            )
            args = [arg.replace("{state}", str(state)) for arg in checker.args]
            prefix = [part.replace("{shadow}", str(shadow)) for part in checker.prefix or []]
            command = [*prefix, *args]
            # The target interpreter supplies mypy; fake prefixes can stand in for it.
            if checker.name == "mypy" and len(checker.prefix or []) == 1:
                command = [adapters.python_for(root), "-m", "mypy", *args]
            started = time.monotonic()
            stdout = b""
            try:
                if checker.mode == "cmake":
                    configure = [
                        *(checker.prefix or []),
                        "-S",
                        str(root),
                        "-B",
                        str(state / "cmake-build"),
                        "-DFETCHCONTENT_FULLY_DISCONNECTED=ON",
                    ]
                    prep_out, prep_err, prep_code = _execute(configure, root, env, remaining)
                    if prep_code:
                        output, code = prep_out + prep_err, prep_code
                    else:
                        remaining = max(0.01, remaining - (time.monotonic() - started))
                        stdout, stderr, code = _execute(command, cwd, env, remaining)
                        output = stdout + b"\n" + stderr
                else:
                    stdout, stderr, code = _execute(command, cwd, env, remaining)
                    output = stdout + b"\n" + stderr
                text = output.decode("utf-8", "replace")
                if checker.name == "mypy" and "unrecognized arguments: --output" in text:
                    args = [arg for arg in args if arg not in {"--output", "json"}]
                    remaining = max(0.01, remaining - (time.monotonic() - started))
                    stdout, stderr, code = _execute([*command[:3], *args], cwd, env, remaining)
                    text = (stdout + b"\n" + stderr).decode("utf-8", "replace")
                parsed = parse(checker.name, text, checker.regex, ruff_error_codes)
                if not parsed and stdout:
                    parsed = parse(
                        checker.name,
                        stdout.decode("utf-8", "replace"),
                        checker.regex,
                        ruff_error_codes,
                    )
                rows: list[dict[str, Any]] = []
                for item in parsed:
                    rel = relative_path(item["path"], root, shadow)
                    if rel is None:
                        continue
                    candidates = [
                        n
                        for n in nodes
                        if n.path == rel and n.start_line <= item["line"] <= n.end_line
                    ]
                    node = max(
                        candidates,
                        key=lambda n: (n.kind != "file", n.start_line, -n.end_line),
                        default=None,
                    )
                    if node is None:
                        node = next((n for n in nodes if n.path == rel and n.kind == "file"), None)
                    rows.append(
                        {
                            **item,
                            "checker": safe_name,
                            "path": redact(rel, hidden),
                            "message": redact(item["message"], hidden),
                            "code": redact(item["code"], hidden) if item["code"] else None,
                            "node_id": redact(node.id, hidden) if node else None,
                        }
                    )
                # Nonzero with no parsed diagnostics is a tool error, not a clean check.
                complete = code == 0 or bool(rows)
                before = {_identity(row): row for row in prior if row["checker"] == safe_name}
                after = {_identity(row): row for row in rows}
                results[safe_name] = {
                    "complete": complete,
                    "errors": sum(row["severity"] == "error" for row in rows),
                    "warnings": sum(row["severity"] == "warning" for row in rows),
                    "exit_code": code,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                    "new": [after[key] for key in sorted(after.keys() - before.keys())]
                    if complete
                    else [],
                    "fixed": [before[key] for key in sorted(before.keys() - after.keys())]
                    if complete
                    else [],
                }
                if complete:
                    pending[safe_name] = rows
            except (OSError, subprocess.TimeoutExpired) as exc:
                results[safe_name] = {
                    "complete": False,
                    "error": "timeout"
                    if isinstance(exc, subprocess.TimeoutExpired)
                    else "could not start tool",
                    "new": [],
                    "fixed": [],
                }
        with Store(db_path(state)) as store:
            conn = store._db()
            cursor = conn.execute(
                "INSERT INTO events (ts, type, payload) VALUES (?, ?, ?)",
                (
                    datetime.now(UTC).isoformat(),
                    "checks.finished",
                    json.dumps({"checkers": results}),
                ),
            )
            seq = cursor.lastrowid
            if seq is None:
                raise RuntimeError("event sequence missing")
            for rows in pending.values():
                conn.executemany(
                    "INSERT INTO diagnostics (run_seq, checker, path, line, col, severity, "
                    "code, message, node_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            seq,
                            row["checker"],
                            row["path"],
                            row["line"],
                            row["col"],
                            row["severity"],
                            row["code"],
                            row["message"],
                            row["node_id"],
                        )
                        for row in rows
                    ],
                )
            conn.commit()
            _baselines(store)
        return {"seq": seq, "checkers": results}
    finally:
        lock.release()
