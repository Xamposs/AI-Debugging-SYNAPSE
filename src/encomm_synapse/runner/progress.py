"""Read streaming pytest events without blocking the test process or the UI."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, cast

from encomm_synapse.runner.junit import CaseResult, CaseStatus


class RunProgress:
    def __init__(self, path: Path, run_id: str, publish: Callable[[dict[str, Any]], None]) -> None:
        self.path = path
        self.run_id = run_id
        self.publish = publish
        self.started = time.monotonic()
        self.lock = threading.Lock()
        self.read_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.offset = 0
        self.last_published = 0.0
        self.total: int | None = None
        self.current: str | None = None
        self.cases: list[CaseResult] = []

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "run_id": self.run_id,
                "done": len(self.cases),
                "total": self.total,
                "current": self.current,
                "elapsed_ms": int((time.monotonic() - self.started) * 1000),
            }

    def start(self) -> None:
        def watch() -> None:
            while not self.stop_event.wait(0.2):
                self.read()

        self.thread = threading.Thread(target=watch, name="synapse-test-progress", daemon=True)
        self.thread.start()

    def finish(self) -> list[CaseResult]:
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=5)
        self.read()
        self._publish()
        with self.lock:
            return list(self.cases)

    def read(self) -> None:
        with self.read_lock:
            try:
                with self.path.open("r", encoding="utf-8") as stream:
                    stream.seek(self.offset)
                    while line := stream.readline():
                        if not line.endswith("\n"):
                            break
                        self.offset = stream.tell()
                        try:
                            event = json.loads(line)
                            if isinstance(event, dict):
                                self._event(event)
                        except (KeyError, TypeError, ValueError):
                            continue
            except OSError:
                return

    def _publish(self) -> None:
        with suppress(OSError, sqlite3.Error):
            self.publish(self.snapshot())

    def _event(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        with self.lock:
            if kind == "collected":
                self.total = int(event["total"])
            elif kind == "start":
                self.current = str(event["nodeid"])
            elif kind == "result":
                parts = str(event["nodeid"]).split("::")
                detail = str(event.get("text", ""))
                status = str(event.get("status", "error"))
                if status not in {"passed", "failed", "error", "skipped"}:
                    status = "error"
                self.cases.append(
                    CaseResult(
                        parts[0],
                        ".".join(parts[1:]),
                        cast(CaseStatus, status),
                        detail.splitlines()[-1] if detail else None,
                        detail,
                        float(event.get("duration", 0)),
                    )
                )
        now = time.monotonic()
        if kind == "collected" or now - self.last_published >= 0.2:
            self.last_published = now
            self._publish()
