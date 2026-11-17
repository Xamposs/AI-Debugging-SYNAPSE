"""Follow local logs and collect grouped, mapped runtime errors."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from encomm_synapse import jobs, proc
from encomm_synapse.llm.config import load_config as load_llm_config
from encomm_synapse.llm.config import redact, secrets
from encomm_synapse.paths import db_path
from encomm_synapse.runner import adapters
from encomm_synapse.runner.frames import extract_frames
from encomm_synapse.runner.run import _normalise_frame
from encomm_synapse.store import Store


def load_config(state: Path) -> dict[str, Any]:
    try:
        value = json.loads((state / "runtime.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    logs = value.get("logs", [])
    command = value.get("command", [])
    return {
        "logs": [v for v in logs if isinstance(v, str)] if isinstance(logs, list) else [],
        "command": [v for v in command if isinstance(v, str)] if isinstance(command, list) else [],
    }


def save_config(root: Path, state: Path, config: dict[str, Any]) -> dict[str, Any]:
    if state.resolve().is_relative_to(root.resolve()):
        raise ValueError("runtime state directory must be outside the target")
    logs, command = config.get("logs", []), config.get("command", [])
    if not isinstance(logs, list) or not all(isinstance(item, str) for item in logs):
        raise ValueError("logs must be a list of paths")
    if not isinstance(command, list) or not all(isinstance(item, str) for item in command):
        raise ValueError("command must be a list of arguments")
    result = {"logs": logs, "command": command}
    state.mkdir(parents=True, exist_ok=True)
    (state / "runtime.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return result


class LogFollower:
    """Poll an existing file from its end and detect replacement or truncation."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.identity: tuple[int, int] | None = None
        self.offset = 0
        self.partial = b""
        self.anchor = b""
        try:
            stat = path.stat()
            self.identity = (stat.st_dev, stat.st_ino)
            self.offset = stat.st_size
            with path.open("rb") as stream:
                stream.seek(max(0, self.offset - 64))
                self.anchor = stream.read(64)
        except OSError:
            pass

    def poll(self) -> list[str]:
        try:
            stat = self.path.stat()
            identity = (stat.st_dev, stat.st_ino)
            if self.identity != identity or stat.st_size < self.offset:
                self.offset = 0
                self.partial = b""
                self.anchor = b""
            self.identity = identity
            with self.path.open("rb") as stream:
                if self.anchor:
                    stream.seek(self.offset - len(self.anchor))
                    if stream.read(len(self.anchor)) != self.anchor:
                        self.offset = 0
                        self.partial = b""
                stream.seek(self.offset)
                chunk = stream.read()
                self.offset = stream.tell()
                stream.seek(max(0, self.offset - 64))
                self.anchor = stream.read(64)
        except OSError:
            self.identity = None
            self.offset = 0
            self.partial = b""
            self.anchor = b""
            return []
        pieces = (self.partial + chunk).split(b"\n")
        self.partial = pieces.pop()
        return [item.rstrip(b"\r").decode("utf-8", "replace") for item in pieces]


_PY_END = re.compile(r"^(?P<type>(?:[A-Za-z_]\w*\.)*[A-Z]\w*)(?::\s*(?P<message>.*))?$")
_JS_START = re.compile(r"^(?P<type>(?:[\w.]*Error|Exception))(?::\s*(?P<message>.*))?$")
_JAVA_START = re.compile(
    r"^(?:Exception in thread\s+\S+\s+|Caused by:\s*)(?P<type>[\w.$]+)(?::\s*(?P<message>.*))?"
)
_DOTNET_START = re.compile(
    r"^(?:Unhandled exception\.\s*)?(?P<type>[\w.]+Exception)(?::\s*(?P<message>.*))?"
)
_RUST_START = re.compile(r"^(?:thread\s+.+?\s+)?panicked at\s*(?P<message>.*)")


def _start(line: str) -> tuple[str, str, str] | None:
    text = line.strip()
    if text == "Traceback (most recent call last):":
        return "python", "Exception", ""
    if text.startswith("panic:"):
        return "go", "panic", text.partition(":")[2].strip()
    if rust := _RUST_START.match(text):
        return "rust", "panic", rust.group("message")
    for kind, pattern in (
        ("java", _JAVA_START),
        ("dotnet", _DOTNET_START),
        ("javascript", _JS_START),
    ):
        found = pattern.match(text)
        if found:
            return kind, found.group("type"), found.group("message") or ""
    return None


def _stack_line(line: str) -> bool:
    stripped = line.strip()
    return bool(re.search(r"""(?:^at\s|^File\s+"|\.\w+:\d+|^goroutine\s|^Caused by:)""", stripped))


class TraceCollector:
    """Detect trace blocks and retain up to 20 surrounding lines on each side."""

    def __init__(self, emit: Callable[[dict[str, Any]], Any]) -> None:
        self.emit = emit
        self.recent: deque[str] = deque(maxlen=20)
        self.active: dict[str, Any] | None = None
        self.pending: list[dict[str, Any]] = []
        self.last_input = time.monotonic()

    def _finish_active(self, following: str | None = None) -> None:
        if self.active is not None:
            self.active["after"] = [following] if following is not None else []
            self.active["completed"] = time.monotonic()
            self.pending.append(self.active)
            self.active = None

    def line(self, line: str) -> None:
        self.last_input = time.monotonic()
        for item in self.pending:
            if len(item["after"]) < 20:
                item["after"].append(line)
        start = _start(line)
        terminal = _PY_END.match(line) if self.active and self.active["kind"] == "python" else None
        if terminal:
            assert self.active is not None
            self.active["lines"].append(line)
            self.active["type"] = terminal.group("type")
            self.active["message"] = terminal.group("message") or ""
            self._finish_active()
        elif start and not (
            self.active and self.active["kind"] == "java" and line.strip().startswith("Caused by:")
        ):
            self._finish_active(line)
            self.active = {
                "kind": start[0],
                "type": start[1],
                "message": start[2],
                "lines": [line],
                "before": list(self.recent),
                "frames_seen": False,
            }
        elif self.active is not None:
            if (not line.strip() and self.active["frames_seen"]) or (
                self.active["frames_seen"]
                and self.active["kind"] != "go"
                and not line.startswith((" ", "\t"))
                and not _stack_line(line)
            ):
                self._finish_active(line)
            else:
                self.active["lines"].append(line)
                self.active["frames_seen"] |= _stack_line(line)
                if len(self.active["lines"]) >= 200:
                    self._finish_active()
        self.recent.append(line)
        self.flush()

    def flush(self, *, final: bool = False) -> None:
        now = time.monotonic()
        if self.active is not None and (final or now - self.last_input >= 0.75):
            self._finish_active()
        remaining = []
        for item in self.pending:
            if final or len(item["after"]) >= 20 or now - item["completed"] >= 0.75:
                self.emit(item)
            else:
                remaining.append(item)
        self.pending = remaining


def record(
    root: Path,
    state: Path,
    block: dict[str, Any],
    *,
    config_dir: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Map and aggregate one trace; append repeat events at most once per minute."""
    root, state = root.resolve(), state.resolve()
    if state.is_relative_to(root):
        raise ValueError("runtime state directory must be outside the target")
    try:
        hidden = secrets(load_llm_config(config_dir))
    except (OSError, ValueError):
        hidden = []
    trace = "\n".join(block["lines"])
    with Store(db_path(state)) as store:
        nodes = store.nodes()
    by_path: dict[str, list[Any]] = defaultdict(list)
    for node in nodes:
        by_path[node.path].append(node)
    frames: list[dict[str, Any]] = []
    for frame in extract_frames(trace):
        relative = _normalise_frame(root, frame.path)
        if relative is None:
            continue
        if relative not in by_path:
            matches = [name for name in by_path if name.endswith("/" + relative)]
            if len(matches) != 1:
                continue
            relative = matches[0]
        candidates = [n for n in by_path[relative] if n.start_line <= frame.line <= n.end_line]
        matched_node = max(
            candidates, key=lambda n: (n.kind != "file", n.start_line, -n.end_line), default=None
        )
        frames.append(
            {
                "path": relative,
                "line": frame.line,
                "node_id": matched_node.id if matched_node else relative,
            }
        )
    basis = [block["type"], *[(frame["path"], frame["node_id"]) for frame in frames[:3]]]
    signature = hashlib.sha256(json.dumps(basis, ensure_ascii=False).encode("utf-8")).hexdigest()[
        :24
    ]
    stamp = (now or datetime.now(UTC)).astimezone(UTC)
    stamp_text = stamp.isoformat()
    excerpt = "\n".join(
        [*block.get("before", [])[-20:], *block["lines"], *block.get("after", [])[:20]]
    )
    payload = {
        "signature": signature,
        "exception_type": redact(str(block["type"]), hidden),
        "message": redact(str(block.get("message") or ""), hidden),
        "frames": frames,
        "nodes": [frame["node_id"] for frame in frames],
        "trace": redact(trace, hidden),
        "excerpt": redact(excerpt, hidden),
    }

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            return redact(value, hidden)
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items()}
        return value

    payload = clean(payload)
    with Store(db_path(state)) as store:
        conn = store._db()
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM runtime_errors WHERE signature = ?", (signature,)
        ).fetchone()
        if row is None:
            cursor = conn.execute(
                "INSERT INTO events (ts, type, payload) VALUES (?, ?, ?)",
                (stamp_text, "runtime.error", json.dumps({**payload, "occurrences": 1})),
            )
            seq = cursor.lastrowid
            if seq is None:
                raise RuntimeError("event sequence missing")
            conn.execute(
                "INSERT INTO runtime_errors VALUES (?, ?, ?, ?, ?, ?, ?)",
                (signature, seq, stamp_text, stamp_text, stamp_text, 1, json.dumps(payload)),
            )
            count = 1
        else:
            count = row["occurrences"] + 1
            last_event = datetime.fromisoformat(row["last_event_at"])
            should_emit = (stamp - last_event).total_seconds() >= 60
            next_event = stamp_text if should_emit else row["last_event_at"]
            if should_emit:
                conn.execute(
                    "INSERT INTO events (ts, type, payload) VALUES (?, ?, ?)",
                    (
                        stamp_text,
                        "runtime.error.repeat",
                        json.dumps({"signature": signature, "occurrences": count}),
                    ),
                )
            conn.execute(
                "UPDATE runtime_errors SET last_seen = ?, last_event_at = ?, "
                "occurrences = ? WHERE signature = ?",
                (stamp_text, next_event, count, signature),
            )
        conn.commit()
    return {**payload, "occurrences": count}


def errors(state: Path, since: int | None = None) -> list[dict[str, Any]]:
    with Store(db_path(state)) as store:
        rows = (
            store._db().execute("SELECT * FROM runtime_errors ORDER BY first_seq DESC").fetchall()
        )
    return [
        {
            **json.loads(row["payload"]),
            "first_seq": row["first_seq"],
            "first_seen": row["first_seen"],
            "last_seen": row["last_seen"],
            "occurrences": row["occurrences"],
        }
        for row in rows
        if since is None or row["first_seq"] > since
    ]


class RuntimeService:
    """Poll configured log sources and manage a user-requested application command."""

    def __init__(self, root: Path, state: Path, config_dir: Path | None = None) -> None:
        self.root, self.state, self.config_dir = root.resolve(), state.resolve(), config_dir
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.process: subprocess.Popen[str] | None = None
        self.command_thread: threading.Thread | None = None

    def start(self) -> None:
        if self.thread is not None and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._poll, name="synapse-runtime", daemon=True)
        self.thread.start()

    def _poll(self) -> None:
        followers: dict[str, tuple[LogFollower, TraceCollector]] = {}
        while not self.stop_event.is_set():
            wanted = set(load_config(self.state)["logs"])
            for name in wanted - followers.keys():
                path = Path(name).expanduser()
                if not path.is_absolute():
                    path = self.root / path
                followers[name] = (
                    LogFollower(path),
                    TraceCollector(
                        lambda block: record(
                            self.root, self.state, block, config_dir=self.config_dir
                        )
                    ),
                )
            for name in list(followers):
                follower, collector = followers[name]
                if name not in wanted:
                    collector.flush(final=True)
                    del followers[name]
                    continue
                for line in follower.poll():
                    collector.line(line)
                collector.flush()
            self.stop_event.wait(0.25)
        for _follower, collector in followers.values():
            collector.flush(final=True)

    def launch(self, command: list[str] | None = None, *, echo: bool = False) -> int:
        """Run user-provided code with stdout captured and optionally echoed."""
        chosen = command if command is not None else load_config(self.state)["command"]
        if not chosen:
            raise ValueError("no runtime command configured")
        if self.state.is_relative_to(self.root):
            raise ValueError("runtime state directory must be outside the target")
        if self.process is not None and self.process.poll() is None:
            raise RuntimeError("a runtime command is already running")
        with Store(db_path(self.state)) as store:
            indexed = store.count_nodes() > 0
        if not indexed:
            from encomm_synapse.graph.indexer import Indexer

            Indexer(self.root, self.state).index()
        prefix = adapters.resolve_tool(chosen[0])
        if prefix is None:
            raise ValueError("runtime command was not found")
        directory = self.state / "runtime"
        directory.mkdir(parents=True, exist_ok=True)
        log = directory / (uuid.uuid4().hex[:16] + ".log")
        environment = os.environ.copy()
        environment["PYTHONUNBUFFERED"] = "1"
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        process = proc.popen(
            [*prefix, *chosen[1:]],
            long_job=True,
            cwd=self.root,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=os.name != "nt",
        )
        jobs.register(process, self.state)
        self.process = process
        collector = TraceCollector(
            lambda block: record(self.root, self.state, block, config_dir=self.config_dir)
        )
        try:
            hidden = secrets(load_llm_config(self.config_dir))
        except (OSError, ValueError):
            hidden = []
        assert process.stdout is not None
        try:
            with log.open("w", encoding="utf-8", newline="\n") as stream:
                for line in process.stdout:
                    safe = redact(line, hidden)
                    stream.write(safe)
                    stream.flush()
                    if echo:
                        sys.stdout.write(safe)
                        sys.stdout.flush()
                    collector.line(safe.rstrip("\r\n"))
            collector.flush(final=True)
            return process.wait()
        finally:
            jobs.unregister(process)

    def launch_background(self) -> None:
        if self.command_thread is not None and self.command_thread.is_alive():
            raise RuntimeError("a runtime command is already running")
        if not load_config(self.state)["command"]:
            raise ValueError("no runtime command configured")
        if adapters.resolve_tool(load_config(self.state)["command"][0]) is None:
            raise ValueError("runtime command was not found")
        self.command_thread = threading.Thread(target=self.launch, name="synapse-run", daemon=True)
        self.command_thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=5)
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
        if self.command_thread is not None:
            self.command_thread.join(timeout=5)
