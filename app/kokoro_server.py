"""Kokoro speech server: the same line protocol as speech_server.ps1.

Runs under the project's .venv, which is the only place the AI voice packages
live. Everything is local; nothing here opens a connection.
"""

from __future__ import annotations

import base64
import html
import re
import sys
import threading
import time
import wave
from collections.abc import Callable, Sequence
from pathlib import Path

from speech_engine import MODEL_DIR, NEURAL_VOICES

SAMPLE_RATE = 24000
BLOCK = SAMPLE_RATE // 20  # 50 ms, so pause and stop feel immediate

Segments = list[tuple[str, int]]  # (text, pause after it in ms)


def speed_for(rate: int) -> float:
    """SAPI's -10..10 onto Kokoro's 0.5x..2x."""
    return round(2.0 ** (rate / 10), 2)


def ssml_segments(body: str) -> Segments:
    parts = re.split(r'<break\s+time=["\'](\d+)ms["\']\s*/>', body)
    segments: Segments = []
    for index in range(0, len(parts), 2):
        text = html.unescape(re.sub(r"<[^>]+>", "", parts[index])).strip()
        pause = int(parts[index + 1]) if index + 1 < len(parts) else 0
        if text or pause:
            segments.append((text, pause))
    return segments


class Player:
    """One utterance at a time; a new one replaces the old."""

    def __init__(self, synth: Callable, write: Callable,
                 on_error: Callable[[str], None] = lambda message: None) -> None:
        self.voice = next(iter(NEURAL_VOICES.values()))
        self.rate = 0
        self.volume = 100
        self._synth = synth
        self._write = write
        self._on_error = on_error
        self._lock = threading.Lock()
        self._job = 0
        self._busy = False
        self._paused = False

    def speak(self, segments: Segments) -> None:
        with self._lock:
            self._job += 1
            job = self._job
            self._busy = True
            self._paused = False
        threading.Thread(target=self._run, args=(job, segments), daemon=True).start()

    def pause(self) -> None:
        with self._lock:
            self._paused = self._busy

    def resume(self) -> None:
        with self._lock:
            self._paused = False

    def stop(self) -> None:
        with self._lock:
            self._job += 1
            self._busy = self._paused = False

    def state(self) -> tuple[str, int]:
        with self._lock:
            if self._paused:
                return "Paused", 0
            return ("Speaking", 0) if self._busy else ("Ready", 1)

    def _run(self, job: int, segments: Segments) -> None:
        try:
            for text, pause_ms in segments:
                if job != self._job:
                    return
                if text:
                    self._play(job, self._synth(text, self.voice, speed_for(self.rate)))
                if pause_ms:
                    self._play(job, [0.0] * (SAMPLE_RATE * pause_ms // 1000))
        except Exception as exc:  # reported to the client, never fatal
            self._on_error(f"{type(exc).__name__}: {exc}")
        finally:
            with self._lock:
                if job == self._job:
                    self._busy = self._paused = False

    def _play(self, job: int, samples: Sequence[float]) -> None:
        for start in range(0, len(samples), BLOCK):
            while self._paused and job == self._job:
                time.sleep(0.02)
            if job != self._job:
                return
            block = samples[start:start + BLOCK]
            if self.volume != 100:
                block = [s * self.volume / 100 for s in block]
            self._write(block)


def _text(field: str) -> str:
    return base64.b64decode(field).decode("utf-8")


def main() -> None:
    import numpy as np
    import sounddevice as sd
    from kokoro_onnx import Kokoro

    out_lock = threading.Lock()

    def send(*fields: str) -> None:
        with out_lock:
            print("|".join(fields), flush=True)

    sys.stdout.reconfigure(encoding="utf-8")
    kokoro = Kokoro(str(MODEL_DIR / "kokoro-v1.0.onnx"),
                    str(MODEL_DIR / "voices-v1.0.bin"))

    def synth(text: str, voice: str, speed: float):
        lang = "en-gb" if voice.startswith("b") else "en-us"
        samples, _rate = kokoro.create(text, voice=voice, speed=speed, lang=lang)
        return samples

    stream = sd.OutputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32")
    stream.start()
    player = Player(synth,
                    lambda block: stream.write(np.asarray(block, dtype="float32")),
                    lambda message: send("ERR", message))
    send("READY", "1")

    for line in sys.stdin:
        parts = line.strip().split("|")
        cmd = parts[0].upper()
        try:
            if cmd == "QUIT":
                break
            elif cmd == "VOICE":
                player.voice = NEURAL_VOICES[_text(parts[1])]
            elif cmd == "RATE":
                player.rate = int(parts[1])
            elif cmd == "VOLUME":
                player.volume = int(parts[1])
            elif cmd == "SPEAK":
                player.speak([(_text(parts[1]), 0)])
            elif cmd == "SSML":
                player.speak(ssml_segments(_text(parts[1])))
                cmd = "SPEAK"
            elif cmd == "PAUSE":
                player.pause()
            elif cmd == "RESUME":
                player.resume()
            elif cmd == "STOP":
                player.stop()
            elif cmd == "STATE":
                state, done = player.state()
                send("STATE", state, str(done))
                continue
            elif cmd == "SAVE":
                player.stop()
                samples = synth(_text(parts[2]), player.voice, speed_for(player.rate))
                pcm = np.clip(samples * player.volume / 100, -1, 1) * 32767
                with wave.open(_text(parts[1]), "wb") as out:
                    out.setnchannels(1)
                    out.setsampwidth(2)
                    out.setframerate(SAMPLE_RATE)
                    out.writeframes(pcm.astype("<i2").tobytes())
            else:
                send("ERR", f"unknown command: {cmd}")
                continue
            send("OK", cmd)
        except Exception as exc:
            send("ERR", f"{type(exc).__name__}: {exc}".replace("\n", " "))

    stream.close()


if __name__ == "__main__":
    main()
