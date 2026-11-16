"""Apply an untrusted patch only in an isolated copy and measure test outcomes."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import subprocess
import time
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

from encomm_synapse.analysis import current_test_state, is_test_node, select_tests
from encomm_synapse.diagnosis.patching import (
    apply_diff,
    apply_edits,
    canonical_diff,
    normalize_patch,
)
from encomm_synapse.diagnosis.work import _safe_path, backup_state, mark_dirty, restore, sync
from encomm_synapse.graph.indexer import SKIP_DIRS, Indexer
from encomm_synapse.paths import db_path
from encomm_synapse.runner import adapters
from encomm_synapse.runner.adapters import TestConfig, save_config
from encomm_synapse.runner.run import RunBusyError, RunLock, TestRunner
from encomm_synapse.store import Store


def _test_path(path: str) -> bool:
    pure = PurePosixPath(path)
    name = pure.name.lower()
    parts = {part.lower() for part in pure.parts[:-1]}
    return bool(
        parts & {"test", "tests", "__tests__", "spec", "specs"}
        or name == "conftest.py"
        or name.startswith("test_")
        or name.endswith(
            (
                "_test.py",
                "_test.go",
                "_test.rb",
                "_spec.rb",
                "test.java",
                "tests.java",
                "test.kt",
                "tests.cs",
            )
        )
        or ".test." in name
        or ".spec." in name
    )


def patch_paths(patch: str) -> list[str] | None:
    """Parse a conservative subset of Git unified diffs; reject ambiguous paths and symlinks."""
    if not patch.strip() or "GIT binary patch" in patch or " mode 120000" in patch:
        return None
    if "diff --git " not in patch:
        lines = patch.splitlines()
        headers: list[str] = []
        for index, line in enumerate(lines[:-1]):
            if not line.startswith("--- ") or not lines[index + 1].startswith("+++ "):
                continue
            old = line[4:].split("\t", 1)[0]
            new = lines[index + 1][4:].split("\t", 1)[0]
            path = old[2:] if old.startswith("a/") else new[2:] if new.startswith("b/") else ""
            if (
                not path
                or old not in {"a/" + path, "/dev/null"}
                or new
                not in {
                    "b/" + path,
                    "/dev/null",
                }
            ):
                return None
            headers.extend([f"diff --git a/{path} b/{path}", line, lines[index + 1]])
        if not headers:
            return None
        return patch_paths("\n".join(headers))
    paths: list[str] = []
    current: str | None = None
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            match = re.fullmatch(r"diff --git a/([^\s]+) b/([^\s]+)", line)
            if match is None or match.group(1) != match.group(2):
                return None
            current = match.group(1)
            pure = PurePosixPath(current)
            if (
                pure.is_absolute()
                or ".." in pure.parts
                or ".git" in (part.lower() for part in pure.parts)
                or "\\" in current
                or ":" in current
            ):
                return None
            paths.append(current)
        elif line.startswith(("--- ", "+++ ")):
            name = line[4:].split("\t", 1)[0]
            if current is None or name not in {"a/" + current, "b/" + current, "/dev/null"}:
                return None
        elif line.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
            return None
    return paths or None


def _source_snapshot(root: Path, paths: list[str]) -> dict[str, bytes | None]:
    """Read affected source bytes, rejecting paths replaced by symlinks."""
    result: dict[str, bytes | None] = {}
    for name in paths:
        relative = PurePosixPath(name)
        path = root / name
        if not path.resolve().is_relative_to(root) or any(
            root.joinpath(*relative.parts[:index]).is_symlink()
            for index in range(1, len(relative.parts) + 1)
        ):
            raise ValueError("target changed during verification")
        result[name] = path.read_bytes() if path.is_file() else None
    return result


def _repro_path(root: Path, path: str, nodes: list[Any]) -> str:
    """Validate a new test path without creating anything in the observed tree."""
    if "\\" in path or ":" in path:
        raise ValueError("reproduction path must be a relative POSIX path")
    pure = PurePosixPath(path)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts or ".git" in pure.parts:
        raise ValueError("unsafe reproduction path")
    name = pure.name.lower()
    valid_name = (
        name.startswith("test_")
        and name.endswith((".py", ".rb"))
        or name.endswith(("_test.py", "_test.go", "_test.rb", "_spec.rb", "test.java", "tests.cs"))
        or ".test." in name
        or ".spec." in name
    )
    if not valid_name:
        raise ValueError("reproduction file must have a test filename")
    destination = _safe_path(root, path)
    if destination.exists() or destination.is_symlink():
        raise ValueError("reproduction file already exists")
    test_dirs = {PurePosixPath(node.path).parent for node in nodes if _test_path(node.path)}
    for directory, names, _files in os.walk(root, followlinks=False):
        folder = Path(directory)
        names[:] = [
            name for name in names if name not in SKIP_DIRS and not (folder / name).is_symlink()
        ]
        for name in names:
            if name.lower() in {"test", "tests", "__tests__", "spec", "specs"}:
                test_dirs.add(PurePosixPath((folder / name).relative_to(root).as_posix()))
    parent = pure.parent
    if test_dirs:
        if not destination.parent.is_dir() or not any(
            parent == item or item in parent.parents for item in test_dirs
        ):
            raise ValueError("reproduction file must be inside an existing test directory")
    elif parent != PurePosixPath("tests"):
        raise ValueError("reproduction file must be inside tests/")
    return pure.as_posix()


def _prepare_js_dependencies(
    root: Path, work: Path, secrets: tuple[str, ...], deadline: float
) -> None:
    """Copy local JavaScript dependencies into the work tree without links back to the target."""
    source, destination = root / "node_modules", work / "node_modules"
    if (
        destination.is_symlink()
        or destination.is_junction()
        or not destination.resolve().is_relative_to(work)
    ):
        raise ValueError("unsafe dependency copy")
    if destination.exists():
        shutil.rmtree(destination)
    if not source.exists():
        return
    if source.is_symlink() or source.is_junction() or not source.is_dir():
        raise ValueError("unsupported dependency directory")
    for folder, names, files in os.walk(source, followlinks=False):
        for name in [*names, *files]:
            entry = Path(folder) / name
            if entry.is_junction():
                raise ValueError("dependency junction cannot be copied safely")
            if entry.is_symlink():
                link = Path(os.readlink(entry))
                if link.is_absolute() or not entry.resolve().is_relative_to(root):
                    raise ValueError("dependency link leaves the work copy")
        if time.monotonic() >= deadline:
            raise TimeoutError("verification time budget exceeded")

    needles = [value.encode("utf-8") for value in secrets if value]

    def copy_file(src: str, dst: str) -> str:
        if time.monotonic() >= deadline:
            raise TimeoutError("verification time budget exceeded")
        if needles:
            data = Path(src).read_bytes()
            if any(needle in data for needle in needles):
                raise ValueError("target contains configured credentials")
        return str(shutil.copy2(src, dst))

    try:
        shutil.copytree(source, destination, symlinks=True, copy_function=copy_file)
    except shutil.Error as exc:
        raise ValueError("could not copy JavaScript dependencies safely") from exc
    for folder, names, files in os.walk(destination, followlinks=False):
        for name in [*names, *files]:
            entry = Path(folder) / name
            if entry.is_junction() or (
                entry.is_symlink() and not entry.resolve().is_relative_to(work)
            ):
                raise ValueError("dependency link leaves the work copy")


def _verify_patch(
    root: Path,
    state: Path,
    directory: Path,
    role: str,
    round_number: int,
    patch: str,
    *,
    timeout: float,
    keep_work: bool = False,
    secret_values: tuple[str, ...] = (),
    edits: list[dict[str, str]] | None = None,
    failure_ids: set[str] | None = None,
    runtime_root: str | None = None,
    repro_test: dict[str, str] | None = None,
    timings: dict[str, int],
) -> dict[str, Any]:
    """Return a verdict backed by selected tests, never applying a patch to the target."""
    deadline = time.monotonic() + timeout
    root, state = root.resolve(), state.resolve()
    if state.is_relative_to(root):
        return {"verdict": "unverified", "output": "state directory is inside target"}
    if edits is not None:
        if not edits:
            return {"verdict": "empty", "output": ""}
        edit_paths: list[str] = []
        for edit in edits:
            path = edit["path"]
            parsed = patch_paths(f"diff --git a/{path} b/{path}\n")
            if parsed is None:
                return {"verdict": "does_not_apply", "output": "unsupported or unsafe path"}
            edit_paths.extend(parsed)
        paths: list[str] | None = edit_paths
    else:
        if not patch.strip():
            return {"verdict": "empty", "output": ""}
        patch = normalize_patch(patch)
        paths = patch_paths(patch)
    if paths is None:
        return {"verdict": "does_not_apply", "output": "unsupported or unsafe diff"}
    with Store(db_path(state)) as store:
        nodes = store.nodes()
        baseline = store.test_statuses()
    known_test_paths = {node.path for node in nodes if is_test_node(node)}
    if any(_test_path(path) or path in known_test_paths for path in paths):
        return {"verdict": "rejected_test_edit", "output": "patch touches a test file"}
    repro_name: str | None = None
    repro_content = ""
    if repro_test is not None:
        if not isinstance(repro_test.get("path"), str) or not isinstance(
            repro_test.get("content"), str
        ):
            return {"verdict": "rejected_repro_test", "output": "invalid reproduction test"}
        try:
            repro_name = _repro_path(root, repro_test["path"], nodes)
        except (KeyError, ValueError) as exc:
            return {"verdict": "rejected_repro_test", "output": str(exc)}
        if any(secret in repro_test.get("content", "") for secret in secret_values if secret):
            return {
                "verdict": "unverified",
                "output": "reproduction contains configured credentials",
            }
        repro_content = repro_test["content"]
    git = adapters.resolve_tool("git")
    if not git:
        return {"verdict": "unverified", "output": "git not found"}
    directory = directory.resolve()
    for name in paths:
        source = root / name
        if not source.resolve().is_relative_to(root) or any(
            (root.joinpath(*PurePosixPath(name).parts[:index])).is_symlink()
            for index in range(1, len(PurePosixPath(name).parts) + 1)
        ):
            return {
                "verdict": "does_not_apply",
                "output": "path contains a symlink or escapes target",
            }
    if directory == root or directory.is_relative_to(root):
        return {"verdict": "unverified", "output": "diagnosis directory is inside target"}
    if role not in {"a", "b", "arbiter"} or round_number < 0:
        return {"verdict": "unverified", "output": "invalid verification identity"}
    base = state / "work"
    work, work_meta = base / role, base / f"{role}-state"
    work_state = work_meta / "runs" / uuid.uuid4().hex
    for candidate in (
        base,
        work,
        work_meta,
        work_meta / "runs",
        work_state,
        base / "locks",
        base / "locks" / role,
    ):
        if candidate.is_symlink() or not candidate.resolve().is_relative_to(state):
            return {"verdict": "unverified", "output": "unsafe work directory"}
    lock = RunLock(base / "locks" / role, uuid.uuid4().hex, timeout)
    try:
        lock.acquire()
    except RunBusyError:
        return {"verdict": "unverified", "output": "verification role is already in use"}
    try:
        copy_started = time.perf_counter()
        try:
            work.mkdir(parents=True, exist_ok=True)
            work_meta.mkdir(parents=True, exist_ok=True)
            restore(root, work, work_meta, secret_values)
            sync(root, work, work_meta, secret_values)
            backup_state(state, work_state)
        finally:
            timings["copy_ms"] = int((time.perf_counter() - copy_started) * 1000)
        if time.monotonic() >= deadline:
            return {"verdict": "unverified", "output": "verification time budget exceeded"}
        original_sources = _source_snapshot(root, paths)
        if _source_snapshot(work, paths) != original_sources:
            return {"verdict": "unverified", "output": "target changed during synchronization"}
        for path in paths:
            target = (work / path).resolve()
            if not target.is_relative_to(work):
                return {"verdict": "does_not_apply", "output": "diff path escapes work copy"}
        mark_dirty(work_meta, [*paths, *([repro_name] if repro_name else [])])
        repro_adapter: str | None = None
        extra = [work, *([work / "src"] if (work / "src").is_dir() else [])]
        if repro_name:
            destination = _safe_path(work, repro_name)
            if destination.exists() or destination.is_symlink():
                return {
                    "verdict": "rejected_repro_test",
                    "output": "reproduction file already exists",
                }
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(repro_content, encoding="utf-8", newline="\n")
            suffix = PurePosixPath(repro_name).suffix.lower()
            choices = (
                {"pytest"}
                if suffix == ".py"
                else {"vitest", "jest"}
                if suffix in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
                else set()
            )
            available = [
                adapter.name
                for adapter in adapters.detect_adapters(work, TestConfig())
                if adapter.available and adapter.name in choices
            ]
            if not available:
                return {
                    "verdict": "repro_unsupported",
                    "output": "no single-file runner for reproduction",
                }
            repro_adapter = available[0]
            if repro_adapter in {"vitest", "jest"}:
                try:
                    _prepare_js_dependencies(root, work, secret_values, deadline)
                except TimeoutError:
                    return {"verdict": "unverified", "output": "verification time budget exceeded"}
                except (OSError, ValueError) as exc:
                    if str(exc) == "target contains configured credentials":
                        raise
                    return {"verdict": "repro_unsupported", "output": str(exc)}
            Indexer(work, work_state).index_files([repro_name])
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {"verdict": "unverified", "output": "verification time budget exceeded"}
            save_config(work_state, TestConfig(timeout_s=remaining, rerun_failed=0))
            repro_started = time.perf_counter()
            repro_before = TestRunner(
                work,
                work_state,
                extra_pythonpath=extra,
                adapter_names=[repro_adapter],
                excluded_env_values=secret_values,
            ).run(trigger="diagnosis-repro-before", selection=[repro_name])
            timings["tests_ms"] += int((time.perf_counter() - repro_started) * 1000)
            if destination.read_text(encoding="utf-8") != repro_content.replace("\r\n", "\n"):
                return {
                    "verdict": "unverified",
                    "output": "reproduction changed during the test run",
                }
            if (
                repro_before.error
                or repro_before.totals.get("errors", 0)
                or not repro_before.totals.get("tests", 0)
            ):
                return {
                    "verdict": "unverified",
                    "output": repro_before.error or "reproduction did not run cleanly",
                }
            if not repro_before.totals.get("failed", 0):
                return {
                    "verdict": "repro_not_failing",
                    "output": "reproduction passed before the patch",
                }
            if _source_snapshot(work, paths) != original_sources:
                return {"verdict": "unverified", "output": "source changed during reproduction"}
        try:
            if edits is not None:
                apply_edits(work, edits)
                strategy = "edits"
            else:
                strategy = apply_diff(work, git, patch, deadline)
                for name in paths:
                    original = root / name
                    target = work / name
                    if original.is_file() and target.is_file():
                        before = original.read_bytes()
                        if b"\r\n" in before and b"\n" not in before.replace(b"\r\n", b""):
                            after_bytes = target.read_bytes().replace(b"\r\n", b"\n")
                            target.write_bytes(after_bytes.replace(b"\n", b"\r\n"))
            canonical = canonical_diff(root, work, paths)
            patched_sources = _source_snapshot(work, paths)
            if _source_snapshot(root, paths) != original_sources:
                return {"verdict": "unverified", "output": "target changed during verification"}
        except (ValueError, UnicodeError) as exc:
            return {"verdict": "does_not_apply", "output": str(exc)}
        artifact = {"patch": canonical, "apply_strategy": strategy}
        changed = [node.id for node in nodes if node.path in paths and node.kind != "file"]
        all_failing = {str(item["test_id"]) for item in current_test_state(state).failures}
        failing = all_failing if failure_ids is None else all_failing & failure_ids
        if runtime_root is not None:
            selected = select_tests(state, [runtime_root]).test_ids
            failing = all_failing & set(selected)
        else:
            selected = sorted(failing | set(select_tests(state, changed).test_ids))
        if repro_name:
            failing = all_failing
            selected = sorted(set(selected) | failing)
        if (not selected or (not failing and runtime_root is None)) and not repro_name:
            return {
                "verdict": "unverified",
                "output": "no previously failing tests are known",
                **artifact,
            }
        index_started = time.perf_counter()
        try:
            Indexer(work, work_state).index_files(paths)
        finally:
            timings["index_ms"] = int((time.perf_counter() - index_started) * 1000)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {
                "verdict": "unverified",
                "output": "verification time budget exceeded",
                **artifact,
            }
        save_config(work_state, TestConfig(timeout_s=remaining))
        repro_passed = False
        if repro_name and repro_adapter:
            save_config(work_state, TestConfig(timeout_s=remaining, rerun_failed=0))
            repro_started = time.perf_counter()
            repro_after = TestRunner(
                work,
                work_state,
                extra_pythonpath=extra,
                adapter_names=[repro_adapter],
                excluded_env_values=secret_values,
            ).run(trigger="diagnosis-repro-after", selection=[repro_name])
            timings["tests_ms"] += int((time.perf_counter() - repro_started) * 1000)
            if _safe_path(work, repro_name).read_text(encoding="utf-8") != repro_content.replace(
                "\r\n", "\n"
            ):
                return {
                    "verdict": "unverified",
                    "output": "reproduction changed during the test run",
                    **artifact,
                }
            if _source_snapshot(work, paths) != patched_sources:
                return {
                    "verdict": "unverified",
                    "output": "patched source changed during reproduction",
                }
            if (
                repro_after.error
                or not repro_after.totals.get("tests", 0)
                or repro_after.totals.get("skipped", 0)
            ):
                return {
                    "verdict": "unverified",
                    "output": repro_after.error or "reproduction did not complete",
                    **artifact,
                }
            repro_passed = not (
                repro_after.totals.get("failed", 0) or repro_after.totals.get("errors", 0)
            )
            if not repro_passed:
                return {
                    "verdict": "no_effect",
                    "output": "reproduction still fails after the patch",
                    **artifact,
                }
        if not selected:
            if _source_snapshot(root, [*paths, *([repro_name] if repro_name else [])]) != {
                **original_sources,
                **({repro_name: None} if repro_name else {}),
            }:
                return {"verdict": "unverified", "output": "target changed during verification"}
            return {
                "verdict": "fixed_with_repro",
                "output": "reproduction failed before and passed after",
                **artifact,
            }
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {
                "verdict": "unverified",
                "output": "verification time budget exceeded",
                **artifact,
            }
        save_config(work_state, TestConfig(timeout_s=remaining))
        tests_started = time.perf_counter()
        try:
            summary = TestRunner(
                work, work_state, extra_pythonpath=extra, excluded_env_values=secret_values
            ).run(trigger="diagnosis", selection=selected)
        finally:
            timings["tests_ms"] += int((time.perf_counter() - tests_started) * 1000)
        with Store(db_path(work_state)) as store:
            after = store.test_statuses_for_run(summary.run_id)
        if _source_snapshot(work, paths) != patched_sources:
            return {
                "verdict": "unverified",
                "output": "patched source changed during selected tests",
            }
        if repro_name and _safe_path(work, repro_name).read_text(
            encoding="utf-8"
        ) != repro_content.replace("\r\n", "\n"):
            return {"verdict": "unverified", "output": "reproduction changed during selected tests"}
        if _source_snapshot(root, [*paths, *([repro_name] if repro_name else [])]) != {
            **original_sources,
            **({repro_name: None} if repro_name else {}),
        }:
            return {"verdict": "unverified", "output": "target changed during verification"}
        # Several parameterized cases can map to one graph test ID. A later passing
        # case must not hide a failure from another case in the same run.
        for failure in summary.failures:
            test_id = failure.get("test_id")
            if isinstance(test_id, str):
                after[test_id] = "failed"
        log_path = work_state / f"test-{summary.run_id}.log"
        output = (
            log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
            if log_path.is_file()
            else ""
        )
        if summary.error or any(test_id not in after for test_id in selected):
            return {
                "verdict": "unverified",
                "output": summary.error or "selected tests did not all run",
                "test_output": output,
                **artifact,
            }
        if any(after[test_id] not in {"passed", "failed", "error"} for test_id in selected):
            return {
                "verdict": "unverified",
                "output": "selected tests did not all produce a pass or failure",
                "test_output": output,
                **artifact,
            }
        bad = {test_id for test_id in selected if after[test_id] in {"failed", "error"}}
        regressions = {test_id for test_id in bad if baseline.get(test_id) == "passed"}
        fixed = {test_id for test_id in failing if after.get(test_id) == "passed"}
        if regressions:
            verdict = "regressed"
        elif repro_passed and fixed == failing and not (bad - all_failing):
            verdict = "fixed_with_repro"
        elif runtime_root is not None and not failing:
            verdict = "unverified"
        elif fixed == failing and not (bad - all_failing):
            verdict = "fixed"
        elif fixed:
            verdict = "partial"
        else:
            verdict = "no_effect"
        return {
            "verdict": verdict,
            "output": output,
            "tests": selected,
            "patch": canonical,
            "apply_strategy": strategy,
        }
    except (OSError, sqlite3.Error, subprocess.SubprocessError, ValueError) as exc:
        if str(exc) == "target contains configured credentials" and work.exists():
            shutil.rmtree(work)
        return {"verdict": "unverified", "output": str(exc)}
    finally:
        try:
            if not keep_work and work.is_dir() and work_meta.is_dir():
                cleanup_started = time.perf_counter()
                try:
                    restore(root, work, work_meta, secret_values)
                    sync(root, work, work_meta, secret_values)
                except ValueError as exc:
                    if str(exc) == "target contains configured credentials":
                        shutil.rmtree(work)
                    raise
                finally:
                    timings["copy_ms"] += int((time.perf_counter() - cleanup_started) * 1000)
        finally:
            lock.release()


def verify_patch(
    root: Path,
    state: Path,
    directory: Path,
    role: str,
    round_number: int,
    patch: str,
    *,
    timeout: float,
    keep_work: bool = False,
    secret_values: tuple[str, ...] = (),
    edits: list[dict[str, str]] | None = None,
    failure_ids: set[str] | None = None,
    runtime_root: str | None = None,
    repro_test: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Return a verdict and timings for a patch tested only in a work copy."""
    timings = {"copy_ms": 0, "index_ms": 0, "tests_ms": 0}
    try:
        result = _verify_patch(
            root,
            state,
            directory,
            role,
            round_number,
            patch,
            timeout=timeout,
            keep_work=keep_work,
            secret_values=secret_values,
            edits=edits,
            failure_ids=failure_ids,
            runtime_root=runtime_root,
            repro_test=repro_test,
            timings=timings,
        )
    except (OSError, sqlite3.Error, subprocess.SubprocessError, ValueError) as exc:
        result = {"verdict": "unverified", "output": str(exc)}
    return {**result, **timings}
