"""Ask Claude through the Claude Code command line, and get the answer back.

Chat only: every tool, MCP server, hook and plugin is switched off, so a
misheard sentence can at worst produce an odd answer. The question's text, and
with a session's first one the remembered summary and recent messages, go to
Anthropic; nothing else here leaves the machine.

Everything sent passes through one place, `ClaudeChat._send`, which scrubs it
first (see scrub.py): private details leave as placeholders such as [EMAIL_1]
and are put back in the reply. If scrubbing fails, nothing is sent.
"""

from __future__ import annotations

import ctypes
import json
import queue
import shutil
import subprocess
import threading
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path

import settings
from scrub import Scrubber

WORK_DIR = settings.SETTINGS_PATH.with_name("claude")
TIMEOUT = 120
SYSTEM_PROMPT = (
    "You are Watson, a voice assistant. The user's words come from speech "
    "recognition and your reply is read aloud. Answer in short plain "
    "sentences. No markdown, lists, code blocks or links. "
    "A small model also runs on the user's own computer. When a request is "
    "only a greeting or small talk, where a mistake would not matter, reply "
    "with exactly LOCAL: followed by the request, with nothing before or "
    "after. Answer everything else yourself, including facts, numbers and "
    "conversions, and anything when told to answer it yourself. "
    "Words in square brackets such as [EMAIL_1], [NAME_2] or [ADDRESS_1] stand "
    "for private details that are hidden from you. Treat each as the real "
    "thing, and when you mention one, write its placeholder exactly as given."
)
NAMES_DOWN = "Name check is off: sent with patterns and your list only"
_UNSET = object()


class _Cancelled(Exception):
    """The question was withdrawn before it was sent."""


def claude_command() -> list[str] | None:
    found = shutil.which("claude")
    if not found:
        local = Path.home() / ".local" / "bin" / "claude.exe"
        found = str(local) if local.exists() else None
    if not found:
        return None
    return [found, "-p", "--safe-mode", "--tools", "", "--strict-mcp-config",
            "--system-prompt", SYSTEM_PROMPT, "--output-format", "json"]


def is_desktop_app(path: str) -> bool:
    """The Claude desktop app, not the command-line program of the same name."""
    path = path.lower().replace("/", "\\")
    return path.endswith("\\claude.exe") and (
        "\\windowsapps\\claude_" in path or "\\anthropicclaude\\" in path)


def desktop_app_open() -> bool:
    """True while the app is running, including only in the tray."""
    psapi = ctypes.WinDLL("psapi")
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD)]
    ids = (wintypes.DWORD * 4096)()
    used = wintypes.DWORD()
    if not psapi.EnumProcesses(ids, ctypes.sizeof(ids), ctypes.byref(used)):
        return False
    name = ctypes.create_unicode_buffer(1024)
    for pid in ids[: used.value // ctypes.sizeof(wintypes.DWORD)]:
        handle = kernel32.OpenProcess(0x1000, False, pid)  # limited query
        if not handle:
            continue
        size = wintypes.DWORD(len(name))
        found = kernel32.QueryFullProcessImageNameW(handle, 0, name,
                                                    ctypes.byref(size))
        kernel32.CloseHandle(handle)
        if found and is_desktop_app(name.value):
            return True
    return False


class ClaudeChat:
    """One running conversation. Answers arrive on `replies` as (ok, text)."""

    def __init__(self, command: list[str] | None, work_dir: Path = WORK_DIR,
                 scrubber: Scrubber | object = _UNSET) -> None:
        if scrubber is _UNSET:
            scrubber = Scrubber()
        if not isinstance(scrubber, Scrubber):
            raise ValueError("Claude is never asked without a scrubber")
        self.command = command
        self.work_dir = work_dir
        self.scrubber = scrubber
        self.replies: queue.Queue[tuple[bool, str]] = queue.Queue()
        self.notices: queue.Queue[str] = queue.Queue()  # for the status line
        scrubber.on_names_down = lambda: self.notices.put(NAMES_DOWN)
        self._session: str | None = None
        self.background: Callable[[], str] | None = None  # earlier sessions
        self._job = 0  # a newer question, reset or cancel makes older ones moot

    @property
    def available(self) -> bool:
        return self.command is not None

    def ask(self, question: str) -> None:
        self._job += 1
        threading.Thread(target=self._run, args=(self._job, question),
                         daemon=True).start()

    def cancel(self) -> None:
        self._job += 1

    def reset(self) -> None:
        self.cancel()
        self._session = None
        self.background = None  # a new chat starts clean
        self.scrubber.clear()

    def ask_once(self, text: str) -> tuple[bool, str] | None:
        """One question outside the spoken conversation, for a stuck background
        job (escalate.py). Blocking. None means nothing was sent."""
        if not self.command:
            return None
        try:
            self.work_dir.mkdir(parents=True, exist_ok=True)
            done = self._send(None, list(self.command), text)
            reply = json.loads(done.stdout)
            answer = self.scrubber.restore(str(reply.get("result") or "").strip())
            return bool(answer) and not reply.get("is_error"), answer
        except (subprocess.TimeoutExpired, OSError, ValueError, AttributeError):
            return False, ""
        except Exception:  # the scrubber failed
            return None

    def _send(self, job: int | None, command: list[str], text: str) -> subprocess.CompletedProcess:
        """The one way out to Claude. What leaves is what the scrubber returns."""
        safe = self.scrubber.scrub(text)
        if job is not None and job != self._job:  # stopped, or a new chat, meanwhile
            raise _Cancelled
        # stdin, not argv: speech is data and never becomes an option.
        return subprocess.run(
            command, input=safe, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=TIMEOUT,
            cwd=self.work_dir,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def _run(self, job: int, question: str) -> None:
        command = list(self.command)
        if self._session:
            command += ["--resume", self._session]
        try:
            if not self._session and self.background:
                question = self.background() + question
            self.work_dir.mkdir(parents=True, exist_ok=True)
            done = self._send(job, command, question)
            reply = json.loads(done.stdout)
            text = self.scrubber.restore(str(reply.get("result") or "").strip())
            ok = bool(text) and not reply.get("is_error")
        except _Cancelled:
            return
        except subprocess.TimeoutExpired:
            ok, text, reply = False, "Claude took too long to answer", {}
        except (OSError, ValueError, AttributeError) as exc:
            ok, text, reply = False, f"{type(exc).__name__}: {exc}", {}
        except Exception:  # the scrubber failed, so nothing was sent
            ok, text, reply = False, "could not hide private details, so nothing was sent", {}
        if job != self._job:
            return
        if ok:
            self._session = reply.get("session_id") or self._session
        self.replies.put((ok, text or "no answer"))
