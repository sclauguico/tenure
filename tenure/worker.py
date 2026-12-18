"""Pulls tasks off the queue and runs them. Run as many as you like.

A heartbeat thread keeps the current task's lease alive and records that this worker
is up. SIGTERM lets the current task finish; kill -9 is handled by the lease running
out and reap() putting the task back.
"""

import logging
import os
import signal
import socket
import threading
import time

from . import db, harness, tasks
from .config import settings

log = logging.getLogger("tenure.worker")


class Worker:
    def __init__(self, worker_id: str | None = None):
        self.id = worker_id or f"{socket.gethostname()}:{os.getpid()}"
        self.current: int | None = None
        self.stopping = False
        self._beat_stop = threading.Event()

    def beat(self):
        while not self._beat_stop.wait(settings.lease_seconds / 3):
            try:
                with db.tx() as conn:
                    conn.execute(
                        "INSERT INTO heartbeats (worker_id) VALUES (%s)"
                        " ON CONFLICT (worker_id) DO UPDATE SET at = now()", (self.id,))
                    if self.current:
                        tasks.extend(conn, self.current, self.id)
            except Exception:
                log.exception("heartbeat failed")

    def tick(self) -> bool:
        with db.tx() as conn:
            tasks.reap(conn)
            conn.execute("INSERT INTO heartbeats (worker_id) VALUES (%s)"
                         " ON CONFLICT (worker_id) DO UPDATE SET at = now()", (self.id,))
            task = tasks.claim(conn, self.id)
        if not task:
            return False
        self.current = task["id"]
        try:
            status = harness.run(task, self.id)
            log.info("task %s (%s) -> %s", task["id"], task["employee_id"], status)
        except Exception as e:
            log.exception("task %s crashed", task["id"])
            with db.tx() as conn:
                tasks.retry_later(conn, task["id"], self.id, 60, f"crash: {e}"[:500])
        finally:
            self.current = None
        return True

    def run(self):
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "stopping", True))
        threading.Thread(target=self.beat, daemon=True).start()
        log.info("worker %s up", self.id)
        while not self.stopping:
            if not self.tick():
                time.sleep(1)
        self._beat_stop.set()
        with db.tx() as conn:
            conn.execute("DELETE FROM heartbeats WHERE worker_id = %s", (self.id,))
        log.info("worker %s stopped", self.id)
