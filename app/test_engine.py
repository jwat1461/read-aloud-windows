"""Live round-trip tests against the PowerShell SAPI server.

These are integration tests: they start a real PowerShell process and the WAV test
renders real audio. Speaking happens at low volume so running them is not startling.

    python -m unittest test_engine -v
"""

import array
import base64
import math
import queue
import subprocess
import tempfile
import time
import unittest
import wave
from pathlib import Path

import pacing
import settings
from speech_engine import SpeechEngine

TIMEOUT = 25.0


class EngineRoundTrip(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = SpeechEngine()
        cls.assertTrue(cls.engine.alive, "speech server did not start")
        cls.ready = cls._await(cls, "READY")

    @classmethod
    def tearDownClass(cls):
        cls.engine.shutdown()

    def _await(self, tag, timeout=TIMEOUT):
        """Drain replies until one matching `tag` arrives."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                reply = self.engine.replies.get(timeout=0.2)
            except queue.Empty:
                continue
            if reply[0] == tag:
                return reply
            if reply[0] == "ERR":
                raise AssertionError(f"server error: {reply}")
            if reply[0] == "EXIT":
                raise AssertionError("server exited unexpectedly")
        raise AssertionError(f"timed out waiting for {tag}")

    def test_01_server_announced_ready(self):
        self.assertEqual(self.ready[0], "READY")

    def test_02_lists_installed_voices(self):
        self.engine.list_voices()
        reply = self._await("VOICES")
        voices = [v for v in reply[1:] if v]
        self.assertGreater(len(voices), 0, "no SAPI voices installed")
        print(f"\n    voices: {', '.join(voices)}")
        type(self).voices = voices

    def test_03_selects_each_voice(self):
        for name in self.voices:
            self.engine.set_voice(name)
            self.assertEqual(self._await("OK")[1], "VOICE")

    def test_04_rejects_unknown_voice_without_dying(self):
        self.engine.set_voice("No Such Voice 9000")
        deadline = time.monotonic() + TIMEOUT
        saw_error = False
        while time.monotonic() < deadline:
            try:
                reply = self.engine.replies.get(timeout=0.2)
            except queue.Empty:
                continue
            if reply[0] == "ERR":
                saw_error = True
                break
            if reply[0] == "OK" and reply[1] == "VOICE":
                break
        self.assertTrue(saw_error, "expected an ERR reply for an unknown voice")
        self.assertTrue(self.engine.alive, "server died on a bad voice name")
        self.engine.set_voice(self.voices[0])
        self._await("OK")

    def test_05_rate_and_volume_accepted(self):
        for rate in (-10, 0, 5, 10):
            self.engine.set_rate(rate)
            self.assertEqual(self._await("OK")[1], "RATE")
        self.engine.set_rate(0)
        self._await("OK")
        for vol in (0, 50, 100):
            self.engine.set_volume(vol)
            self.assertEqual(self._await("OK")[1], "VOLUME")

    def test_06_speaks_and_reports_completion(self):
        self.engine.set_volume(15)
        self._await("OK")
        self.engine.set_rate(4)
        self._await("OK")

        self.engine.speak("Testing one two three.")
        self.assertEqual(self._await("OK")[1], "SPEAK")

        saw_speaking = False
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            self.engine.poll_state()
            state = self._await("STATE")
            if state[1] == "Speaking":
                saw_speaking = True
            if state[2] == "1":
                break
            time.sleep(0.1)
        else:
            self.fail("utterance never reported completion")

        self.assertTrue(saw_speaking, "never observed the Speaking state")

    def test_07_pause_resume_stop(self):
        self.engine.set_rate(-2)
        self._await("OK")
        self.engine.speak("One two three four five six seven eight nine ten.")
        self._await("OK")

        time.sleep(0.6)
        self.engine.pause()
        self._await("OK")
        self.engine.poll_state()
        self.assertEqual(self._await("STATE")[1], "Paused")

        self.engine.resume()
        self._await("OK")
        self.engine.poll_state()
        self.assertIn(self._await("STATE")[1], ("Speaking", "Ready"))

        # Stop while paused used to wedge the engine; make sure it recovers.
        self.engine.pause()
        self._await("OK")
        self.engine.stop()
        self._await("OK")
        self.engine.poll_state()
        state = self._await("STATE")
        self.assertEqual(state[1], "Ready")
        self.assertEqual(state[2], "1")

    def test_08_speaks_again_after_a_stop(self):
        self.engine.speak("Still alive.")
        self.assertEqual(self._await("OK")[1], "SPEAK")
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            self.engine.poll_state()
            if self._await("STATE")[2] == "1":
                return
            time.sleep(0.1)
        self.fail("engine did not finish speaking after a stop")

    def test_09_unicode_and_pipes_survive_the_protocol(self):
        self.engine.set_volume(10)
        self._await("OK")
        self.engine.speak("Café | résumé | naïve — em dash, and a\nnewline.")
        self.assertEqual(self._await("OK")[1], "SPEAK")
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            self.engine.poll_state()
            if self._await("STATE")[2] == "1":
                return
            time.sleep(0.1)
        self.fail("unicode utterance never completed")

    def test_10_saves_a_playable_wav(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out.wav"
            self.engine.save_wav(str(path), "Saving this sentence to disk.")
            self.assertEqual(self._await("OK", timeout=40)[1], "SAVE")

            self.assertTrue(path.exists(), "no WAV file produced")
            self.assertGreater(path.stat().st_size, 1000, "WAV file is suspiciously small")
            with wave.open(str(path)) as wav:
                frames = wav.getnframes()
                seconds = frames / wav.getframerate()
            self.assertGreater(seconds, 0.5, "WAV holds almost no audio")
            print(f"\n    wrote {path.stat().st_size:,} bytes / {seconds:.1f}s of audio")

    def test_11_unknown_command_is_reported_not_fatal(self):
        self.engine._send("FLURB")
        reply = self._await("ERR")
        self.assertIn("unknown command", reply[1].lower())
        self.assertTrue(self.engine.alive)

    def test_12_ssml_speaks_and_acks_as_speak(self):
        """A paced utterance is SPEAK to a client: same ack, same completion."""
        self.engine.set_volume(10)
        self._await("OK")
        self.engine.set_rate(3)
        self._await("OK")
        text = 'The p-value was 0.05 & "ANOVA" agreed.'
        pace = pacing.score_chunk(text, set(), settings.ADAPTIVE_PACE_DEFAULTS, "paragraph")
        rendered = pacing.render(text, pace, 3, settings.ADAPTIVE_PACE_DEFAULTS, prefix="Brief:")
        self.assertIn("<break", rendered.body)
        self.engine.speak_ssml(rendered.body)
        self.assertEqual(self._await("OK")[1], "SPEAK")
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            self.engine.poll_state()
            if self._await("STATE")[2] == "1":
                break
            time.sleep(0.1)
        else:
            self.fail("SSML utterance never completed")
        self.engine.set_rate(0)
        self._await("OK")


# Speaks one SSML body the way speech_server.ps1 does -- same <speak> opener,
# built from the voice's culture -- but to a WAV file or to nowhere, and
# reports SpeakProgress. Silent: nothing reaches the speakers.
_PROBE = r"""
param([string]$BodyB64, [int]$Rate, [string]$Wav)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SelectVoice('Microsoft Zira Desktop'); $s.Rate = $Rate
if ($Wav) { $s.SetOutputToWaveFile($Wav) } else { $s.SetOutputToNull() }
$open = "<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='" +
    $s.Voice.Culture.Name + "'>"
$body = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($BodyB64))
Register-ObjectEvent $s SpeakProgress -SourceIdentifier sp | Out-Null
$s.SpeakSsml($open + $body + '</speak>')
Start-Sleep -Milliseconds 200
"OPEN|" + $open.Length
foreach ($e in Get-Event -SourceIdentifier sp -ErrorAction SilentlyContinue) {
    $a = $e.SourceEventArgs
    "P|" + $a.CharacterPosition + "|" + $a.CharacterCount + "|" +
        [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($a.Text))
}
$s.SetOutputToNull(); $s.Dispose()
exit 0
"""


def _probe(body: str, rate: int = 3, wav: str = "") -> tuple[int, list[tuple[int, int, str]]]:
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "probe.ps1"
        script.write_text(_PROBE, "utf-8-sig")
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(script), "-BodyB64",
             base64.b64encode(body.encode("utf-8")).decode("ascii"),
             "-Rate", str(rate), "-Wav", wav],
            capture_output=True, text=True, timeout=60,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    if "OPEN|" not in out.stdout:
        raise AssertionError(f"probe failed ({out.returncode}): {out.stderr.strip()}")
    open_len, events = 0, []
    for line in out.stdout.splitlines():
        parts = line.strip().split("|")
        if parts[0] == "OPEN":
            open_len = int(parts[1])
        elif parts[0] == "P":
            events.append((int(parts[1]), int(parts[2]),
                           base64.b64decode(parts[3]).decode("utf-8")))
    return open_len, events


def _longest_gap_ms(path: str) -> float:
    """Longest stretch of silence between the first and last sound."""
    with wave.open(path) as w:
        rate = w.getframerate()
        samples = array.array("h", w.readframes(w.getnframes()))
    n = rate * 5 // 1000
    env = [math.sqrt(sum(x * x for x in samples[i:i + n]) / n)
           for i in range(0, len(samples) - n, n)]
    loud = [e > max(env) * 0.02 for e in env]
    first, last = loud.index(True), len(loud) - 1 - loud[::-1].index(True)
    best = run = 0
    for on in loud[first:last + 1]:
        run = 0 if on else run + 1
        best = max(best, run)
    return best * 5


class SsmlAgainstSapi(unittest.TestCase):
    """What SAPI itself reports about the SSML pacing.py builds. Silent."""

    def test_offset_map_puts_speakprogress_on_the_right_source_words(self):
        """Addendum 3: a chunk with a <break> and a rate change mid-sentence.

        SpeakProgress positions index the SSML string, markup and all. Mapped
        back through the offset map, every one has to land on the word the
        plain-text read reports at that point in the source.
        """
        text = "Compute the z-score, then compare it; the p-value is 0.05 & falls here."
        b = pacing.SsmlBody(text)
        cut = text.index("the p-value")
        brk = text.index("then")
        for i in range(len(text)):
            if i == brk:
                b.tag(pacing.break_tag(300, 3))
            if i == cut:
                b.tag(pacing.prosody_open(-2))
            b.source(i)
        b.tag("</prosody>")
        rendered = b.build()
        self.assertIn("&amp;", rendered.body)

        # The same chunk with no markup at all is the reference for where
        # each word is: SAPI's own word positions, mapped the same way.
        plain = pacing.SsmlBody(text)
        for i in range(len(text)):
            plain.source(i)
        plain = plain.build()

        open_len, ssml_events = _probe(rendered.body)
        plain_open, plain_events = _probe(plain.body)
        self.assertGreater(len(ssml_events), 10)

        mapped = []
        for pos, _count, word in ssml_events:
            src = rendered.source_offset(pos - open_len)
            self.assertTrue(text.startswith(word, src),
                            f"{word!r} mapped to {text[src:src + 12]!r}")
            mapped.append((src, word))
        expected = [(plain.source_offset(pos - plain_open), word)
                    for pos, _count, word in plain_events]
        # Compared as sets of positions: SAPI can raise two neighbouring
        # events out of order ("p-value" before "the" in the plain read).
        self.assertEqual(sorted(mapped), sorted(expected))

    def test_a_rendered_brief_chunk_maps_back_to_its_source_words(self):
        """What the apps actually send with adaptive pace on: render() output
        with a paragraph pause, token and clause breaks, a step, a cue and a
        trailer. Every word SAPI reports inside the chunk lands on itself."""
        text = ("The p-value was 0.05 & ANOVA agreed, the heteroscedasticity was "
                "modest, and the NIH data held up across all forty-two samples; "
                "nobody expected that.")
        cfg = settings.ADAPTIVE_PACE_DEFAULTS
        pace = pacing.score_chunk(text, set(), cfg, "paragraph")
        rendered = pacing.render(text, pace, 3, cfg, prefix="Brief:",
                                 suffix="End of brief. 3 sentences from 9.")
        self.assertNotEqual(rendered.step, 0)
        self.assertGreaterEqual(rendered.body.count("<break"), 3)

        open_len, events = _probe(rendered.body)
        first = rendered.progress[0][0]
        last = rendered.progress[-1][0]
        inside = [(pos - open_len, word) for pos, _c, word in events
                  if first <= pos - open_len <= last]
        self.assertGreater(len(inside), 15)
        for pos, word in inside:
            src = rendered.source_offset(pos)
            self.assertTrue(text.startswith(word, src), f"{word!r} -> {text[src:src + 12]!r}")
        # And every word a plain read of the chunk reports is reported here.
        plain = pacing.SsmlBody(text)
        for i in range(len(text)):
            plain.source(i)
        plain = plain.build()
        plain_open, plain_events = _probe(plain.body)
        self.assertEqual({rendered.source_offset(p) for p, _w in inside},
                         {plain.source_offset(pos - plain_open) for pos, _c, _w in plain_events})

    def test_breaks_are_heard_at_their_setting_at_every_step(self):
        """Settings milliseconds mean heard milliseconds, whatever the step."""
        for step in (-2, 0, 2):
            with self.subTest(step=step), tempfile.TemporaryDirectory() as tmp:
                wav = str(Path(tmp) / "b.wav")
                effective = 3 + step
                body = (pacing.prosody_open(step) if step else "") +                     "alpha " + pacing.break_tag(400, effective) + "bravo" +                     ("</prosody>" if step else "")
                _probe(body, rate=3, wav=wav)
                self.assertAlmostEqual(_longest_gap_ms(wav), 400, delta=70)


if __name__ == "__main__":
    unittest.main()
