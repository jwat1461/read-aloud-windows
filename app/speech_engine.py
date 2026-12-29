"""Python side of the SAPI speech server.

Owns the PowerShell subprocess, pushes commands to it, and drains its replies on a
background thread into a queue the GUI polls from its event loop.
"""

from __future__ import annotations

import base64
import queue
import subprocess
import sys
import threading
from pathlib import Path

SERVER_SCRIPT = Path(__file__).with_name("speech_server.ps1")

# Optional AI voices: Kokoro, in its own .venv so the rest needs no packages.
ROOT = Path(__file__).resolve().parent.parent
MODEL_DIR = ROOT / "models"
NEURAL_SCRIPT = Path(__file__).with_name("kokoro_server.py")
NEURAL_PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
NEURAL_VOICES = {
    "AI Heart (US female)": "af_heart",
    "AI Bella (US female)": "af_bella",
    "AI Michael (US male)": "am_michael",
    "AI Emma (UK female)": "bf_emma",
    "AI George (UK male)": "bm_george",
}

# Hide the console window PowerShell would otherwise flash on screen.
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


class SpeechError(RuntimeError):
    pass


def neural_command() -> list[str] | None:
    """How to start the Kokoro server, or None when it is not installed."""
    needed = (NEURAL_PYTHON, MODEL_DIR / "kokoro-v1.0.onnx",
              MODEL_DIR / "voices-v1.0.bin")
    if all(path.exists() for path in needed):
        return [str(NEURAL_PYTHON), str(NEURAL_SCRIPT)]
    return None


class SpeechEngine:
    """Line-protocol client for speech_server.ps1, and for kokoro_server.py
    once an AI voice is chosen. Both speak the same protocol."""

    def __init__(self, script: Path = SERVER_SCRIPT,
                 command: list[str] | None = None,
                 neural_command: list[str] | None = neural_command()) -> None:
        if command is None and not script.exists():
            raise SpeechError(f"speech server script not found: {script}")

        self.replies: queue.Queue[tuple[str, ...]] = queue.Queue()
        self._proc = self._start(
            command or [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
            ]
        )
        self._neural_command = neural_command
        self._neural: subprocess.Popen | None = None
        self._use_neural = False
        self._hidden_stops = 0  # STOPs we sent ourselves; callers never see them
        self._rate = 0
        self._volume = 100
        self._lock = threading.Lock()
        self._alive = True

        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    # ---------- plumbing ----------

    @staticmethod
    def _start(command: list[str]) -> subprocess.Popen:
        return subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=_NO_WINDOW,
        )

    def _read_stdout(self) -> None:
        assert self._proc.stdout
        for line in self._proc.stdout:
            line = line.strip()
            if line:
                reply = tuple(line.split("|"))
                if self._hidden(reply):
                    continue
                if reply[0] == "VOICES" and self._neural_command:
                    reply += tuple(NEURAL_VOICES)
                self.replies.put(reply)
        self._alive = False
        self.replies.put(("EXIT",))

    def _read_stderr(self) -> None:
        assert self._proc.stderr
        for line in self._proc.stderr:
            line = line.strip()
            if line:
                self.replies.put(("ERR", line))

    def _write(self, proc: subprocess.Popen, fields: tuple[str, ...]) -> bool:
        with self._lock:
            try:
                proc.stdin.write("|".join(fields) + "\n")
                proc.stdin.flush()
                return True
            except (OSError, ValueError):
                return False

    def _send(self, *fields: str) -> None:
        """To whichever server owns the current voice."""
        if self._use_neural:
            if self._write(self._neural, fields):
                return
            self._use_neural = False
            self._neural = None
            self.replies.put(("ERR", "AI voice stopped; using the Windows voice"))
        self._send_windows(*fields)

    def _send_windows(self, *fields: str) -> None:
        if not self._alive or self._proc.stdin is None:
            return
        if not self._write(self._proc, fields):
            self._alive = False

    def _read_neural(self, proc: subprocess.Popen) -> None:
        for line in proc.stdout:
            reply = tuple(line.strip().split("|"))
            # The Windows server already answers RATE and VOLUME.
            if reply[0] in ("", "READY") or reply[-1] in ("RATE", "VOLUME"):
                continue
            if not self._hidden(reply):
                self.replies.put(reply)

    def _hidden(self, reply: tuple[str, ...]) -> bool:
        with self._lock:
            if reply[-1] == "STOP" and self._hidden_stops:
                self._hidden_stops -= 1
                return True
            return False

    def _start_neural(self) -> bool:
        if self._neural and self._neural.poll() is None:
            return True
        try:
            proc = self._start(self._neural_command)
        except OSError as exc:
            self.replies.put(("ERR", f"AI voice did not start: {exc}"))
            return False
        self._neural = proc
        threading.Thread(target=self._read_neural, args=(proc,), daemon=True).start()
        # Library warnings are not speech errors; drain them so the pipe
        # never fills.
        threading.Thread(target=proc.stderr.read, daemon=True).start()
        self._write(proc, ("RATE", str(self._rate)))
        self._write(proc, ("VOLUME", str(self._volume)))
        return True

    @property
    def alive(self) -> bool:
        return self._alive and self._proc.poll() is None

    # ---------- commands ----------

    def list_voices(self) -> None:
        self._send_windows("VOICES")

    def set_voice(self, name: str) -> None:
        neural = bool(self._neural_command) and name in NEURAL_VOICES
        if neural and not self._start_neural():
            return
        if neural != self._use_neural:
            with self._lock:
                self._hidden_stops += 1
            self.stop()
            self._use_neural = neural
        self._send("VOICE", _b64(name))

    def set_rate(self, rate: int) -> None:
        self._rate = max(-10, min(10, int(rate)))
        self._send_both("RATE", str(self._rate))

    def set_volume(self, volume: int) -> None:
        self._volume = max(0, min(100, int(volume)))
        self._send_both("VOLUME", str(self._volume))

    def _send_both(self, *fields: str) -> None:
        self._send_windows(*fields)
        if self._neural:
            self._write(self._neural, fields)

    def speak(self, text: str) -> None:
        self._send("SPEAK", _b64(text))

    def speak_ssml(self, body: str) -> None:
        """One paced utterance: SSML content for inside <speak>, which the
        server adds with the current voice's language."""
        self._send("SSML", _b64(body))

    def pause(self) -> None:
        self._send("PAUSE")

    def resume(self) -> None:
        self._send("RESUME")

    def stop(self) -> None:
        self._send("STOP")

    def poll_state(self) -> None:
        self._send("STATE")

    def save_wav(self, path: str, text: str) -> None:
        self._send("SAVE", _b64(path), _b64(text))

    def shutdown(self) -> None:
        if self._neural:
            self._write(self._neural, ("QUIT",))
            try:
                self._neural.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._neural.kill()
                self._neural.wait(timeout=3)
            for pipe in (self._neural.stdin, self._neural.stdout, self._neural.stderr):
                try:
                    pipe.close()
                except OSError:
                    pass
        self._send_windows("QUIT")
        try:
            self._proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=3)
        self._alive = False
        for pipe in (self._proc.stdin, self._proc.stdout, self._proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass
