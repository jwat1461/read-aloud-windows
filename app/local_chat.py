"""Watson's everyday answers, from a model on this computer through Ollama.

Nothing here leaves the machine. Same shape as claude_chat.ClaudeChat.
"""

from __future__ import annotations

import queue
import re
import shutil
import subprocess
import threading
from collections.abc import Callable

import local_model

DEFAULT_MODEL = "llama3.1:8b"
KEPT_TURNS = 6  # earlier questions and answers carried into the next one
SYSTEM_PROMPT = (
    "You are Watson, a voice assistant. The user's words come from speech "
    "recognition and your reply is read aloud. Answer in one to three short "
    "plain sentences. No markdown or lists. If you are not sure, say so and "
    "say that plainly."
)


class LocalChat:
    """One running conversation. Answers arrive on `replies` as (ok, text)."""

    def __init__(self, model: str = DEFAULT_MODEL,
                 send: Callable[[list[dict], str], str] = local_model.chat) -> None:
        self.model = model
        self.replies: queue.Queue[tuple[bool, str]] = queue.Queue()
        self.last_question = ""
        self._send = send
        self._history: list[tuple[dict, dict, bool]] = []  # question, answer, private
        self._job = 0
        self.background: Callable[[], str] | None = None  # earlier sessions
        self.public_background: Callable[[], str] | None = None  # the same, minus private

    def preload(self) -> None:
        """Start Ollama if need be and load the model, off the UI thread."""
        exe = shutil.which("ollama")
        if exe:
            try:
                # Listing starts the Ollama app when it is not running. No
                # pipes: the app would inherit them and never let go.
                subprocess.run([exe, "list"], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=60,
                               creationflags=getattr(subprocess,
                                                     "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.SubprocessError):
                pass
        local_model.warm_up(self.model, read_timeout=120)

    def ask(self, question: str, private: bool = False,
            for_claude: bool = False) -> None:
        """`for_claude`: Claude will be told the answer, so the model is shown
        nothing that was said with "local"."""
        self._job += 1
        self.last_question = question
        threading.Thread(target=self._run,
                         args=(self._job, question, private, for_claude),
                         daemon=True).start()

    def cancel(self) -> None:
        self._job += 1

    def reset(self) -> None:
        self.cancel()
        self._history = []
        self.last_question = ""
        self.background = None  # a new chat starts clean
        self.public_background = None

    def _run(self, job: int, question: str, private: bool = False,
             for_claude: bool = False) -> None:
        turn = {"role": "user", "content": question}
        system = SYSTEM_PROMPT
        background = self.public_background if for_claude else self.background
        if background:
            system = f"{system}\n\n{background()}".strip()
        earlier = [message for asked, answered, hidden in self._history
                   if not (for_claude and hidden) for message in (asked, answered)]
        messages = [{"role": "system", "content": system}, *earlier, turn]
        try:
            raw = self._send(messages, self.model)
            text = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()
            ok = bool(text)
        except local_model.Unavailable as exc:
            ok, text = False, str(exc)
        if job != self._job:
            return
        if ok:
            self._history.append((turn, {"role": "assistant", "content": text}, private))
            del self._history[:-KEPT_TURNS]
        self.replies.put((ok, text or "no answer"))
