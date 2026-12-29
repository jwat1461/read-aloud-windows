"""Silent tests for the optional Kokoro voices: no model, no audio device."""

from __future__ import annotations

import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

import kokoro_server
from speech_engine import NEURAL_VOICES, SpeechEngine


class ConversionTests(unittest.TestCase):
    def test_rate_maps_onto_kokoro_speed_range(self) -> None:
        self.assertEqual(kokoro_server.speed_for(0), 1.0)
        self.assertEqual(kokoro_server.speed_for(10), 2.0)
        self.assertEqual(kokoro_server.speed_for(-10), 0.5)

    def test_ssml_keeps_words_and_breaks(self) -> None:
        body = 'One &amp; two.<break time="450ms"/><prosody rate="0.9">Three</prosody>'
        self.assertEqual(
            kokoro_server.ssml_segments(body),
            [("One & two.", 450), ("Three", 0)],
        )


class PlayerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.written = 0

        def synth(text: str, voice: str, speed: float):
            return [0.5] * 24000

        def write(block) -> None:
            self.written += len(block)
            time.sleep(0.01)

        self.player = kokoro_server.Player(synth, write)

    def _wait_ready(self) -> None:
        deadline = time.time() + 5
        while self.player.state()[1] != 1:
            self.assertLess(time.time(), deadline, "never finished")
            time.sleep(0.01)

    def test_speaks_everything_then_reports_done(self) -> None:
        self.player.speak([("Hello.", 0)])
        self.assertEqual(self.player.state(), ("Speaking", 0))
        self._wait_ready()
        self.assertEqual(self.written, 24000)

    def test_pause_holds_and_stop_ends(self) -> None:
        self.player.speak([("Hello.", 0)])
        self.player.pause()
        self.assertEqual(self.player.state()[0], "Paused")
        time.sleep(0.1)
        held = self.written
        time.sleep(0.1)
        self.assertEqual(self.written, held)
        self.player.stop()
        self.assertEqual(self.player.state(), ("Ready", 1))
        self.assertLess(self.written, 24000)


FAKE_SERVER = """
    import sys
    print("READY|{tag}", flush=True)
    for line in sys.stdin:
        cmd = line.strip().split("|")[0]
        if cmd == "QUIT":
            break
        if cmd == "VOICES":
            print("VOICES|Windows Voice", flush=True)
        else:
            print("OK|{tag}|" + cmd, flush=True)
"""


class RoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        commands = []
        for tag in ("win", "ai"):
            script = Path(folder.name) / f"{tag}.py"
            script.write_text(textwrap.dedent(FAKE_SERVER.format(tag=tag)), "utf-8")
            commands.append([sys.executable, str(script)])
        self.engine = SpeechEngine(command=commands[0], neural_command=commands[1])
        self.addCleanup(self.engine.shutdown)

    def _await(self, *wanted: str) -> tuple[str, ...]:
        deadline = time.time() + 10
        while time.time() < deadline:
            reply = self.engine.replies.get(timeout=10)
            if reply[: len(wanted)] == wanted:
                return reply
        self.fail(f"no {wanted}")

    def test_voice_list_gains_the_ai_voices(self) -> None:
        self.engine.list_voices()
        reply = self._await("VOICES")
        self.assertEqual(reply[1:], ("Windows Voice", *NEURAL_VOICES))

    def test_commands_follow_the_chosen_voice(self) -> None:
        self.engine.set_voice(next(iter(NEURAL_VOICES)))
        self.engine.speak("hi")
        self._await("OK", "ai", "SPEAK")
        self.engine.set_voice("Windows Voice")
        self.engine.speak("hi")
        self._await("OK", "win", "SPEAK")

    def test_one_reply_per_command_across_voice_switches(self) -> None:
        self.engine.set_voice(next(iter(NEURAL_VOICES)))
        self.engine.set_rate(2)
        self.engine.set_volume(20)
        self.engine.set_voice("Windows Voice")
        time.sleep(1.5)  # both fake servers have answered by now
        replies = []
        while not self.engine.replies.empty():
            replies.append(self.engine.replies.get())
        verbs = sorted(r[-1] for r in replies if r[0] == "OK")
        self.assertEqual(verbs, ["RATE", "VOICE", "VOICE", "VOLUME"])


if __name__ == "__main__":
    unittest.main()
