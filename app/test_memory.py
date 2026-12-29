"""Watson's memory across sessions. Silent; only temporary folders are used."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import memory
from claude_chat import ClaudeChat
from local_chat import LocalChat
from voice_control import VoiceControl


class FolderCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.folder = Path(self._temp.name) / "memory"


class AcrossSessionsTests(FolderCase):
    def test_the_next_session_remembers(self) -> None:
        memory.Memory(self.folder).add("You", "my project is called Watson")
        later = memory.Memory(self.folder)
        self.assertEqual(later.session, 2)
        context = later.context(include_private=False)
        self.assertIn("my project is called Watson", context)
        self.assertIn("session 1", context)

    def test_opening_without_talking_uses_no_session_number(self) -> None:
        memory.Memory(self.folder)
        memory.Memory(self.folder)
        self.assertEqual(memory.Memory(self.folder).session, 1)

    def test_private_messages_stay_off_the_claude_side(self) -> None:
        first = memory.Memory(self.folder)
        first.add("You", "my blood pressure is high", private=True)
        later = memory.Memory(self.folder)
        self.assertNotIn("blood pressure", later.context(include_private=False))
        self.assertIn("blood pressure", later.context(include_private=True))

    def test_the_saved_files_are_not_readable(self) -> None:
        memory.Memory(self.folder).add("You", "plainly secret words")
        self.assertNotIn(b"plainly secret", (self.folder / "state.bin").read_bytes())

    def test_a_file_that_cannot_be_opened_is_left_alone(self) -> None:
        self.folder.mkdir(parents=True)
        (self.folder / "state.bin").write_bytes(b"not ours")
        with self.assertRaises(ValueError):
            memory.Memory(self.folder)
        self.assertEqual((self.folder / "state.bin").read_bytes(), b"not ours")


class FlushTests(FolderCase):
    def setUp(self) -> None:
        super().setUp()
        self.summarised: list[list[str]] = []

    def _summarize(self, old: str, messages: list[dict]) -> str:
        self.summarised.append([m["text"] for m in messages])
        return f"{old} {len(messages)} more".strip()

    def test_fifty_messages_are_archived_and_summarised(self) -> None:
        keeper = memory.Memory(self.folder, self._summarize)
        flushed: list[int] = []
        keeper.on_flush.append(lambda messages: flushed.append(len(messages)))
        for i in range(50):
            keeper.add("You", f"message {i}")
        keeper.wait()
        self.assertEqual(flushed, [50])
        self.assertEqual(keeper.buffer, [])
        self.assertEqual(len(list(keeper.archived())), 50)
        self.assertEqual(len(keeper.recent), 20)
        self.assertEqual(keeper.summary(), "20 more 20 more 10 more")  # in batches

    def test_a_large_buffer_is_archived_early(self) -> None:
        keeper = memory.Memory(self.folder)
        keeper.add("You", "x" * 100_000)
        self.assertEqual(len(list(keeper.archived())), 1)

    def test_private_messages_are_not_summarised(self) -> None:
        keeper = memory.Memory(self.folder, self._summarize)
        keeper.add("You", "keep this to yourself", private=True)
        for i in range(49):
            keeper.add("You", f"message {i}")
        keeper.wait()
        self.assertNotIn("keep this to yourself", sum(self.summarised, []))

    def test_a_failed_summary_is_tried_again(self) -> None:
        def broken(old: str, messages: list[dict]) -> str:
            raise memory.local_model.Unavailable("off")

        keeper = memory.Memory(self.folder, broken)
        for i in range(50):
            keeper.add("You", f"message {i}")
        keeper.wait()
        later = memory.Memory(self.folder, self._summarize)
        later.catch_up()
        self.assertEqual(sum(self.summarised, [])[0], "message 0")

    def test_what_the_last_twenty_miss_is_summarised_at_the_start(self) -> None:
        keeper = memory.Memory(self.folder)
        for i in range(30):
            keeper.add("You", f"message {i}")
        later = memory.Memory(self.folder, self._summarize)
        later.catch_up()
        self.assertEqual(sum(self.summarised, []), [f"message {i}" for i in range(10)])
        self.assertIn("10 more", later.context(include_private=False))


class ChatBackgroundTests(unittest.TestCase):
    def test_claude_gets_it_with_the_first_question_only(self) -> None:
        sent: list[str] = []

        def run(command, input, **kwargs):
            sent.append(input)
            return SimpleNamespace(stdout='{"result": "ok", "session_id": "s1"}')

        with tempfile.TemporaryDirectory() as folder, \
                mock.patch("claude_chat.subprocess.run", run):
            chat = ClaudeChat(["claude"], Path(folder))
            chat.background = lambda: "REMEMBERED\n\n"
            chat._run(0, "first")
            chat._run(0, "second")
        self.assertEqual(sent, ["REMEMBERED\n\nfirst", "second"])

    def test_the_local_model_gets_it_until_a_new_chat(self) -> None:
        systems: list[str] = []

        def send(messages, model):
            systems.append(messages[0]["content"])
            return "ok"

        chat = LocalChat(send=send)
        chat.background = lambda: "REMEMBERED"
        chat._run(0, "first")
        chat.reset()
        chat._run(chat._job, "second")
        self.assertIn("REMEMBERED", systems[0])
        self.assertNotIn("REMEMBERED", systems[1])


class RecordingTests(FolderCase):
    def setUp(self) -> None:
        super().setUp()
        reader = SimpleNamespace(
            state_name="idle", pieces=[], index=0,
            prefs={"voice_mode": "off", "memory_folder": str(self.folder)},
            _set_status=lambda text: None, _push_snapshot=lambda: None,
            _finish=lambda advance=True: None,
            speak=lambda text, scope, summary=None: None,
            engine=SimpleNamespace(speak=lambda text: None, stop=lambda: None))
        self.control = VoiceControl(reader)
        self.control.chat.ask = lambda question: None
        self.control.local.ask = lambda question, **marks: setattr(
            self.control.local, "last_question", question)
        self.control.chat.command = ["claude"]
        self.control.claude_open = lambda: True

    def _saved(self) -> list[tuple[str, str, bool]]:
        return [(m["who"], m["text"], m["private"])
                for m in memory.Memory(self.folder).earlier]

    def test_a_question_and_its_answer_are_kept(self) -> None:
        self.control._heard("Hey Watson, what is an index", "always")
        self.control._answer("Claude", True, "A lookup structure.")
        self.assertEqual(self._saved(), [
            ("You", "what is an index", False),
            ("Claude", "A lookup structure.", False)])

    def test_a_local_question_is_kept_as_private(self) -> None:
        self.control._heard("Hey Watson, local, remind me of my pin", "always")
        self.control._answer("Watson", True, "I don't know it.")
        self.assertEqual([private for _who, _text, private in self._saved()],
                         [True, True])


if __name__ == "__main__":
    unittest.main()
