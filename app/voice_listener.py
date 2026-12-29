"""Microphone and page-text helper. Runs under the project's .venv.

Audio stays in memory and is transcribed on this machine; nothing is saved.

stdin:  MODE|off|hotkey|always   PAGE   QUIT
stdin also: BUSY|0|1
stdout: READY   TALK|0|1   AUDIO|<seconds>|<peak>   HEARD|<b64 text>|<hotkey|always|reading>|<seconds>   PAGE|<b64 text>   ERR|<msg>
"""

from __future__ import annotations

import base64
import ctypes
import queue
import sys
import threading
import time
from collections import deque

from speech_engine import MODEL_DIR

RATE = 16000
BLOCK = 512  # 32 ms, the slice the speech detector scores
HOTKEY = (0x11, 0x12, ord("V"))  # Ctrl+Alt+V, held
PAGE_LIMIT = 50000


class Segmenter:
    """Cuts a stream into utterances, given how speech-like each block is.

    Loudness is not used: it misses a soft voice and takes a fan for talking.
    """

    THRESHOLD = 0.5     # to start an utterance
    CONTINUE = 0.35     # lower, so a soft syllable does not end it
    QUIET_BLOCKS = 33   # 1 s without speech ends an utterance
    MIN_LOUD = 8        # shorter is a click or a cough
    MAX_BLOCKS = 1000   # 30 s, enough for a spoken question
    BUSY_BLOCKS = 133   # 4 s while reading, so "stop" is heard promptly
    OVERLAP = 50        # 1.5 s carried over so a cut never splits a command

    def __init__(self) -> None:
        self._lead: deque = deque(maxlen=10)
        self.busy = False  # something is being read aloud
        self.during_reading = False  # the last utterance overlapped it
        self.reset()

    def reset(self) -> None:
        self._blocks: list = []
        self._loud = self._quiet = 0
        self._overlapped = False

    def set_busy(self, busy: bool) -> list | None:
        """When the reading ends, hands back what was being heard, so the
        reader's own voice never runs into the user's reply."""
        ended = self.busy and not busy
        self.busy = busy
        if not (ended and self._blocks):
            return None
        done = self._blocks if self._loud >= self.MIN_LOUD else None
        self.during_reading = True
        self.reset()
        self._lead.clear()
        return done

    def feed(self, block, score: float) -> list | None:
        loud = score > (self.CONTINUE if self._blocks else self.THRESHOLD)
        if not self._blocks:
            self._lead.append(block)
            if loud:
                self._blocks = list(self._lead)
                self._loud = 1
                self._overlapped = self.busy
            return None
        self._overlapped |= self.busy
        self._blocks.append(block)
        self._loud += loud
        self._quiet = 0 if loud else self._quiet + 1
        limit = self.BUSY_BLOCKS if self.busy else self.MAX_BLOCKS
        if self._quiet < self.QUIET_BLOCKS and len(self._blocks) < limit:
            return None
        done = self._blocks if self._loud >= self.MIN_LOUD else None
        cut = self.busy and self._quiet < self.QUIET_BLOCKS
        tail = self._blocks[-self.OVERLAP:] if cut else []
        self.during_reading = self._overlapped
        self.reset()
        self._lead.clear()
        if tail:  # still talking: the next piece starts where this one ended
            self._blocks = tail
            self._loud = self.MIN_LOUD
            self._overlapped = True
        return done


class SpeechDetector:
    """Silero, which ships with faster-whisper: scores the newest block,
    reading it against the second and a half before it."""

    CONTEXT = 47

    def __init__(self) -> None:
        from faster_whisper.vad import get_vad_model

        self._model = get_vad_model()
        self._recent: deque = deque(maxlen=self.CONTEXT)

    def __call__(self, block) -> float:
        import numpy as np

        self._recent.append(block)
        return float(np.ravel(self._model(np.concatenate(self._recent)))[-1])


def boosted(audio):
    """A soft voice brought up to a normal level for recognition."""
    peak = float(abs(audio).max())
    return audio * min(30.0, 0.7 / peak) if peak > 0 else audio


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def send(*fields: str) -> None:
    print("|".join(fields), flush=True)


def _com_error() -> type[Exception]:
    import _ctypes

    return _ctypes.COMError


def page_text(hwnd: int | None = None) -> str:
    hwnd = hwnd or ctypes.windll.user32.GetForegroundWindow()
    text = _window_text(hwnd)
    if not text.strip():
        time.sleep(0.8)  # browsers build their text tree on first being asked
        text = _window_text(hwnd)
    return text


def _window_text(hwnd: int) -> str:
    """Selected text in the front window, else its longest document."""
    import uiautomation as auto

    root = auto.ControlFromHandle(hwnd)
    if root is None:
        return ""
    documents, edits = [], []
    pending = deque([(root, 0)])
    seen = 0
    while pending and seen < 3000:
        control, depth = pending.popleft()
        seen += 1
        # Windows change while we walk them; a control that fails to answer is
        # skipped, not fatal to the whole read.
        try:
            kind = control.ControlTypeName
            if kind in ("DocumentControl", "EditControl") and not control.IsPassword:
                pattern = control.GetPattern(auto.PatternId.TextPattern)
                if pattern:
                    selected = "".join(r.GetText(PAGE_LIMIT) for r in pattern.GetSelection())
                    if selected.strip():
                        return selected
                    text = pattern.DocumentRange.GetText(PAGE_LIMIT)
                    (documents if kind == "DocumentControl" else edits).append(text)
                else:  # older edit boxes only offer their value
                    value = control.GetPattern(auto.PatternId.ValuePattern)
                    if value:
                        edits.append(value.Value[:PAGE_LIMIT])
            if depth < 30:
                pending.extend((child, depth + 1) for child in control.GetChildren())
        except (OSError, _com_error()):
            continue
    found = [t for t in documents if t.strip()] or [t for t in edits if t.strip()]
    # U+FFFC marks images and controls embedded in the text.
    return max(found, key=len, default="").replace("\ufffc", " ")


def main() -> None:
    import numpy as np
    import sounddevice as sd
    from faster_whisper import WhisperModel

    model = WhisperModel(str(MODEL_DIR / "whisper-base.en"),
                         device="cpu", compute_type="int8")
    commands: queue.Queue = queue.Queue()
    audio: queue.Queue = queue.Queue()
    reading = threading.Event()  # set at once, even mid-transcription

    def read_stdin() -> None:
        for line in sys.stdin:
            fields = line.strip().split("|")
            if fields[0] == "BUSY":
                (reading.set if fields[1] == "1" else reading.clear)()
            else:
                commands.put(fields)
        commands.put(["QUIT"])

    threading.Thread(target=read_stdin, daemon=True).start()

    def transcribe(blocks: list, source: str) -> None:
        segments, _info = model.transcribe(
            boosted(np.concatenate(blocks)), language="en", beam_size=1,
            vad_filter=True, initial_prompt="Hey Watson, ask Claude.",
            condition_on_previous_text=False)
        heard = " ".join(s.text.strip() for s in segments).strip()
        if heard:
            send("HEARD", _b64(heard), source,
                 f"{len(blocks) * BLOCK / RATE:.1f}")

    mode = "off"
    stream = None
    held: list = []
    was_down = False
    segmenter = Segmenter()
    speech = SpeechDetector()
    key = ctypes.windll.user32.GetAsyncKeyState
    send("READY")

    while True:
        try:
            fields = commands.get(timeout=0.03)
            if fields[0] == "QUIT":
                break
            if fields[0] == "MODE":
                mode = fields[1]
                segmenter.reset()
            elif fields[0] == "PAGE":
                try:
                    send("PAGE", _b64(page_text()))
                except Exception as exc:
                    send("ERR", f"could not read the window: {type(exc).__name__}")
        except queue.Empty:
            pass

        down = mode != "off" and all(key(vk) & 0x8000 for vk in HOTKEY)
        if down and not was_down:
            send("TALK", "1")  # the reader pauses so you can be heard
        wanted = mode == "always" or down
        try:
            if wanted and stream is None:
                stream = sd.InputStream(
                    samplerate=RATE, channels=1, dtype="float32", blocksize=BLOCK,
                    callback=lambda data, *_: audio.put(
                        (data[:, 0].copy(), reading.is_set())))
                stream.start()
            elif not wanted and stream is not None:
                stream.stop()
                stream.close()
                stream = None

            while not audio.empty():
                block, was_reading = audio.get()
                if down or was_down:
                    held.append(block)
                elif mode == "always":
                    finished = segmenter.set_busy(was_reading)
                    if finished:
                        transcribe(finished, "reading")
                    utterance = segmenter.feed(block, speech(block))
                    if utterance:
                        transcribe(utterance, "reading" if segmenter.during_reading
                                   else "always")
            if was_down and not down:
                peak = max((float(np.sqrt(np.mean(b ** 2))) for b in held), default=0.0)
                send("AUDIO", f"{len(held) * BLOCK / RATE:.1f}", f"{peak:.5f}")
                if len(held) >= Segmenter.MIN_LOUD:
                    transcribe(held, "hotkey")
                held = []
                segmenter.reset()
                send("TALK", "0")
        except Exception as exc:
            send("ERR", f"microphone: {type(exc).__name__}: {exc}".replace("\n", " "))
            mode, stream, held, down = "off", None, [], False
        was_down = down


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
