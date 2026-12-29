"""Silent tests for the escalation ladder: a fake Claude, invented tasks, temp folders."""

from __future__ import annotations

import ast
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import escalate
import settings
from claude_chat import ClaudeChat
from escalate import Attempt, Escalator, Task, stuck_reason
from scrub import Scrubber
from voice_control import VoiceControl
from watcher import FIELDS, Watcher, WatcherError

APP = Path(__file__).parent
ON = {"escalation_enabled": True, "escalation_per_task": 1, "escalation_per_day": 20}


class FakeClaude:
    """Stands in for the `claude` command line."""

    def __init__(self, reply: str = "42") -> None:
        self.sent: list[str] = []
        self.reply = reply

    def __call__(self, command, *, input, **kwargs):  # noqa: A002
        self.sent.append(input)
        return SimpleNamespace(stdout=json.dumps(
            {"result": self.reply, "session_id": "s1", "is_error": False}))


def is_number(output: str) -> bool:
    return output.strip().isdigit()


def task(**changes) -> Task:
    values = dict(id="t1", type="arithmetic", prompt="What is 6 times 7 for pat@example.org?",
                  check=is_number, agent="summarizer", model="tiny:1b")
    values.update(changes)
    return Task(**values)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.log = self.folder / "escalations.jsonl"
        self.now = 1_800_000_000.0
        self.watcher = Watcher(self.log, clock=lambda: self.now)
        self.claude = FakeClaude()
        self.chat = ClaudeChat(["claude"], self.folder / "work", scrubber=Scrubber())
        patcher = mock.patch("claude_chat.subprocess.run", self.claude)
        patcher.start()
        self.addCleanup(patcher.stop)

    def ladder(self, prefs: dict | None = None, **kwargs) -> Escalator:
        return Escalator(self.chat.ask_once, self.watcher, ON if prefs is None else prefs, **kwargs)

    def events(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text("utf-8").splitlines()]


class StuckRuleTests(Base):
    def test_one_bad_answer_is_not_stuck(self) -> None:
        self.assertIsNone(stuck_reason(task(), [Attempt("nope", 1.0)]))

    def test_failing_the_check_twice_is_stuck(self) -> None:
        tries = [Attempt("nope", 1.0), Attempt("still no", 1.0)]
        self.assertEqual(stuck_reason(task(), tries), "failed_check")

    def test_a_timeout_is_stuck(self) -> None:
        self.assertEqual(stuck_reason(task(), [Attempt(None, 30.0, timed_out=True)]), "timeout")

    def test_the_same_output_twice_is_stuck(self) -> None:
        tries = [Attempt("maybe seven", 1.0), Attempt("maybe seven", 1.0)]
        self.assertEqual(stuck_reason(task(check=None), tries), "repeat")
        self.assertEqual(stuck_reason(task(), tries), "failed_check")  # a check says more

    def test_an_answer_that_passes_is_never_stuck(self) -> None:
        tries = [Attempt("nope", 1.0), Attempt("42", 1.0)]
        self.assertIsNone(stuck_reason(task(), tries))
        self.assertIsNone(stuck_reason(task(), [Attempt("42", 1.0), Attempt("42", 1.0)]))

    def test_unsure_waits_for_the_gauge_and_is_not_a_reason_yet(self) -> None:
        self.assertEqual(escalate.REASONS, ("failed_check", "timeout", "repeat"))

    def test_the_rules_are_plain_code_with_no_model_behind_them(self) -> None:
        for name in ("escalate.py", "watcher.py"):
            tree = ast.parse((APP / name).read_text(encoding="utf-8"))
            imported = {alias.name.split(".")[0] for node in ast.walk(tree)
                        if isinstance(node, ast.Import) for alias in node.names} | {
                            node.module.split(".")[0] for node in ast.walk(tree)
                            if isinstance(node, ast.ImportFrom) and node.module}
            self.assertFalse(imported & {"local_model", "local_chat", "claude_chat", "subprocess",
                                         "http", "urllib", "socket", "scrub"}, name)


class RunTests(Base):
    def test_a_task_the_local_model_solves_never_asks_claude(self) -> None:
        outcome = self.ladder().run(task(), lambda: "42")
        self.assertEqual((outcome.result, outcome.answer), ("local", "42"))
        self.assertEqual(self.claude.sent, [])

    def test_failed_check_twice_asks_claude_and_checks_the_answer(self) -> None:
        outcome = self.ladder().run(task(), lambda: "no idea")
        self.assertEqual((outcome.result, outcome.answer, outcome.reason),
                         ("solved", "42", "failed_check"))
        self.assertEqual(len(self.claude.sent), 1)

    def test_what_is_sent_goes_through_the_scrubber(self) -> None:
        self.ladder().run(task(), lambda: "ask pat@example.org")
        sent = self.claude.sent[0]
        self.assertNotIn("pat@example.org", sent)
        self.assertIn("[EMAIL_1]", sent)
        self.assertIn("failed its check twice", sent)
        self.assertIn("What is 6 times 7", sent)

    def test_a_timeout_asks_claude(self) -> None:
        def slow() -> str:
            raise TimeoutError

        outcome = self.ladder().run(task(), slow)
        self.assertEqual((outcome.result, outcome.reason), ("solved", "timeout"))

    def test_a_repeat_asks_claude_and_without_a_check_is_unverified(self) -> None:
        outcome = self.ladder().run(task(check=None), lambda: "maybe seven")
        self.assertEqual((outcome.result, outcome.reason), ("unverified", "repeat"))
        self.assertEqual(outcome.answer, "42")

    def test_claudes_answer_failing_the_check_is_failed_not_solved(self) -> None:
        self.claude.reply = "forty-two"
        outcome = self.ladder().run(task(), lambda: "no idea")
        self.assertEqual(outcome.result, "failed")
        self.assertEqual(self.events()[-1]["result"], "failed")

    def test_claude_not_answering_is_failed(self) -> None:
        self.claude.reply = ""
        self.assertEqual(self.ladder().run(task(), lambda: "no idea").result, "failed")

    def test_off_by_default(self) -> None:
        self.assertIs(settings.DEFAULTS["escalation_enabled"], False)
        outcome = self.ladder(dict(settings.DEFAULTS)).run(task(), lambda: "no idea")
        self.assertEqual((outcome.result, outcome.why), ("blocked", "escalation is off"))
        self.assertEqual(self.claude.sent, [])

    def test_a_local_only_task_never_escalates(self) -> None:
        outcome = self.ladder().run(task(private=True), lambda: "no idea")
        self.assertEqual((outcome.result, outcome.why), ("blocked", "local only"))
        self.assertEqual(self.claude.sent, [])
        self.assertEqual(self.events()[-1]["result"], "blocked")

    def test_one_ask_per_task(self) -> None:
        ladder = self.ladder()
        self.claude.reply = "forty-two"
        self.assertEqual(ladder.run(task(), lambda: "no idea").result, "failed")
        again = ladder.run(task(), lambda: "no idea")
        self.assertEqual((again.result, again.why), ("blocked", "this task has already asked"))
        self.assertEqual(len(self.claude.sent), 1)

    def test_twenty_asks_a_day_then_it_stops_and_reports_stuck(self) -> None:
        ladder = self.ladder()
        for n in range(20):
            self.assertEqual(ladder.run(task(id=f"t{n}"), lambda: "no idea").result, "solved")
        last = ladder.run(task(id="t20"), lambda: "no idea")
        self.assertEqual((last.result, last.why), ("blocked", "the daily limit is reached"))
        self.assertEqual(len(self.claude.sent), 20)
        self.now += 24 * 3600  # a new day
        self.assertEqual(ladder.run(task(id="t21"), lambda: "no idea").result, "solved")

    def test_the_daily_limit_survives_a_restart(self) -> None:
        ladder = self.ladder({**ON, "escalation_per_day": 2})
        for n in range(2):
            ladder.run(task(id=f"t{n}"), lambda: "no idea")
        fresh = Escalator(self.chat.ask_once, Watcher(self.log, clock=lambda: self.now),
                          {**ON, "escalation_per_day": 2})
        self.assertEqual(fresh.run(task(id="t9"), lambda: "no idea").result, "blocked")

    def test_if_the_scrubber_fails_nothing_is_sent(self) -> None:
        self.chat.scrubber.scrub = mock.Mock(side_effect=RuntimeError("boom"))
        outcome = self.ladder().run(task(), lambda: "no idea")
        self.assertEqual((outcome.result, outcome.why), ("blocked", "nothing was sent"))
        self.assertEqual(self.claude.sent, [])

    def test_if_the_watcher_cannot_write_escalation_stops(self) -> None:
        self.watcher = Watcher(self.folder / "missing" / "deeper" / "log.jsonl",
                               clock=lambda: self.now, make_folder=False)
        outcome = self.ladder().run(task(), lambda: "no idea")
        self.assertEqual((outcome.result, outcome.why), ("blocked", "the watcher cannot write"))
        self.assertEqual(self.claude.sent, [])

    def test_a_watcher_that_fails_afterwards_stops_the_next_ask(self) -> None:
        ladder = self.ladder()
        real = self.watcher._append
        calls = {"n": 0}

        def flaky(event: dict) -> None:
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("disk full")
            real(event)

        self.watcher._append = flaky
        ladder.run(task(), lambda: "no idea")
        self.assertTrue(self.watcher.stopped)
        nxt = ladder.run(task(id="t2"), lambda: "no idea")
        self.assertEqual((nxt.result, nxt.why), ("blocked", "the watcher cannot write"))
        self.assertEqual(len(self.claude.sent), 1)


class VoiceRuleTests(Base):
    def test_in_voice_it_offers_and_waits_for_a_yes(self) -> None:
        ladder = self.ladder()
        spoken = task(background=False)
        tries = [Attempt(None, 30.0, timed_out=True)]
        offer = ladder.escalate(spoken, tries)
        self.assertEqual((offer.result, offer.why), ("blocked", "waiting for a yes"))
        self.assertEqual(self.claude.sent, [])
        self.assertEqual(self.events(), [])  # an offer is not an ask
        self.assertEqual(ladder.escalate(spoken, tries, confirmed=True).result, "solved")

    def control(self) -> VoiceControl:
        reader = mock.MagicMock()
        reader.prefs = {"voice_mode": "off", "chat_model": "tiny", "memory_folder": "",
                        "private_terms": [], "voice_debug": False, **ON}
        reader.state_name = "idle"
        with mock.patch("voice_control.claude_command", return_value=["claude"]), \
                mock.patch("voice_control.vc.load_learned", return_value={}):
            control = VoiceControl(reader)
        control.claude_open = lambda: True
        control.chat.work_dir = self.folder / "voice"
        control.local.ask = lambda question, **marks: setattr(control.local, "last_question",
                                                                question)
        return control

    def test_hey_watson_local_never_escalates(self) -> None:
        control = self.control()
        control._heard("Hey Watson, local, what is my password hunter2 for", "always")
        control._answer("Watson", False, "the local model did not answer")
        control._heard("yes", "always")
        control._heard("Hey Watson, yes please ask Claude that", "always")
        self.assertEqual(self.claude.sent, [])
        self.assertTrue(control.chat.replies.empty())
        self.assertIsNone(getattr(control, "_offer", None))
        self.assertEqual(self.ladder().run(task(private=True), lambda: "x").result, "blocked")


class WatcherTests(Base):
    def test_each_event_has_exactly_the_agreed_fields(self) -> None:
        self.ladder().run(task(), lambda: "no idea about pat@example.org")
        event = self.events()[-1]
        self.assertEqual(tuple(event), FIELDS)
        self.assertEqual(FIELDS, ("time", "agent", "task_type", "model", "reason", "seconds",
                                  "result"))
        self.assertEqual((event["agent"], event["task_type"], event["model"], event["reason"],
                          event["result"]),
                         ("summarizer", "arithmetic", "tiny:1b", "failed_check", "solved"))

    def test_no_question_answer_or_placeholder_map_reaches_the_log(self) -> None:
        self.ladder().run(task(), lambda: "no idea about pat@example.org")
        text = self.log.read_text("utf-8")
        for secret in ("pat@example.org", "6 times 7", "no idea", "42", "EMAIL_1"):
            self.assertNotIn(secret, text)

    def test_a_label_that_looks_like_text_is_not_written(self) -> None:
        self.watcher.record(agent="what is my password hunter2 for", task_type="a b",
                            model="tiny:1b", reason="timeout", seconds=1.0, result="failed")
        event = self.events()[-1]
        self.assertEqual((event["agent"], event["task_type"]), ("other", "other"))

    def test_an_unknown_reason_or_result_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            self.watcher.record(agent="a", task_type="t", model="m", reason="vibes",
                                seconds=1.0, result="solved")
        with self.assertRaises(ValueError):
            self.watcher.record(agent="a", task_type="t", model="m", reason="timeout",
                                seconds=1.0, result="amazing")

    def test_it_has_no_way_to_change_an_agents_work(self) -> None:
        public = {name for name in dir(Watcher) if not name.startswith("_")}
        self.assertEqual(public, {"permit", "record", "events", "asked_today", "not_sent", "stopped"})

    def test_a_log_that_cannot_be_written_raises(self) -> None:
        watcher = Watcher(self.folder / "nope" / "log.jsonl", make_folder=False)
        with self.assertRaises(WatcherError):
            watcher.record(agent="a", task_type="t", model="m", reason="timeout",
                           seconds=1.0, result="failed")


class OwnReviewTests(Base):
    """Found reading the ladder against its spec."""

    def stuck(self) -> list[Attempt]:
        return [Attempt("no", 1.0), Attempt("nope", 1.0)]

    def test_an_ask_that_was_never_sent_does_not_use_up_the_day(self) -> None:
        ladder = Escalator(lambda message: None, self.watcher, ON)
        for number in range(5):
            ladder.escalate(task(id=f"t{number}"), self.stuck())
        self.assertEqual(self.watcher.asked_today(), 0)

    def test_an_ask_that_blows_up_is_recorded_and_does_not_use_up_the_day(self) -> None:
        def broken(message: str):
            raise RuntimeError("boom with pat@example.org in it")

        outcome = Escalator(broken, self.watcher, ON).escalate(task(), self.stuck())
        self.assertEqual((outcome.result, outcome.why), ("blocked", "nothing was sent"))
        self.assertEqual(self.events()[-1]["result"], "blocked")
        self.assertNotIn("pat@", self.log.read_text("utf-8"))
        self.assertEqual(self.watcher.asked_today(), 0)

    def test_the_day_is_my_day_not_utc(self) -> None:
        import time as clock_time
        late = clock_time.mktime((2026, 3, 10, 23, 30, 0, 0, 0, -1))
        self.now = late
        self.ladder().escalate(task(id="a"), self.stuck())
        self.assertEqual(self.watcher.asked_today(), 1)
        self.now = late + 3600  # half past midnight: a new day here
        self.assertEqual(self.watcher.asked_today(), 0)
        self.now = late - 6 * 3600  # the same afternoon, whatever UTC says
        self.assertEqual(self.watcher.asked_today(), 1)

    def test_two_jobs_asking_at_once_cannot_pass_the_daily_limit(self) -> None:
        import threading
        allowed: list[str] = []
        gate = threading.Barrier(8)

        def go(number: int) -> None:
            gate.wait()
            allowed.append(self.watcher.permit(f"t{number}", 1, 3))

        threads = [threading.Thread(target=go, args=(n,)) for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(allowed.count(""), 3)


class SettingsTests(unittest.TestCase):
    def load(self, stored: dict) -> dict:
        stand_in = SimpleNamespace(read_text=lambda encoding: json.dumps(stored))
        with mock.patch.object(settings, "SETTINGS_PATH", stand_in):
            return settings.load()

    def test_defaults(self) -> None:
        self.assertEqual((settings.DEFAULTS["escalation_per_task"],
                          settings.DEFAULTS["escalation_per_day"]), (1, 20))

    def test_bad_values_fall_back_to_the_safe_ones(self) -> None:
        loaded = self.load({"escalation_enabled": "yes", "escalation_per_task": -3,
                            "escalation_per_day": "lots"})
        self.assertIs(loaded["escalation_enabled"], False)
        self.assertEqual((loaded["escalation_per_task"], loaded["escalation_per_day"]), (1, 20))


class ReportTests(Base):
    def report(self) -> str:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "escalation_report", APP.parent / "tools" / "escalation_report.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.report(self.watcher.events())

    def test_under_twenty_events_it_says_not_enough_data(self) -> None:
        self.ladder().run(task(), lambda: "no idea")
        self.assertIn("not enough data yet", self.report())
        self.assertIn("1 event", self.report())

    def test_the_report_shows_counts_beside_every_percentage(self) -> None:
        ladder = self.ladder()
        for n in range(12):
            ladder.run(task(id=f"a{n}"), lambda: "42")                      # solved locally
        for n in range(6):
            ladder.run(task(id=f"b{n}", type="summary"), lambda: "no idea")  # Claude solves
        self.claude.reply = "words"
        for n in range(4):
            ladder.run(task(id=f"c{n}", type="dates", model="other:3b"), lambda: "no idea")
        text = self.report()
        self.assertNotIn("not enough data", text)
        self.assertIn("summary / tiny:1b: 6 of 6 (100%)", text)
        self.assertIn("arithmetic / tiny:1b: 0 of 12 (0%)", text)
        self.assertIn("failed_check: 10", text)
        self.assertIn("Solved by Claude: 6 of 10 asks (60%)", text)
        self.assertIn("1. dates: 4 of 4 (100%)", text)
        import re
        for line in text.splitlines():
            if "%" in line:
                self.assertRegex(line, r"\d+ of \d+", line)
        self.assertIsNotNone(re.search(r"22 events", text))


if __name__ == "__main__":
    unittest.main()
