"""The escalation ladder: local agents do the work, and ask Claude when stuck.

Plain code decides what "stuck" means; no model is asked for its opinion:
    failed_check  the output failed its test or schema twice
    timeout       the local model ran out of time
    repeat        the same output twice in a row
("unsure" waits for a confidence gauge that does not exist yet.)

The ask goes out only through the function it is given, which is
`ClaudeChat.ask_once`, so it passes the scrubber like everything else. Claude's
answer is put through the check the local answer failed: with no check it is
"unverified", never "solved". The watcher (watcher.py) records each outcome and
can refuse an ask.

A task marked private never escalates. A spoken task (background=False) only
escalates once the person has said yes.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

REASONS = ("failed_check", "timeout", "repeat")
_WHY = {
    "failed_check": "its answer failed its check twice",
    "timeout": "it ran out of time",
    "repeat": "it gave the same answer twice in a row",
}


@dataclass(frozen=True)
class Task:
    id: str
    type: str  # a short label such as "summary"; it is what the watcher logs
    prompt: str
    check: Callable[[str], bool] | None
    agent: str
    model: str
    private: bool = False  # said with "local": never leaves this computer
    background: bool = True  # False: a person is waiting, so offer first


@dataclass(frozen=True)
class Attempt:
    output: str | None
    seconds: float
    timed_out: bool = False


@dataclass(frozen=True)
class Outcome:
    result: str  # local, solved, failed, unverified, blocked
    answer: str = ""
    reason: str = ""  # why the local model was stuck
    why: str = ""  # why an ask was blocked


def _passes(task: Task, output: str | None) -> bool:
    if task.check is None or output is None:
        return False
    try:
        return bool(task.check(output))
    except Exception:
        return False


def stuck_reason(task: Task, attempts: list[Attempt]) -> str | None:
    if not attempts:
        return None
    last = attempts[-1]
    if last.timed_out:
        return "timeout"
    if _passes(task, last.output):
        return None
    if len(attempts) >= 2:
        before = attempts[-2]
        if task.check is not None and not _passes(task, before.output):
            return "failed_check"  # with a check, this is the more telling reason
        if last.output is not None and last.output == before.output:
            return "repeat"
    return None


def _positive(value: object, fallback: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else fallback


class Escalator:
    def __init__(self, ask: Callable[[str], tuple[bool, str] | None], watcher, prefs: dict,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._ask = ask  # returns None when nothing was sent
        self._watcher = watcher
        self._prefs = prefs
        self._clock = clock

    def _note(self, task: Task, reason: str, seconds: float, result: str) -> None:
        try:
            self._watcher.record(agent=task.agent, task_type=task.type, model=task.model,
                                 reason=reason, seconds=seconds, result=result)
        except OSError:
            pass  # the watcher has stopped itself; the work is not its to undo

    def run(self, task: Task, local: Callable[[], str], tries: int = 2) -> Outcome:
        """Let the local model try, and escalate if the rules say it is stuck."""
        attempts: list[Attempt] = []
        for _ in range(tries):
            started = self._clock()
            try:
                output = local()
                attempts.append(Attempt(output, self._clock() - started))
            except TimeoutError:
                attempts.append(Attempt(None, self._clock() - started, timed_out=True))
            if _passes(task, attempts[-1].output) or stuck_reason(task, attempts):
                break
        if stuck_reason(task, attempts) is None:
            self._note(task, "none", sum(a.seconds for a in attempts), "local")
            return Outcome("local", attempts[-1].output or "")
        return self.escalate(task, attempts)

    def escalate(self, task: Task, attempts: list[Attempt], confirmed: bool = False) -> Outcome:
        reason = stuck_reason(task, attempts)
        if reason is None:
            return Outcome("blocked", why="not stuck")
        spent = sum(a.seconds for a in attempts)
        if self._prefs.get("escalation_enabled") is not True:
            return Outcome("blocked", reason=reason, why="escalation is off")
        if task.private:
            self._note(task, reason, spent, "blocked")
            return Outcome("blocked", reason=reason, why="local only")
        if not task.background and not confirmed:
            return Outcome("blocked", reason=reason, why="waiting for a yes")
        refused = self._watcher.permit(task.id, _positive(self._prefs.get("escalation_per_task"), 1),
                                       _positive(self._prefs.get("escalation_per_day"), 20))
        if refused:
            if not self._watcher.stopped:
                self._note(task, reason, spent, "blocked")
            return Outcome("blocked", reason=reason, why=refused)
        last = next((a.output for a in reversed(attempts) if a.output), None)
        message = (
            "Answer this yourself: a local model is stuck on a task and needs your help.\n"
            f"Task type: {task.type}\n"
            f"Task: {task.prompt}\n"
            f"It tried {len(attempts)} time(s). Why it is stuck: {_WHY[reason]}.\n"
            f"Its last attempt: {last if last is not None else '(no output)'}\n"
            "Give the answer to the task, and nothing else."
        )
        started = self._clock()
        try:
            reply = self._ask(message)
        except Exception:  # whatever went wrong, its text stays out of the log
            reply = None
        spent += self._clock() - started
        if reply is None:
            self._watcher.not_sent()
            self._note(task, reason, spent, "blocked")
            return Outcome("blocked", reason=reason, why="nothing was sent")
        ok, answer = reply
        if not ok or not answer:
            result = "failed"
        elif task.check is None:
            result = "unverified"
        else:
            result = "solved" if _passes(task, answer) else "failed"
        self._note(task, reason, spent, result)
        return Outcome(result, answer if ok else "", reason)
