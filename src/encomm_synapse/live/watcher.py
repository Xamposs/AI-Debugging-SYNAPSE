"""File watcher that re-indexes the target repository and appends ``node.changed``."""

from __future__ import annotations

import os
import sys
import threading
import traceback
from collections.abc import Callable
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer
from watchdog.observers.api import BaseObserver

from encomm_synapse.graph.indexer import SKIP_DIRS, Indexer
from encomm_synapse.model import NodeChange
from encomm_synapse.paths import db_path
from encomm_synapse.store import Store

POLL_S = 0.1


class _Handler(FileSystemEventHandler):
    """Sets ``wake`` when a file inside the observed tree changes."""

    def __init__(self, root: Path, wake: threading.Event) -> None:
        self.root = root
        self.wake = wake

    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.is_directory or event.event_type not in {
            "created",
            "modified",
            "deleted",
            "moved",
            "closed",
        }:
            return
        try:
            relative = Path(os.fsdecode(event.src_path)).relative_to(self.root)
        except ValueError:
            return
        if any(part in SKIP_DIRS for part in relative.parts):
            return
        self.wake.set()


class LiveIndexer:
    """Watches ``root`` and appends ``node.changed`` whenever nodes change."""

    def __init__(
        self,
        root: Path,
        state_dir: Path,
        debounce_s: float = 0.4,
        on_changes: Callable[[list[NodeChange]], None] | None = None,
    ) -> None:
        self.root = root.resolve()
        self.state_dir = state_dir
        self.debounce_s = debounce_s
        self.on_changes = on_changes
        self.on_pass: Callable[[], None] | None = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._pass_lock = threading.Lock()
        self._observer: BaseObserver | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the observer and the single pass worker."""
        if self._observer is not None:
            return
        self._stop.clear()
        self._wake.clear()
        observer = Observer()
        observer.schedule(_Handler(self.root, self._wake), str(self.root), recursive=True)
        observer.start()
        thread = threading.Thread(target=self._run, name="synapse-watch", daemon=True)
        thread.start()
        self._observer = observer
        self._thread = thread

    def stop(self) -> None:
        """Stop the worker, then the observer; safe to call twice."""
        observer, self._observer = self._observer, None
        thread, self._thread = self._thread, None
        self._stop.set()
        self._wake.set()
        if observer is not None:
            observer.stop()
            observer.join()
        if thread is not None:
            thread.join(timeout=10)

    def run_once(self) -> list[NodeChange]:
        """Run one indexing pass and return the node changes it reported."""
        return self._pass()

    def _run(self) -> None:
        while not self._stop.is_set():
            if not self._wake.wait(timeout=POLL_S):
                continue
            while not self._stop.is_set():
                self._wake.clear()
                if not self._wake.wait(timeout=self.debounce_s):
                    break
            if self._stop.is_set():
                break
            self._pass()

    def _pass(self) -> list[NodeChange]:
        with self._pass_lock:
            try:
                indexer = Indexer(self.root, self.state_dir)

                def append(changes: list[NodeChange], seq: int | None) -> None:
                    if changes and not indexer.was_cold:
                        self._append_changes(changes, seq)

                indexer.on_indexed = append
                _summary, changes = indexer.index_with_changes()
                from encomm_synapse.analysis import untested_changes

                untested = untested_changes(self.state_dir)
                with Store(db_path(self.state_dir)) as store:
                    store.append_event("untested.updated", {"nodes": untested})
                if self.on_pass is not None:
                    self.on_pass()
                if not changes or indexer.was_cold:
                    return changes
                if self.on_changes is not None:
                    self.on_changes(changes)
            except Exception:
                traceback.print_exc(file=sys.stderr)
                return []
        return changes

    def _has_nodes(self) -> bool:
        with Store(db_path(self.state_dir)) as store:
            return store.count_nodes() > 0

    def _append_changes(self, changes: list[NodeChange], index_seq: int | None = None) -> None:
        from encomm_synapse.live.snapshots import version_pair

        with Store(db_path(self.state_dir)) as store:
            latest = (
                store.event(index_seq)
                if index_seq is not None
                else store.latest_event("graph.indexed")
            )
            changed_files = list(latest.payload.get("changed_files", [])) if latest else []
            entries = []
            for change in changes:
                before, after = (
                    version_pair(store, latest.seq, change.path) if latest else (None, None)
                )
                entries.append(
                    {
                        **change.model_dump(),
                        "before_sha": before,
                        "after_sha": after,
                        "before_lines": change.before_lines,
                        "after_lines": change.after_lines,
                    }
                )
            store.append_event(
                "node.changed",
                {
                    "changes": entries,
                    "changed_files": changed_files,
                },
                relink_file_versions_from=latest.seq if latest is not None else None,
            )
