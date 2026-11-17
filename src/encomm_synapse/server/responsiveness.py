"""Bound interactive database waits and report event-loop stalls."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import sys
import threading
import time
import traceback
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from encomm_synapse.store import STORE_TIMEOUT


def install_busy_handling(app: FastAPI) -> None:
    @app.middleware("http")
    async def bounded(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        token = STORE_TIMEOUT.set(1.0)
        try:
            return await call_next(request)
        finally:
            STORE_TIMEOUT.reset(token)

    @app.exception_handler(sqlite3.OperationalError)
    async def database_error(_request: Request, exc: Exception) -> Response:
        if "locked" in str(exc).lower() or "busy" in str(exc).lower():
            return JSONResponse({"detail": "busy, retrying"}, status_code=503)
        raise exc


class LoopWatchdog:
    """Report the loop thread's stack if its heartbeat stops for over one second."""

    def __init__(self, log_dir: Path) -> None:
        self.log_dir = log_dir
        self.stopped = threading.Event()
        self.heartbeat = time.monotonic()
        self.thread: threading.Thread | None = None
        self.task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self.stopped.clear()
        self.heartbeat = time.monotonic()
        loop_thread = threading.get_ident()

        async def beat() -> None:
            while True:
                self.heartbeat = time.monotonic()
                await asyncio.sleep(0.2)

        def watch() -> None:
            reported = False
            while not self.stopped.wait(0.25):
                if time.monotonic() - self.heartbeat <= 1.0:
                    reported = False
                    continue
                if reported:
                    continue
                reported = True
                frame = sys._current_frames().get(loop_thread)
                stack = (
                    "".join(traceback.format_stack(frame)) if frame is not None else "unavailable"
                )
                message = f"event loop stalled >1s\n{stack}\n"
                try:
                    self.log_dir.mkdir(parents=True, exist_ok=True)
                    with (self.log_dir / "hub.log").open(
                        "a", encoding="utf-8", newline="\n"
                    ) as log:
                        log.write(message)
                except OSError:
                    logging.getLogger("synapse.watchdog").warning("%s", message)

        self.task = asyncio.create_task(beat())
        self.thread = threading.Thread(target=watch, name="synapse-loop-watchdog", daemon=True)
        self.thread.start()

    async def stop(self) -> None:
        self.stopped.set()
        if self.task is not None:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
