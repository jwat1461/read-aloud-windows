"""MCP server so Claude Desktop can read text aloud with this app's voice.

Plain JSON-RPC over stdin/stdout, standard library only. Nothing but protocol
may be written to stdout.
"""

from __future__ import annotations

import json
import sys
import threading
import time

import settings
from chunker import chunks
from speech_engine import SpeechEngine

TOOLS = [
    {
        "name": "speak",
        "description": "Read text aloud on the user's computer with their Read "
                       "Aloud voice. Use it when the user asks to hear something. "
                       "Pass plain text without markdown.",
        "inputSchema": {"type": "object",
                        "properties": {"text": {"type": "string"}},
                        "required": ["text"]},
    },
    {
        "name": "stop_speaking",
        "description": "Stop reading aloud.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


class Speaker:
    """Reads one text at a time, a sentence at a time, on its own thread."""

    def __init__(self, engine_factory=SpeechEngine) -> None:
        self._factory = engine_factory
        self._engine = None  # started on first use: no sound, no process until then
        self._job = 0
        self._lock = threading.Lock()

    def speak(self, text: str) -> None:
        if self._engine is None:
            prefs = settings.load()
            engine = self._factory()
            engine.set_rate(prefs["rate"])
            engine.set_volume(prefs["volume"])
            if prefs["voice"]:
                engine.set_voice(prefs["voice"])
            self._engine = engine
        with self._lock:
            self._job += 1
            job = self._job
        threading.Thread(target=self._run, args=(job, text), daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            self._job += 1
            if self._engine:
                self._engine.stop()

    def shutdown(self) -> None:
        self.stop()
        if self._engine:
            self._engine.shutdown()

    def _run(self, job: int, text: str) -> None:
        for _start, _end, sentence in chunks(text):
            with self._lock:
                if job != self._job:
                    return
                while not self._engine.replies.empty():
                    self._engine.replies.get()
                self._engine.speak(sentence)
            if not self._wait(job):
                return

    def _wait(self, job: int) -> bool:
        spoken = False
        while job == self._job and self._engine.alive:
            while not self._engine.replies.empty():
                reply = self._engine.replies.get()
                if reply[:2] == ("OK", "SPEAK"):
                    spoken = True
                elif spoken and reply[0] == "STATE" and reply[2] == "1":
                    return True
            if spoken:  # state before the acknowledgement describes the old text
                self._engine.poll_state()
            time.sleep(0.05)
        return False


def handle(request: dict, speaker: Speaker) -> dict | None:
    """The reply to one message, or None for a notification."""
    if "id" not in request:
        return None
    method = request.get("method")
    params = request.get("params") or {}
    reply = {"jsonrpc": "2.0", "id": request["id"]}

    if method == "initialize":
        reply["result"] = {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "read-aloud", "version": "1.0"},
        }
    elif method == "ping":
        reply["result"] = {}
    elif method == "tools/list":
        reply["result"] = {"tools": TOOLS}
    elif method == "tools/call":
        name = params.get("name")
        text = str((params.get("arguments") or {}).get("text", "")).strip()
        failed, message = False, "Stopped."
        try:
            if name == "speak" and text:
                speaker.speak(text)
                message = "Reading it aloud now."
            elif name == "stop_speaking":
                speaker.stop()
            else:
                failed, message = True, f"nothing to do for {name!r}"
        except Exception as exc:  # reported to Claude, never fatal
            failed, message = True, f"{type(exc).__name__}: {exc}"
        reply["result"] = {"content": [{"type": "text", "text": message}],
                           "isError": failed}
    else:
        reply["error"] = {"code": -32601, "message": f"unknown method: {method}"}
    return reply


def main() -> None:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    speaker = Speaker()
    try:
        for line in sys.stdin:
            try:
                request = json.loads(line)
            except ValueError:
                continue
            reply = handle(request, speaker)
            if reply is not None:
                print(json.dumps(reply), flush=True)
    finally:
        speaker.shutdown()


if __name__ == "__main__":
    main()
