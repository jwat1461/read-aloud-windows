"""Silent tests for the Claude Desktop connection: a stand-in speech engine."""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import time
import unittest
from pathlib import Path

import mcp_server


class FakeEngine:
    alive = True

    def __init__(self) -> None:
        self.replies: queue.Queue = queue.Queue()
        self.said: list[str] = []
        self.set_rate = self.set_volume = self.set_voice = lambda value: None

    def speak(self, text: str) -> None:
        self.said.append(text)
        self.replies.put(("OK", "SPEAK"))

    def poll_state(self) -> None:
        self.replies.put(("STATE", "Ready", "1"))

    def stop(self) -> None:
        pass


class SpeakerTests(unittest.TestCase):
    def test_reads_every_sentence_in_order(self) -> None:
        engine = FakeEngine()
        speaker = mcp_server.Speaker(lambda: engine)
        reply = mcp_server.handle(
            {"id": 1, "method": "tools/call",
             "params": {"name": "speak", "arguments": {"text": "One. Two."}}},
            speaker)
        self.assertFalse(reply["result"]["isError"])
        deadline = time.time() + 5
        while len(engine.said) < 2 and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(engine.said, ["One.", "Two."])


class ProtocolTests(unittest.TestCase):
    def test_a_client_can_connect_and_list_the_tools(self) -> None:
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ]
        done = subprocess.run(
            [sys.executable, str(Path(mcp_server.__file__))],
            input="".join(json.dumps(m) + "\n" for m in messages),
            capture_output=True, text=True, timeout=20)
        replies = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2])
        self.assertEqual([t["name"] for t in replies[1]["result"]["tools"]],
                         ["speak", "stop_speaking"])


if __name__ == "__main__":
    unittest.main()
