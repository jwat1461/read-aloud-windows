"""Watson's memory across sessions: what was said, kept on this computer.

state.bin    the last messages and those not archived yet (encrypted)
archive.bin  everything older, one compressed and encrypted block per flush
memory.md    a short running summary, plain text

Encryption is Windows DPAPI: the files open for this Windows account only.
"""

from __future__ import annotations

import ctypes
import json
import os
import struct
import threading
from collections.abc import Callable, Iterator
from compression import zstd
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

import local_model

RECENT = 20
FLUSH_MESSAGES = 50
FLUSH_BYTES = 100_000
CONTEXT_CHARS = 5000  # about what a small local model has room for
LINE_CHARS = 300
_BATCH = 20  # messages summarised per request to the model

SUMMARY_PROMPT = (
    "You keep a short running memory of a user's conversations with their voice "
    "assistant. Merge the new messages into the old summary: what the user is "
    "working on, decisions, preferences and open questions. Under 200 words, "
    "plain sentences. Leave out passwords, keys and account numbers. Reply with "
    "the summary only."
)

Summarizer = Callable[[str, list[dict]], str]


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _dpapi(function: str, data: bytes) -> bytes:
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    buffer = ctypes.create_string_buffer(data, len(data))
    source = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    result = _Blob()
    if not getattr(crypt32, function)(ctypes.byref(source), None, None, None, None,
                                      0x1, ctypes.byref(result)):  # no dialogs
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel32.LocalFree(result.data)


def _seal(value: object) -> bytes:
    raw = json.dumps(value).encode("utf-8")
    return _dpapi("CryptProtectData", zstd.compress(raw))


def _open(sealed: bytes):
    return json.loads(zstd.decompress(_dpapi("CryptUnprotectData", sealed)))


def _replace(path: Path, data: bytes) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)  # a crash leaves the old file or the new one


def local_summary(model: str) -> Summarizer:
    def summarize(old: str, messages: list[dict]) -> str:
        lines = "\n".join(f"{m['who']}: {m['text'][:LINE_CHARS]}" for m in messages)
        return local_model.chat(
            [{"role": "system", "content": SUMMARY_PROMPT},
             {"role": "user", "content":
              f"Old summary:\n{old or '(none)'}\n\nNew messages:\n{lines}"}],
            model).strip()

    return summarize


class Memory:
    def __init__(self, folder: Path, summarize: Summarizer | None = None) -> None:
        """Raises ValueError, touching nothing, if saved files cannot be opened."""
        self.folder = folder
        self.summary_path = folder / "memory.md"
        self._state_path = folder / "state.bin"
        self._archive_path = folder / "archive.bin"
        self._summarize = summarize
        self._lock = threading.Lock()
        self._summarising = threading.Lock()
        self._worker: threading.Thread | None = None
        self.on_flush: list[Callable[[list[dict]], None]] = []
        state = {"session": 0, "recent": [], "buffer": [], "unsummarised": []}
        if self._state_path.exists():
            try:
                state.update(_open(self._state_path.read_bytes()))
            except Exception as exc:
                raise ValueError(f"cannot open {self._state_path}: {exc}") from exc
        self.session: int = state["session"] + 1
        self.recent: list[dict] = state["recent"]
        self.buffer: list[dict] = state["buffer"]
        self._unsummarised: list[dict] = state["unsummarised"]
        self.earlier = list(self.recent)  # as it was before this session

    def add(self, who: str, text: str, private: bool = False) -> None:
        """Saved at once, so a crash or a forced quit loses nothing."""
        message = {"at": datetime.now().isoformat(timespec="seconds"),
                   "session": self.session, "who": who, "text": text,
                   "private": private}
        flushed: list[dict] = []
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            self.recent = [*self.recent, message][-RECENT:]
            self.buffer.append(message)
            if not private:
                self._unsummarised.append(message)
            size = sum(len(m["text"].encode("utf-8")) for m in self.buffer)
            if len(self.buffer) >= FLUSH_MESSAGES or size >= FLUSH_BYTES:
                flushed, self.buffer = self.buffer, []
                block = _seal(flushed)
                with self._archive_path.open("ab") as archive:
                    archive.write(struct.pack(">I", len(block)) + block)
            self._save()
        if flushed:
            for callback in self.on_flush:
                callback(flushed)
            self._worker = threading.Thread(target=self._update_summary,
                                            daemon=True)
            self._worker.start()

    def _save(self) -> None:
        _replace(self._state_path, _seal({
            "session": self.session, "recent": self.recent,
            "buffer": self.buffer, "unsummarised": self._unsummarised}))

    def archived(self) -> Iterator[dict]:
        if not self._archive_path.exists():
            return
        data, at = self._archive_path.read_bytes(), 0
        while at + 4 <= len(data):
            size = struct.unpack_from(">I", data, at)[0]
            block, at = data[at + 4:at + 4 + size], at + 4 + size
            if len(block) == size:  # a half-written last block is skipped
                yield from _open(block)

    def summary(self) -> str:
        try:
            return self.summary_path.read_text("utf-8").strip()
        except OSError:
            return ""

    def catch_up(self) -> None:
        """Summarise what is too old to be among the last messages."""
        self._update_summary(keep=RECENT)

    def wait(self) -> None:
        if self._worker is not None:
            self._worker.join(timeout=60)

    def _update_summary(self, keep: int = 0) -> None:
        if self._summarize is None:
            return
        with self._summarising:
            while True:
                with self._lock:
                    waiting = self._unsummarised[:max(0, len(self._unsummarised) - keep)]
                batch = waiting[:_BATCH]
                if not batch:
                    return
                try:
                    text = self._summarize(self.summary(), batch)
                    if not text:
                        return
                    _replace(self.summary_path, (text + "\n").encode("utf-8"))
                    with self._lock:
                        del self._unsummarised[:len(batch)]
                        self._save()
                except (local_model.Unavailable, OSError):
                    return  # kept, and tried again next time

    def context(self, include_private: bool) -> str:
        """What to tell a model at the start of a session."""
        lines = [
            f"[{m['at'][:16].replace('T', ' ')}, session {m['session']}] "
            f"{m['who']}: {m['text'][:LINE_CHARS]}"
            for m in self.earlier if include_private or not m["private"]]
        while lines and sum(map(len, lines)) > CONTEXT_CHARS:
            del lines[0]
        summary = self.summary()[:CONTEXT_CHARS]
        if not lines and not summary:
            return ""
        parts = ["What you remember of earlier conversations with this user, "
                 "for reference only. Do not reply to it."]
        if summary:
            parts.append(f"Summary: {summary}")
        if lines:
            parts += ["Last messages:", *lines]
        parts.append("End of what you remember.")
        return "\n".join(parts) + "\n\n"
