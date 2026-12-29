"""Silent tests for voice commands: no microphone, model or screen."""

from __future__ import annotations

import base64
import sys
import queue
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import voice_commands as vc
import voice_listener
from claude_chat import ClaudeChat, is_desktop_app
from local_chat import LocalChat
from local_model import Unavailable
from voice_control import VoiceControl
from voice_listener import Segmenter


class MatchTests(unittest.TestCase):
    def test_wake_phrase_then_command(self) -> None:
        for heard, command in (("Hey Watson, read the page.", "page"),
                               ("hey watson what's... read this", None),
                               ("Um, hey watson stop reading!", "stop"),
                               ("Hey, Watson. Pause.", "pause"),
                               ("Hey Watson, read what's on the page", "page")):
            self.assertEqual(vc.match(heard, {}, needs_wake=True), command, heard)

    def test_always_mode_ignores_speech_without_the_wake_phrase(self) -> None:
        self.assertIsNone(vc.match("read the page", {}, needs_wake=True))
        self.assertIsNone(vc.match("we should stop there", {}, needs_wake=True))

    def test_stop_wins_even_with_the_reading_running_on_behind_it(self) -> None:
        heard = "the backup ran hey watson stop and the log was truncated"
        self.assertEqual(vc.match(heard, {}, needs_wake=True), "stop")

    def test_hotkey_mode_needs_no_wake_phrase(self) -> None:
        self.assertEqual(vc.match("Read the page please.", {}, needs_wake=False), "page")

    def test_a_taught_phrase_works(self) -> None:
        learned = {"hairy tree the page": "page"}
        self.assertEqual(vc.match("Hairy tree the page!", learned, True), "page")

    def test_only_short_phrases_can_be_taught(self) -> None:
        self.assertEqual(vc.teachable("Go on, then."), "go on then")
        self.assertIsNone(vc.teachable("one two three four five six seven eight nine"))
        self.assertIsNone(vc.teachable("..."))

    def test_learned_phrases_survive_a_restart(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "voice_commands.json"
            vc.save_learned({"go on": "resume", "bad": "nonsense"}, path)
            self.assertEqual(vc.load_learned(path), {"go on": "resume"})


class QuestionTests(unittest.TestCase):
    def test_the_question_keeps_its_own_words(self) -> None:
        self.assertEqual(vc.question("Hey Watson, ask Claude: what's an index?", True),
                         "what's an index?")
        self.assertEqual(vc.question("hey Watson ask cloud why is SQL slow", True),
                         "why is SQL slow")

    def test_always_mode_needs_the_wake_phrase(self) -> None:
        self.assertIsNone(vc.question("ask Claude about it", True))
        self.assertEqual(vc.question("Ask Claude about it.", False), "about it.")

    def test_other_commands_are_not_questions(self) -> None:
        self.assertIsNone(vc.question("Hey Watson, read the page", True))
        self.assertEqual(vc.question("Hey Watson, ask Claude.", True), "")


class ChatTests(unittest.TestCase):
    FAKE = (
        "import json, sys\n"
        "said = sys.stdin.read()\n"
        "resumed = sys.argv[sys.argv.index('--resume') + 1] if '--resume' in sys.argv else 'none'\n"
        "print(json.dumps({'result': said + ' after ' + resumed, 'session_id': 's1'}))\n"
    )

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        script = Path(folder.name) / "fake.py"
        script.write_text(self.FAKE, "utf-8")
        self.chat = ClaudeChat([sys.executable, str(script)], Path(folder.name))

    def _reply(self) -> tuple[bool, str]:
        return self.chat.replies.get(timeout=10)

    def test_a_follow_up_continues_the_conversation(self) -> None:
        self.chat.ask("one")
        self.assertEqual(self._reply(), (True, "one after none"))
        self.chat.ask("two")
        self.assertEqual(self._reply(), (True, "two after s1"))
        self.chat.reset()
        self.chat.ask("three")
        self.assertEqual(self._reply(), (True, "three after none"))

    def test_a_missing_program_is_reported(self) -> None:
        chat = ClaudeChat(["no-such-program-xyz"], Path.cwd())
        chat.ask("hi")
        self.assertFalse(chat.replies.get(timeout=10)[0])


class PageTextTests(unittest.TestCase):
    """A stand-in for uiautomation: no window is opened."""

    def _read(self, *controls) -> str:
        root = SimpleNamespace(ControlTypeName="WindowControl",
                               GetChildren=lambda: list(controls))
        fake = SimpleNamespace(
            ControlFromHandle=lambda hwnd: root,
            PatternId=SimpleNamespace(TextPattern=1, ValuePattern=2))
        with mock.patch.dict(sys.modules, {"uiautomation": fake}):
            return voice_listener._window_text(1)

    def _control(self, kind: str, value: str, password: bool = False):
        pattern = SimpleNamespace(Value=value)
        return SimpleNamespace(
            ControlTypeName=kind, IsPassword=password, GetChildren=lambda: [],
            GetPattern=lambda wanted: pattern if wanted == 2 else None)

    def test_a_control_that_fails_is_skipped(self) -> None:
        class Broken:
            @property
            def ControlTypeName(self):
                raise OSError("gone")

        self.assertEqual(
            self._read(Broken(), self._control("EditControl", "still read")),
            "still read")

    def test_password_boxes_are_never_read(self) -> None:
        self.assertEqual(
            self._read(self._control("EditControl", "hunter2", password=True)), "")


class TalkOverTests(unittest.TestCase):
    """Holding the talk key pauses the reading; letting go resumes it."""

    def setUp(self) -> None:
        reader = SimpleNamespace(state_name="speaking", prefs={"voice_mode": "off"})

        def toggle() -> None:
            reader.state_name = ("paused" if reader.state_name == "speaking"
                                 else "speaking")

        reader.toggle_pause = toggle
        self.reader = reader
        self.control = VoiceControl(reader)

    def test_reading_resumes_after_talking(self) -> None:
        self.control.handle(["TALK", "1"])
        self.assertEqual(self.reader.state_name, "paused")
        self.control.handle(["TALK", "0"])
        self.assertEqual(self.reader.state_name, "speaking")

    def test_asking_for_a_pause_keeps_it_paused(self) -> None:
        self.control.handle(["TALK", "1"])
        self.control.run("pause")
        self.control.handle(["TALK", "0"])
        self.assertEqual(self.reader.state_name, "paused")


class RoutingTests(unittest.TestCase):
    """Claude hears everything, and may hand a question to the local model."""

    def setUp(self) -> None:
        self.spoken: list[tuple[str, str]] = []
        reader = SimpleNamespace(
            state_name="idle", prefs={"voice_mode": "off"},
            _set_status=lambda text: None, _push_snapshot=lambda: None,
            speak=lambda text, who, summary: self.spoken.append((who, text)),
            engine=SimpleNamespace(speak=lambda text: None))
        self.control = VoiceControl(reader)
        self.control.chat.command = ["claude"]
        self.control.claude_open = lambda: True
        self.claude: list[str] = []
        self.local: list[str] = []
        self.control.chat.ask = self.claude.append

        def ask_local(question: str, **marks) -> None:
            self.control.local.last_question = question
            self.local.append(question)

        self.control.local.ask = ask_local

    def _say(self, heard: str) -> None:
        self.control._heard(heard, "always")

    def _replies(self, chat: str, ok: bool, text: str) -> None:
        getattr(self.control, chat).replies.put((ok, text))
        self.control.poll()

    def test_ask_claude_that_never_passes_on_a_local_question(self) -> None:
        self._say("Hey Watson, local, what is my password hunter2 for")
        self._replies("local", True, "It is for the router.")
        for words in ("Hey Watson, ask Claude that", "Hey Watson, ask Claude"):
            self._say(words)
        self.assertEqual(self.claude, [])

    def test_ask_claude_that_stays_blocked_after_another_question(self) -> None:
        self._say("Hey Watson, local, what is my password hunter2 for")
        self._replies("local", True, "It is for the router.")
        self._say("Hey Watson, what is an index in a database?")
        self._say("Hey Watson, ask Claude that")
        self.assertEqual(self.claude, ["what is an index in a database?"])

    def test_a_follow_up_to_a_local_answer_stays_local(self) -> None:
        self._say("Hey Watson, local, my safe code is tulip, is that guessable")
        self._replies("local", True, "Yes, fairly.")
        self.control._awake_until = time.monotonic() + 8
        self.control._heard("what about tulip with a capital T", "always", 1.0)
        self.assertEqual(self.claude, [])
        self.assertEqual(self.local[-1], "what about tulip with a capital T")

    def test_a_follow_up_to_claude_still_goes_to_claude(self) -> None:
        self._say("Hey Watson, what is an index in a database?")
        self._replies("chat", True, "A lookup structure.")
        self.control._awake_until = time.monotonic() + 8
        self.control._heard("and what is a clustered one", "always", 1.0)
        self.assertEqual(self.claude[-1], "and what is a clustered one")

    def test_no_need_to_name_claude(self) -> None:
        self._say("Hey Watson, what is an index?")
        self.assertEqual((self.claude, self.local), (["what is an index?"], []))

    def test_claude_can_hand_a_question_to_the_local_model(self) -> None:
        self._say("Hey Watson, how many feet in a mile?")
        self._replies("chat", True, "LOCAL: how many feet are in a mile")
        self.assertEqual(self.local, ["how many feet are in a mile"])
        self.assertEqual(self.spoken, [])
        self._replies("local", True, "5280.")
        self.assertEqual(self.spoken, [("Watson", "5280.")])
        self._say("Hey Watson, and in two miles?")
        self.assertIn("5280.", self.claude[-1])  # Claude is told the answer

    def test_naming_claude_means_it_answers_itself(self) -> None:
        self._say("Hey Watson, ask Claude what is an index?")
        self.assertEqual(self.claude, ["Answer this yourself: what is an index?"])

    def test_a_local_question_never_reaches_claude(self) -> None:
        self._say("Hey Watson, local, what is my salary band?")
        self._replies("local", True, "A secret.")
        self._say("Hey Watson, what is an index?")
        self.assertEqual(self.local, ["what is my salary band?"])
        self.assertEqual(self.claude, ["what is an index?"])

    def test_offline_when_the_claude_app_is_closed(self) -> None:
        self.control.claude_open = lambda: False
        self._say("Hey Watson, what is an index?")
        self.assertEqual((self.claude, self.local), ([], ["what is an index?"]))
        self._replies("local", True, "A lookup structure.")
        self.assertEqual(self.spoken, [("Watson", "A lookup structure.")])

    def test_asking_for_claude_while_it_is_closed_says_so(self) -> None:
        self.control.claude_open = lambda: False
        self._say("Hey Watson, ask Claude what is an index?")
        self._replies("local", True, "A lookup structure.")
        self.assertEqual(self.spoken[0][1], "Claude is closed. A lookup structure.")

    def test_a_hand_off_is_found_after_a_preamble(self) -> None:
        self._say("Hey Watson, hi there friend")
        self._replies("chat", True, "Small talk.\n\nLOCAL: hi there friend")
        self.assertEqual((self.local, self.spoken), (["hi there friend"], []))

    def test_a_failed_hand_off_goes_back_to_claude_once(self) -> None:
        self._say("Hey Watson, hi there friend")
        self._replies("chat", True, "LOCAL: hi there friend")
        self._replies("local", False, "refused")
        self.assertEqual(self.claude[-1], "Answer this yourself: hi there friend")
        self._replies("chat", True, "LOCAL: hi there friend")
        self.assertEqual(len(self.local), 1)

    def test_ask_claude_alone_passes_on_the_last_offline_question(self) -> None:
        self.control.claude_open = lambda: False
        self._say("Hey Watson, what is an index?")  # answered offline, not "local"
        self.control.claude_open = lambda: True
        self._say("Hey Watson, ask Claude that.")
        self.assertEqual(self.claude, ["Answer this yourself: what is an index?"])

    def test_the_local_model_covers_when_claude_fails(self) -> None:
        self._say("Hey Watson, what is an index?")
        self._replies("chat", False, "offline")
        self.assertEqual(self.local, ["what is an index?"])

    def test_one_or_two_stray_words_are_not_sent(self) -> None:
        self._say("Hey Watson, hairy tree")
        self.assertEqual((self.claude, self.local), ([], []))
        self.assertEqual(self.control.unmatched, "hey watson hairy tree")

    def test_nothing_is_sent_without_the_wake_phrase(self) -> None:
        self._say("what is an index")
        self.assertEqual((self.claude, self.local), ([], []))


class CallingTests(unittest.TestCase):
    """Saying only the name, or tapping the key, still gets an answer."""

    def setUp(self) -> None:
        self.said: list[str] = []
        reader = SimpleNamespace(
            state_name="idle", prefs={"voice_mode": "off"},
            _set_status=lambda text: None, _push_snapshot=lambda: None,
            stop=lambda: self.said.append("stopped"),
            engine=SimpleNamespace(speak=self.said.append))
        self.control = VoiceControl(reader)

    def test_the_name_alone_is_answered_and_the_next_words_count(self) -> None:
        self.control._heard("Hey Watson.", "always")
        self.assertEqual(self.said, ["Yes?"])
        self.control._heard("Yes?", "always")  # the mic hearing the reply
        self.control._heard("Stop.", "always")
        self.assertEqual(self.said, ["Yes?", "stopped"])

    def test_the_reply_running_into_the_command_is_ignored(self) -> None:
        self.control._heard("Hey Watson.", "always")
        self.control._heard("Yes? Stop.", "always")
        self.assertEqual(self.said, ["Yes?", "stopped"])

    def test_the_name_is_needed_again_after_a_while(self) -> None:
        self.control._heard("Hey Watson.", "always")
        self.control._awake_until = 0.0
        self.control._heard("Stop.", "always")
        self.assertEqual(self.said, ["Yes?"])

    def test_a_tap_of_the_talk_key_says_to_hold_it(self) -> None:
        self.control.handle(["AUDIO", "0.2", "0.00002"])
        self.assertEqual(self.said, ["Hold the keys down while you talk."])
        self.control.handle(["AUDIO", "1.8", "0.14"])
        self.assertEqual(len(self.said), 1)


class SavedChoiceTests(unittest.TestCase):
    def _control(self, **prefs):
        reader = SimpleNamespace(
            state_name="idle", prefs={"voice_mode": "off", **prefs},
            _set_status=lambda text: None, _push_snapshot=lambda: None)
        return VoiceControl(reader)

    def test_the_listening_mode_is_saved_when_chosen(self) -> None:
        with mock.patch("voice_control.settings.save") as save:
            self._control().set_mode("off")
        save.assert_called_once()

    def test_nothing_is_logged_unless_asked(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "voice.log"
            with mock.patch("voice_control.LOG_PATH", path):
                self._control()._log(["READY"])
                self.assertFalse(path.exists())
                self._control(voice_debug=True)._log(["READY"])
                self.assertIn("READY", path.read_text("utf-8"))


class MissedSpeechTests(unittest.TestCase):
    def setUp(self) -> None:
        self.said: list[str] = []
        reader = SimpleNamespace(
            state_name="idle", prefs={"voice_mode": "off"},
            _set_status=lambda text: None, _push_snapshot=lambda: None,
            stop=lambda: self.said.append("stopped"),
            engine=SimpleNamespace(speak=self.said.append))
        self.control = VoiceControl(reader)

    def test_a_call_it_cannot_place_is_answered(self) -> None:
        self.control._heard("Hey Watson, hairy tree.", "always")
        self.assertEqual(self.said, ["Sorry, I didn't catch that."])

    def test_speech_without_the_name_gets_no_reply(self) -> None:
        self.control._heard("hairy tree", "always")
        self.assertEqual(self.said, [])

    def test_a_long_sentence_counts_if_it_began_in_time(self) -> None:
        self.control._awake_until = time.monotonic() - 2  # arrived late
        self.control._heard("Stop.", "always", seconds=5.0)  # began before
        self.assertEqual(self.said, ["stopped"])


class FollowUpTests(unittest.TestCase):
    """For a few seconds after an answer, no wake phrase is needed."""

    def setUp(self) -> None:
        self.said: list[str] = []
        self.asked: list[str] = []
        reader = SimpleNamespace(
            state_name="idle", prefs={"voice_mode": "off"}, pieces=[], index=0,
            _set_status=lambda text: None, _push_snapshot=lambda: None,
            engine=SimpleNamespace(speak=self.said.append, stop=lambda: None))
        reader._finish = lambda advance=True: setattr(reader, "state_name", "idle")
        reader.stop = lambda: setattr(reader, "state_name", "idle")

        def speak(text, scope, summary=None):
            reader.state_name, reader.pieces, reader.index = "speaking", [text], 0

        reader.speak = speak
        self.reader = reader
        self.control = VoiceControl(reader)
        self.control.chat = SimpleNamespace(
            notices=queue.Queue(),
            available=True, ask=self.asked.append, cancel=lambda: None,
            replies=queue.Queue())
        self.control.claude_open = lambda: True
        self.reader.prefs["voice_mode"] = "always"

    def _answer(self, finish: bool = True) -> None:
        self.control._answer("Claude", True, "Statistics may be stale.")
        self.control.poll()
        if finish:
            self.reader.state_name = "idle"
            self.control.poll()

    def test_a_follow_up_needs_no_name(self) -> None:
        self._answer()
        self.control._heard("how do I check that", "always", 2.0)
        self.assertEqual(self.asked, ["how do I check that"])

    def test_yes_stays_part_of_a_follow_up(self) -> None:
        self._answer()
        self.control._heard("yes show me how", "always", 2.0)
        self.assertEqual(self.asked, ["yes show me how"])

    def test_its_own_voice_is_never_a_follow_up(self) -> None:
        self._answer()
        self.control._heard("the statistics may be stale", "reading", 2.0)
        self.assertEqual(self.asked, [])

    def test_a_stray_word_does_not_use_up_the_window(self) -> None:
        self._answer()
        self.control._heard("okay", "always", 1.0)
        self.control._heard("how do I check that", "always", 2.0)
        self.assertEqual(self.asked, ["how do I check that"])

    def test_one_follow_up_per_answer(self) -> None:
        self._answer()
        self.control._heard("how do I check that", "always", 2.0)
        self.control._heard("did you see the game", "always", 2.0)
        self.assertEqual(self.asked, ["how do I check that"])

    def test_stopping_it_closes_the_door(self) -> None:
        self._answer(finish=False)
        self.control._heard("Hey Watson, stop.", "reading", 2.0)
        self.control.poll()
        self.control._heard("how do I check that", "always", 2.0)
        self.assertEqual(self.asked, [])

    def test_reading_a_page_opens_no_window(self) -> None:
        self.reader.speak("A long page.", "page")
        self.control.poll()
        self.reader.state_name = "idle"
        self.control.poll()
        self.control._heard("how do I check that", "always", 2.0)
        self.assertEqual(self.asked, [])


class ReadingCutTests(unittest.TestCase):
    """The reader's voice must not run into what the user says next."""

    def test_the_end_of_reading_cuts_the_utterance(self) -> None:
        segmenter = Segmenter()
        segmenter.busy = True
        for i in range(20):
            segmenter.feed(i, 0.9)
        self.assertEqual(len(segmenter.set_busy(False)), 20)
        for i in range(20):
            segmenter.feed(i, 0.9)
        for _ in range(100):
            done = segmenter.feed(0, 0.0)
            if done:
                break
        self.assertFalse(segmenter.during_reading)

    def test_an_utterance_heard_while_reading_is_marked(self) -> None:
        segmenter = Segmenter()
        segmenter.busy = True
        for i in range(20):
            segmenter.feed(i, 0.9)
        for _ in range(100):
            if segmenter.feed(0, 0.0):
                break
        self.assertTrue(segmenter.during_reading)


class DispatchTests(unittest.TestCase):
    """Every kind of line from the listener reaches its handler."""

    def test_heard_and_exit(self) -> None:
        said = []
        reader = SimpleNamespace(
            state_name="idle", prefs={"voice_mode": "off"},
            _set_status=said.append, _push_snapshot=lambda: None,
            stop=lambda: said.append("stopped"))
        control = VoiceControl(reader)
        line = base64.b64encode(b"Hey Watson, stop.").decode("ascii")
        control.handle(["HEARD", line, "always"])
        control.handle(["ERR", "no microphone"])
        control.handle(["EXIT"])
        self.assertEqual(said, ["stopped", "Voice commands: no microphone",
                                "Voice commands stopped"])


class DesktopAppTests(unittest.TestCase):
    def test_only_the_desktop_app_counts(self) -> None:
        self.assertTrue(is_desktop_app(
            r"C:\Program Files\WindowsApps\Claude_1.0_x64__abc\app\claude.exe"))
        self.assertTrue(is_desktop_app(
            r"C:\Users\a\AppData\Local\AnthropicClaude\app-1\claude.exe"))
        self.assertFalse(is_desktop_app(r"C:\Users\a\.local\bin\claude.exe"))


class LocalChatTests(unittest.TestCase):
    def test_a_follow_up_carries_the_conversation(self) -> None:
        seen = []

        def send(messages, model):
            seen.append([m["content"] for m in messages[1:]])
            return "<think>hmm</think> answer"

        chat = LocalChat("m", send)
        chat.ask("one")
        self.assertEqual(chat.replies.get(timeout=5), (True, "answer"))
        chat.ask("two")
        chat.replies.get(timeout=5)
        self.assertEqual(seen[-1], ["one", "answer", "two"])

    def test_no_server_is_reported_not_raised(self) -> None:
        def send(messages, model):
            raise Unavailable("refused")

        chat = LocalChat("m", send)
        chat.ask("hi")
        self.assertFalse(chat.replies.get(timeout=5)[0])


class SegmenterTests(unittest.TestCase):
    def _run(self, levels: list[float]) -> list[int]:
        segmenter = Segmenter()
        found = []
        for level in levels:
            utterance = segmenter.feed("x", level)
            if utterance:
                found.append(len(utterance))
        return found

    def test_while_reading_the_pieces_are_short_and_overlap(self) -> None:
        segmenter = Segmenter()
        segmenter.busy = True
        heard = [segmenter.feed(i, 0.9) for i in range(400)]
        first, second = [piece for piece in heard if piece][:2]
        self.assertEqual(len(first), Segmenter.BUSY_BLOCKS)
        self.assertEqual(second[:Segmenter.OVERLAP], first[-Segmenter.OVERLAP:])

    def test_speech_followed_by_silence_is_one_utterance(self) -> None:
        self.assertEqual(len(self._run([0.0] * 20 + [0.9] * 30 + [0.0] * 40)), 1)

    def test_a_wavering_score_does_not_end_the_utterance(self) -> None:
        self.assertEqual(self._run([0.9] * 10 + [0.4] * 100), [])

    def test_silence_and_clicks_are_nothing(self) -> None:
        self.assertEqual(self._run([0.0] * 100), [])
        self.assertEqual(self._run([0.0] * 20 + [0.9] * 2 + [0.0] * 40), [])

    def test_endless_noise_is_cut_into_bounded_pieces(self) -> None:
        self.assertTrue(all(n <= 1000 for n in self._run([0.9] * 2500)))


if __name__ == "__main__":
    unittest.main()
