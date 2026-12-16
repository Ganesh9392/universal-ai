"""Standalone run worker: `python -m app.worker`. Use with RUN_WORKER_IN_API=false so the API only serves HTTP.

Several workers may run at once; runs are claimed with DB leases so a run is driven by one worker at a time.
"""
from __future__ import annotations

import os
import signal
import socket
import threading

from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.runtime.engine import Worker


def main() -> None:
    s = get_settings()
    configure_logging(s.log_level)
    log = get_logger("worker")
    w = Worker(f"worker-{socket.gethostname()}-{os.getpid()}", s.worker_poll_seconds, s.worker_threads)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    w.start()
    log.info("worker started", extra={"ctx": {"worker_id": w.worker_id}})
    stop.wait()
    w.stop()
    log.info("worker stopped")


if __name__ == "__main__":
    main()
