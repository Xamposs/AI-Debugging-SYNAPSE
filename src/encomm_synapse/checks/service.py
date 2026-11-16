"""Debounced, serialized background static checks."""

from __future__ import annotations

import threading
from pathlib import Path

from encomm_synapse.checks.runner import run
from encomm_synapse.runner.run import RunBusyError


class CheckService:
    """Coalesce watcher changes and retry while another test run holds the lock."""

    def __init__(self, root: Path, state: Path, config_dir: Path | None = None) -> None:
        self.root, self.state = root, state
        self.config_dir = config_dir
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._running = False
        self._pending = False
        self._stopped = False

    def schedule(self, delay: float = 2.5) -> None:
        with self._lock:
            if self._stopped:
                return
            if self._running:
                self._pending = True
                return
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(delay, self._work)
            self._timer.daemon = True
            self._timer.start()

    def _work(self) -> None:
        with self._lock:
            self._timer = None
            if self._stopped:
                return
            self._running = True
        retry = False
        try:
            run(self.root, self.state, config_dir=self.config_dir)
        except RunBusyError:
            retry = True
        finally:
            with self._lock:
                self._running = False
                retry = retry or self._pending
                self._pending = False
            if retry:
                self.schedule(1.0)

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            timer, self._timer = self._timer, None
        if timer is not None:
            timer.cancel()
