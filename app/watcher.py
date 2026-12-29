"""The watcher: a plain record of every time a local agent got stuck.

No model, and no power over an agent's work. It reads events, writes one line
per event, and has one say: whether an escalation to Claude may go ahead. It
says no when a limit is reached, and when it cannot write its own log.

A line holds labels and numbers only: never a question, an answer, or anything
from the scrubber.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path

FIELDS = ("time", "agent", "task_type", "model", "reason", "seconds", "result")
REASONS = ("failed_check", "timeout", "repeat", "none")
RESULTS = ("solved", "failed", "unverified", "blocked", "local")
ASKED = ("solved", "failed", "unverified")  # results that mean Claude was asked
CANNOT_WRITE = "the watcher cannot write"

_LABEL = re.compile(r"[A-Za-z0-9_.:\-]{1,40}")


class WatcherError(OSError):
    """The log could not be written."""


def _day(moment: float) -> tuple[int, int]:
    """The day here, not in UTC: "20 a day" should turn over at midnight."""
    local = time.localtime(moment)
    return local.tm_year, local.tm_yday


def _label(value: object) -> str:
    """A short name, or "other": free text has no place in the log."""
    return value if isinstance(value, str) and _LABEL.fullmatch(value) else "other"


class Watcher:
    stopped = False  # true once the log could not be written

    def __init__(self, path: Path, clock: Callable[[], float] = time.time,
                 make_folder: bool = True) -> None:
        self._path = path
        self._clock = clock
        self._make_folder = make_folder
        self._per_task: dict[str, int] = {}
        self._pending = 0  # allowed, not yet recorded
        self._lock = threading.RLock()  # background jobs may ask at the same time

    def _append(self, event: dict) -> None:
        if self._make_folder:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8", newline="\n") as log:
            log.write(json.dumps(event) + "\n")

    def _writable(self) -> bool:
        try:
            if self._make_folder:
                self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8"):
                return True
        except OSError:
            return False

    def events(self) -> list[dict]:
        try:
            lines = self._path.read_text("utf-8").splitlines()
        except OSError:
            return []
        events = []
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                events.append(event)
        return events

    def asked_today(self) -> int:
        today = _day(self._clock())
        logged = sum(1 for event in self.events()
                     if event.get("result") in ASKED
                     and isinstance(event.get("time"), (int, float))
                     and not isinstance(event["time"], bool)
                     and _day(event["time"]) == today)
        with self._lock:
            return logged + self._pending

    def permit(self, task_id: str, per_task: int, per_day: int) -> str:
        """"" when Claude may be asked about this task, else the reason not."""
        with self._lock:
            if self.stopped or not self._writable():
                self.stopped = True
                return CANNOT_WRITE
            if self._per_task.get(task_id, 0) >= per_task:
                return "this task has already asked"
            if self.asked_today() >= per_day:
                return "the daily limit is reached"
            self._per_task[task_id] = self._per_task.get(task_id, 0) + 1
            self._pending += 1
            return ""

    def not_sent(self) -> None:
        """An ask that was allowed never went out: it does not count toward the day."""
        with self._lock:
            self._pending = max(0, self._pending - 1)

    def record(self, *, agent: str, task_type: str, model: str, reason: str,
               seconds: float, result: str) -> None:
        if reason not in REASONS or result not in RESULTS:
            raise ValueError("unknown reason or result")
        event = dict(zip(FIELDS, (round(self._clock(), 1), _label(agent), _label(task_type),
                                  _label(model), reason, round(float(seconds), 2), result)))
        with self._lock:
            if result in ASKED and self._pending:
                self._pending -= 1
            try:
                self._append(event)
            except OSError:
                self.stopped = True
                raise WatcherError("the escalation log could not be written") from None
