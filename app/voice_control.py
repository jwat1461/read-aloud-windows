"""The reader's side of voice commands: runs the listener and acts on it."""

from __future__ import annotations

import base64
import queue
import re
import subprocess
import threading
import time
from pathlib import Path

import scrub
import settings
import voice_commands as vc
from claude_chat import ClaudeChat, claude_command, desktop_app_open
from local_chat import DEFAULT_MODEL, LocalChat
from speech_engine import MODEL_DIR, NEURAL_PYTHON

LISTENER = Path(__file__).with_name("voice_listener.py")
LOG_PATH = settings.SETTINGS_PATH.with_name("voice.log")
FOLLOW_UP_S = 8  # after "Yes?" or an answer, no wake phrase is needed
_HAND_OFF = re.compile(r"^\s*LOCAL:\s*(.*)$", re.MULTILINE)


class VoiceControl:
    """`reader` is the GlobalReader; everything runs on its Tk thread."""

    def __init__(self, reader) -> None:
        self.reader = reader
        self.available = (NEURAL_PYTHON.exists()
                          and (MODEL_DIR / "whisper-base.en" / "model.bin").exists())
        self.learned = vc.load_learned()
        self.unmatched: str | None = None  # offered for teaching; memory only
        self._question = ""  # what Claude is being asked right now
        self._passed = False  # the local question came from Claude
        self._note = ""  # a passed-along answer Claude has not been told yet
        self._by_name = False  # Claude was told to answer it itself
        self._prefix = ""  # said before the next local answer
        self.claude_open = desktop_app_open
        self._awake_until = 0.0
        self._said_yes = False  # that window follows our "Yes?"
        self._answer_pieces: list | None = None  # the answer being spoken
        self._at_end = False  # it has reached its last sentence
        self._private = False  # the local question is not for Claude
        self._local_private = False  # the last local question was said with "local"
        self._follow_private = False  # a follow-up belongs to a "local" answer
        self.events: queue.Queue = queue.Queue()
        self._proc: subprocess.Popen | None = None
        self._busy = False
        self._ducked = False  # we paused the reading to let the user talk
        self.local = LocalChat(str(reader.prefs.get("chat_model") or DEFAULT_MODEL))
        model = self.local.model
        self.chat = ClaudeChat(claude_command(), scrubber=scrub.Scrubber(
            reader.prefs.get("private_terms") or (),
            names=lambda text: scrub.model_names(text, model)))
        self.memory_error = ""
        self.memory = self._open_memory(reader.prefs.get("memory_folder"))
        if self.available and reader.prefs["voice_mode"] != "off":
            self._apply(reader.prefs["voice_mode"])

    def _open_memory(self, folder: str | None):
        if not folder:
            return None
        try:
            from memory import Memory, local_summary

            memory = Memory(Path(folder), local_summary(self.local.model))
        except (ImportError, OSError, ValueError) as exc:
            self.memory_error = str(exc)
            return None
        self.chat.background = lambda: memory.context(include_private=False)
        self.local.background = lambda: memory.context(include_private=True)
        self.local.public_background = lambda: memory.context(include_private=False)
        return memory

    def _remember(self, who: str, answer: str) -> None:
        if self.memory is None:
            return
        local = who == "Watson"
        asked = self.local.last_question if local else self._question
        private = local and self._private
        try:
            self.memory.add("You", asked, private)
            self.memory.add(who, answer, private)
        except OSError as exc:
            self.reader._set_status(f"Could not save to memory: {exc}")

    def set_mode(self, mode: str) -> None:
        self.reader.prefs["voice_mode"] = mode
        settings.save(self.reader.prefs)
        self._apply(mode)
        self.reader._set_status({
            "off": "Voice commands off",
            "hotkey": "Hold Ctrl+Alt+V and speak",
            "always": "Listening for \u201cHey Watson\u201d",
        }[mode])
        self.reader._push_snapshot()

    def _apply(self, mode: str) -> None:
        if mode == "off":
            self.shutdown()  # no process, so no open microphone
            return
        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen(
                [str(NEURAL_PYTHON), str(LISTENER)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=self._error_log(), text=True, encoding="utf-8",
                creationflags=subprocess.CREATE_NO_WINDOW)
            threading.Thread(target=self._read, args=(self._proc,), daemon=True).start()
        self._send(f"MODE|{mode}")
        # Load the local model now, so going offline is not a long silence.
        threading.Thread(target=self.local.preload, daemon=True).start()
        if self.memory is not None:
            threading.Thread(target=self.memory.catch_up, daemon=True).start()
        elif self.memory_error:
            self.reader._set_status(f"Memory is off: {self.memory_error}")

    def _error_log(self):
        if not self.reader.prefs.get("voice_debug"):
            return subprocess.DEVNULL
        try:
            return LOG_PATH.open("a", encoding="utf-8")
        except OSError:
            return subprocess.DEVNULL

    def _log(self, fields: list[str]) -> None:
        """What the listener reported, for when a command seems to go nowhere.
        Nothing is written unless voice_debug is on, and then words only when
        said to Watson: with the talk key held, or with its name."""
        if not self.reader.prefs.get("voice_debug"):
            return
        line = "|".join(fields)
        if fields[0] in ("HEARD", "PAGE"):
            text = base64.b64decode(fields[1]).decode("utf-8")
            line = f"{fields[0]}|{len(text.split())} words"
            if fields[0] == "HEARD" and (fields[2] == "hotkey" or vc.has_wake(text)):
                line += f"|{text}"
        try:
            with LOG_PATH.open("a", encoding="utf-8") as handle:
                handle.write(f"{time.strftime('%H:%M:%S')} {line}\n")
        except OSError:
            pass

    def _read(self, proc: subprocess.Popen) -> None:
        for line in proc.stdout:
            self.events.put((proc, line.strip().split("|")))
        self.events.put((proc, ["EXIT"]))

    def _send(self, line: str) -> None:
        if self._proc is None:
            return
        try:
            self._proc.stdin.write(line + "\n")
            self._proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def poll(self) -> None:
        while not self.events.empty():
            proc, fields = self.events.get()
            if proc is self._proc:  # ignore one we have already shut down
                self._log(fields)
                self.handle(fields)
        reader = self.reader
        busy = reader.state_name == "speaking"
        if busy:
            self._at_end = (reader.pieces is self._answer_pieces
                            and reader.index >= len(reader.pieces) - 1)
        if busy != self._busy:
            self._busy = busy
            self._send(f"BUSY|{int(busy)}")
            if (reader.state_name == "idle" and self._at_end
                    and reader.prefs["voice_mode"] == "always"):
                self._at_end = False  # heard to the end: a reply may follow
                self._awake_until = time.monotonic() + FOLLOW_UP_S
                self._said_yes = False
                reader._set_status("Listening for a follow-up\u2026")
        while not self.chat.notices.empty():
            reader._set_status(self.chat.notices.get())
        while not self.chat.replies.empty():
            self._answer("Claude", *self.chat.replies.get())
        while not self.local.replies.empty():
            self._answer("Watson", *self.local.replies.get())

    def ask(self, question: str, by_name: bool = False) -> None:
        reader = self.reader
        self._interrupt()
        # "ask Claude" or "ask Claude that": hand on the last local question.
        if vc.normalize(question) in ("", "that", "this", "that one", "instead"):
            if self._local_private:  # said with "local": it stays here
                reader._set_status("That question stays on this computer")
                reader.engine.speak("That one stays on this computer.")
                return
            question = self.local.last_question
        self.local.cancel()
        if not question:
            reader.engine.speak("I didn't catch a question.")
            return
        if not self.chat.available or not self.claude_open():
            self._ask_local(question, passed=False)
            reader._set_status("Claude is closed: answering offline")
            self._prefix = "Claude is closed. " if by_name else ""
            return
        self._question = question
        self._by_name = by_name
        self._follow_private = False
        asked = f"Answer this yourself: {question}" if by_name else question
        if self._note:
            asked = f"{self._note}\n\n{asked}"
            self._note = ""
        reader._set_status("Asking Claude\u2026")
        self.chat.ask(asked)

    def _ask_local(self, question: str, passed: bool,
                   private: bool = False) -> None:
        """`passed` marks a question Claude has already seen; only those
        answers are ever reported back to it."""
        self._interrupt()
        self.chat.cancel()
        self._passed = passed
        self._private = private
        self._local_private = private    # guards "ask Claude that"
        self._follow_private = private   # guards the follow-up window
        self._prefix = ""
        self.reader._set_status("Thinking on this computer\u2026")
        # Only a question said with "local" may draw on what was said with
        # "local": any other answer can end up in front of Claude later.
        self.local.ask(question, private=private, for_claude=not private)

    def _interrupt(self) -> None:
        """Make room for new speech, leaving the auto-read queue in place."""
        self._awake_until = 0.0
        if self.reader.state_name != "idle":
            self.reader.engine.stop()
            self.reader._finish(advance=False)

    def _answer(self, who: str, ok: bool, text: str) -> None:
        handed = _HAND_OFF.search(text) if who == "Claude" and ok else None
        if handed and not self._by_name:
            self._ask_local(handed[1].strip() or self._question, passed=True)
            return
        if handed:  # told to answer and passed it on anyway: say what there is
            text = _HAND_OFF.sub(r"\1", text).strip()
        if who == "Claude" and not ok:  # the local model covers for it
            self.reader._set_status("Claude: " + text)
            self._ask_local(self._question, passed=False)
            return
        if who == "Watson" and not ok and self._passed and self.claude_open():
            self.ask(self.local.last_question, by_name=True)
            return
        self._interrupt()
        if not ok:
            self.reader._set_status(f"{who}: {text}")
            self.reader.engine.speak(
                "My local model didn't answer. Check that Ollama is running.")
            return
        if who == "Watson" and self._passed:
            self._note = (f"(The local model answered \"{self.local.last_question}\" "
                          f"with: {text})")
        self._remember(who, text)
        if who == "Watson":
            text, self._prefix = self._prefix + text, ""
        self.reader.speak(text, who, summary=False)
        if self.reader.state_name == "speaking":
            self._answer_pieces = self.reader.pieces

    def handle(self, fields: list[str]) -> None:
        tag = fields[0]
        if tag == "HEARD":
            self._heard(base64.b64decode(fields[1]).decode("utf-8"), fields[2],
                        float(fields[3]) if len(fields) > 3 else 0.0)
        elif tag == "AUDIO":
            if float(fields[1]) < 0.5:
                self.reader._set_status("Hold Ctrl+Alt+V down while you talk")
                self.reader.engine.speak("Hold the keys down while you talk.")
        elif tag == "TALK":
            self._talk(fields[1] == "1")
        elif tag == "PAGE":
            text = base64.b64decode(fields[1]).decode("utf-8").strip()
            if text:
                self.reader.speak(text, "page")
            else:
                self.reader._set_status("That window does not expose its text")
                self.reader.engine.speak("I can't read this window.")
        elif tag == "ERR":
            self.reader._set_status("Voice commands: " + " ".join(fields[1:]))
        elif tag == "EXIT":
            self._proc = None
            self.reader.prefs["voice_mode"] = "off"
            self.reader._set_status("Voice commands stopped")
            self.reader._push_snapshot()

    def _heard(self, heard: str, source: str, seconds: float = 0.0) -> None:
        needs_wake = source != "hotkey"
        following = False
        if vc.only_wake(heard):
            self._interrupt()
            self.reader._set_status("Listening\u2026")
            self.reader.engine.speak("Yes?")
            self._awake_until = time.monotonic() + FOLLOW_UP_S
            self._said_yes = True
            self._follow_private = False  # called by name: a new start
            return
        # Judged by when the sentence began, not when its words arrived.
        if source != "reading" and time.monotonic() - seconds < self._awake_until:
            if self._said_yes:
                heard = re.sub(r"^\W*yes\b\W*", "", heard, flags=re.IGNORECASE)
            if not heard:
                return  # the mic heard our own "Yes?"
            needs_wake = False
            following = True
        private = vc.private_question(heard, needs_wake)
        if private is not None:  # first: it must never reach Claude
            self._ask_local(private, passed=False, private=True)
            return
        question = vc.question(heard, needs_wake)
        if question is not None:
            self.ask(question, by_name=True)
            return
        command = vc.match(heard, self.learned, needs_wake)
        if command is not None:
            self.run(command)
            return
        # Possibly a misheard command, so offer to learn it either way.
        self.unmatched = vc.teachable(heard) or self.unmatched
        self.reader._push_snapshot()
        said = vc.free_talk(heard, needs_wake)
        if said and following and self._follow_private:
            self._ask_local(said, passed=False, private=True)  # still "local"
        elif said:
            self.ask(said)
        elif vc.has_wake(heard):  # called by name: never just go quiet
            self._interrupt()
            self.reader.engine.speak("Sorry, I didn't catch that.")

    def _talk(self, started: bool) -> None:
        reader = self.reader
        if started and reader.state_name == "speaking":
            reader.toggle_pause()
            self._ducked = True
        elif not started:
            if self._ducked and reader.state_name == "paused":
                reader.toggle_pause()
            self._ducked = False

    def run(self, command: str) -> None:
        reader = self.reader
        self._awake_until, self._at_end = 0.0, False
        if command == "pause":
            self._ducked = False  # asked for: stay paused after the key is up
        if command == "stop":
            self.chat.cancel()
            self.local.cancel()
            reader.stop()
        elif command == "new":
            self.chat.reset()
            self.local.reset()
            self._note = ""
            self._interrupt()
            reader.engine.speak("New conversation.")
        elif command == "next":
            reader.skip_to_next()
        elif command == "pause" and reader.state_name == "speaking":
            reader.toggle_pause()
        elif command == "resume" and reader.state_name == "paused":
            reader.toggle_pause()
        elif command in ("page", "selection"):
            if reader.state_name != "idle":
                reader.stop()
            if command == "page":
                self._send("PAGE")
            else:
                reader._capture_selection()

    def teach(self, command: str) -> None:
        if not self.unmatched:
            return
        self.learned[self.unmatched] = command
        vc.save_learned(self.learned)
        self.reader._set_status(f"Learned \u201c{self.unmatched}\u201d")
        self.unmatched = None
        self.reader._push_snapshot()
        self.run(command)

    def shutdown(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.stdin.write("QUIT\n")
            proc.stdin.close()
            proc.wait(timeout=3)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            proc.kill()
        proc.stdout.close()
