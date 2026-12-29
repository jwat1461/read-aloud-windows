"""Tests for the OS-wide hotkey reader and its tray icon.

Registers the real system hotkeys and adds a real notification-area icon for the
duration of the run. Speech plays at low volume.

Note: these deliberately never call send_copy(), which would inject a real Ctrl+C
into whatever window happens to be focused. The auto-read tests put text on the
clipboard through the Win32 API rather than Tk, because the formats a password
manager attaches are the whole point and Tk cannot write them.

    python -m unittest test_global_reader -v
"""

import base64
import copy
import ctypes
import gc
import html
import json
import re
import subprocess
import sys
import tempfile
import time
import tkinter as tk
import unittest
from ctypes import wintypes
from pathlib import Path

import global_reader
import pacing
import reading
import settings
import training
import tray
from global_reader import HOTKEYS, GlobalReader

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

GMEM_MOVEABLE = 0x0002

kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalLock.restype = wintypes.LPVOID
kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
user32.OpenClipboard.restype = wintypes.BOOL
user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.EmptyClipboard.restype = wintypes.BOOL
user32.CloseClipboard.restype = wintypes.BOOL
user32.SetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.RegisterClipboardFormatW.restype = wintypes.UINT
user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]

CF_BINARY_JUNK = user32.RegisterClipboardFormatW("ReadAloudTestBinary")

user32.GetClassInfoW.restype = wintypes.BOOL
user32.GetClassInfoW.argtypes = [
    wintypes.HINSTANCE,
    wintypes.LPCWSTR,
    ctypes.POINTER(tray.WNDCLASSW),
]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]

user32.GetMenuState.restype = wintypes.UINT
user32.GetMenuState.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
user32.DestroyMenu.argtypes = [wintypes.HMENU]
MF_BYCOMMAND = 0x0000
# What GetMenuState returns for a command that is not in the menu at all.
MENU_ITEM_MISSING = 0xFFFFFFFF


def window_class_exists(name) -> bool:
    """True while `name` is still registered against this process."""
    info = tray.WNDCLASSW()
    instance = kernel32.GetModuleHandleW(None)
    return bool(user32.GetClassInfoW(instance, name, ctypes.byref(info)))


def _moveable(data: bytes):
    """A GMEM_MOVEABLE copy of `data`; the clipboard owns it once handed over."""
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    pointer = kernel32.GlobalLock(handle)
    ctypes.memmove(pointer, data, len(data))
    kernel32.GlobalUnlock(handle)
    return handle


def set_clipboard(hwnd, text=None, extra=()):
    """Write the clipboard the Win32 way, with whatever extra formats we like.

    `hwnd` has to be a real window: EmptyClipboard called with a NULL owner
    leaves the clipboard ownerless and every SetClipboardData after it fails.
    """
    for _attempt in range(20):
        if user32.OpenClipboard(hwnd):
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("another process is holding the clipboard open")
    try:
        user32.EmptyClipboard()
        if text is not None:
            user32.SetClipboardData(
                global_reader.CF_UNICODETEXT,
                _moveable(text.encode("utf-16-le") + bytes(2)),
            )
        for fmt, value in extra:
            user32.SetClipboardData(fmt, _moveable(int(value).to_bytes(4, "little")))
    finally:
        user32.CloseClipboard()


def another_copy_is_running() -> bool:
    """True when the installed reader is already up.

    It holds every Ctrl+Alt hotkey for as long as it runs, so a suite that
    starts a second reader cannot have them. Worth reporting as a skip rather
    than a failure: nothing is wrong with the code, there are simply two copies.
    """
    handle, already = global_reader.claim_single_instance()
    global_reader.release_single_instance(handle)
    return already


# Comfortably past the 4-sentence / 60-word bypass, so summary mode engages.
SUMMARY_FIXTURE = (
    "The migration failed twice overnight before it finally finished. We are "
    "blocked on the reporting rebuild until someone signs off on the schema. "
    "The client has asked three separate times now and is threatening to ask "
    "for a refund. Nobody has been able to reproduce the error on staging at "
    "all. It costs $4000 a month to keep both environments alive while this "
    "drags on. The deadline was Friday and it is already Tuesday afternoon. "
    "Can we please get a decision today? Everything else in the release is "
    "ready and waiting."
)


_REAL_LOG = None
_REAL_SETTINGS = None
_REAL_CORPUS = None


def setUpModule():
    """Keep the score log out of the user's real %APPDATA% while testing."""
    global _REAL_LOG, _REAL_SETTINGS, _REAL_CORPUS
    import tempfile
    from pathlib import Path as _Path
    import summarize as _s
    _REAL_LOG = _s.default_log_path
    scratch = _Path(tempfile.mkdtemp()) / "summary_log.jsonl"
    _s.default_log_path = lambda: scratch

    # The suite drives the real app, and changing voice, speed or volume
    # persists through settings.save() to the shared file the installed copy
    # reads. A test run must never leave somebody's reader muted, so the whole
    # suite writes to a scratch settings file instead of %APPDATA%.
    _REAL_SETTINGS = settings.SETTINGS_PATH
    scratch_settings = _Path(tempfile.mkdtemp()) / "settings.json"
    scratch_settings.write_text(
        json.dumps({k: v for k, v in settings.DEFAULTS.items()}), "utf-8"
    )
    settings.SETTINGS_PATH = scratch_settings

    # The training corpus holds source text. A test run must never append to
    # the one the user has been building, and must never create one at all
    # for a user who has deliberately never opted in.
    _REAL_CORPUS = training.corpus_path
    scratch_corpus = _Path(tempfile.mkdtemp()) / "training" / "corpus.jsonl"
    training.corpus_path = lambda: scratch_corpus


def tearDownModule():
    import summarize as _s
    _s.default_log_path = _REAL_LOG
    settings.SETTINGS_PATH = _REAL_SETTINGS
    training.corpus_path = _REAL_CORPUS


def pump(app, seconds, until=None):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.update()
        if until is not None and until():
            return True
        time.sleep(0.02)
    return until() if until else False


class GlobalReaderBehaviour(unittest.TestCase):
    def setUp(self):
        # One scratch corpus is shared by the whole module and these tests
        # assert counts, so each starts from nothing -- before the app is
        # built, because it counts the file once at startup.
        scratch = training.corpus_path()
        if scratch.exists():
            scratch.unlink()
        self.app = GlobalReader()
        self.app.update()
        pump(self.app, 6, lambda: bool(self.app.voice_box.cget("values")))
        self._fail_on_swallowed_callbacks()
        self.app.prefs["auto_read_clipboard"] = False
        self.app.prefs["summary_mode"] = False
        self.app.set_volume(12)
        self.app.set_rate(6)
        self.app.update()

    def tearDown(self):
        # Auto-read is shared, persisted state: never leave a test run with it
        # switched on, or the machine starts reading everything you copy.
        self.app.prefs["auto_read_clipboard"] = False
        self.app.prefs["summary_mode"] = False
        self.app.prefs["auto_read_max_chars"] = settings.DEFAULTS["auto_read_max_chars"]
        self.app.prefs["adaptive_pace"] = copy.deepcopy(settings.ADAPTIVE_PACE_DEFAULTS)
        self.app._on_close()
        self.assertFalse(self.app.engine.alive)
        # Tk only tears its interpreter down when the object is finally freed,
        # and that has to happen here, on the thread that built it. Left to a
        # collection triggered from the tray or speech-reader thread it aborts
        # the run with "Tcl_AsyncDelete: async handler deleted by the wrong
        # thread", tens of tests later and nowhere near the cause.
        self.app = None
        gc.collect()
        self._assert_no_swallowed_callbacks()

    # ------------------------------------------------------------- helpers

    def _fail_on_swallowed_callbacks(self):
        """Make Tk stop eating exceptions.

        An exception raised inside an after() callback goes to
        report_callback_exception, which prints it and carries on. In this suite
        that turned a stale test double into a queue that simply stopped
        draining, with nothing in the failure to say why. Collected here and
        asserted in tearDown, so the next one is a named failure instead.
        """
        self.callback_errors = []
        self.app.report_callback_exception = (
            lambda exc, value, tb: self.callback_errors.append((exc, value))
        )

    def _assert_no_swallowed_callbacks(self):
        if getattr(self, "callback_errors", None):
            exc, value = self.callback_errors[0]
            raise AssertionError(
                f"{len(self.callback_errors)} exception(s) were raised inside Tk "
                f"callbacks and swallowed; first was {exc.__name__}: {value}"
            )


    def _clipboard(self, text=None, extra=()):
        set_clipboard(self.app.winfo_id(), text, extra)
        self.app.update()

    def _update_now(self):
        """Deliver a clipboard update the way the tray thread would."""
        self.app._on_clipboard_update(tray.clipboard_sequence())

    def _record_spoken(self):
        """Collect the texts that actually reach the player, in order."""
        spoken = []
        original = self.app.speak

        # *args/**kwargs deliberately: a stand-in pinned to today's parameter
        # list fails as a TypeError inside a Tk after() callback, where it is
        # printed and swallowed, and the only symptom is a queue that quietly
        # stops draining. Ask how that was found.
        def recording(text, *args, **kwargs):
            spoken.append(text)
            original(text, *args, **kwargs)

        self.app.speak = recording
        return spoken

    # ---------------------------------------------------------------- hotkeys

    def test_all_hotkeys_registered(self):
        if another_copy_is_running():
            self.skipTest(
                "Read Aloud Anywhere is already running and owns the hotkeys; "
                "quit it from the tray to check this one"
            )
        self.assertEqual(
            self.app.tray.failed_hotkeys,
            [],
            "some hotkeys were already taken by another app",
        )
        self.assertTrue(self.app.tray.is_alive())

    def test_hotkey_table_is_unique(self):
        combos = [(mods, vk) for mods, vk, _label, _desc in HOTKEYS.values()]
        self.assertEqual(len(combos), len(set(combos)))

    def test_closing_the_window_never_quits_the_app(self):
        """It used to quit outright when the icon was missing. The icon goes
        missing for ordinary reasons -- Explorer restarting, or the shell not
        being ready at login -- and a background reader that exits when you
        close its window is indistinguishable from one that crashed."""
        quit_calls = []
        self.app.quit_app = lambda: quit_calls.append("quit")

        self.app.tray.tray_ok = False
        self.app.tray.readd_icon = lambda: False
        self.app.hide_to_tray()
        self.app.update()

        self.assertEqual(quit_calls, [], "closing the window quit the app")
        self.assertEqual(self.app.state(), "normal", "the window vanished instead")
        self.assertIn("Quit", self.app.status_var.get())

    def test_a_lost_tray_icon_is_asked_for_again_before_giving_up(self):
        asked = []
        self.app.tray.tray_ok = False
        self.app.tray.readd_icon = lambda: (asked.append("readd"), True)[1]

        self.app.hide_to_tray()
        self.app.update()
        self.assertEqual(asked, ["readd"])
        self.assertEqual(self.app.state(), "withdrawn", "it did not hide")
        self.app.deiconify()

    def test_the_app_listens_for_explorer_restarting(self):
        """Explorer destroys every tray icon when it restarts; putting it back
        is the app's job. Without this the icon just disappears."""
        self.assertTrue(tray.WM_TASKBARCREATED, "TaskbarCreated was not registered")
        self.assertTrue(self.app.tray.readd_icon(), "the icon would not come back")
        self.assertTrue(self.app.tray.tray_ok)

    def test_a_callback_error_is_written_down_not_lost(self):
        """Under pythonw there is no console, so a swallowed exception leaves
        nothing behind at all. That is what makes "it quit for no reason"
        unanswerable."""
        import global_reader as gr

        written = []
        original = gr.record_crash
        gr.record_crash = lambda where, exc: written.append((where, type(exc)))
        try:
            self.app._on_callback_error(ValueError, ValueError("boom"), None)
        finally:
            gr.record_crash = original

        self.assertEqual(written, [("callback", ValueError)])
        self.assertIn("crash.log", self.app.status_var.get())

    def test_tray_icon_was_added(self):
        self.assertTrue(self.app.tray.tray_ok, "Shell_NotifyIcon rejected the icon")

    def test_tray_thread_stops_cleanly(self):
        self.app.tray.stop()
        self.app.tray.join(timeout=5)
        self.assertFalse(self.app.tray.is_alive())

    def test_the_tray_unregisters_its_window_class(self):
        """Its class name is built from a thread id, and Windows recycles those.

        Leaving the class registered means the next tray thread handed the same
        id cannot create its window at all: no icon, no clipboard listener, and
        nothing said about either. Seen in the wild as a RegisterClassW failure
        part way through a long run.
        """
        name = f"ReadAloudTray{self.app.tray._thread_id}"
        self.assertTrue(window_class_exists(name), "the class was never registered")

        self.app.tray.stop()
        self.app.tray.join(timeout=5)
        self.assertFalse(
            window_class_exists(name), "the window class outlived the tray thread"
        )

    def test_a_hotkey_clash_is_announced_and_not_swallowed(self):
        balloons = []
        self.app.tray.notify = (
            lambda title, message, warning=False: balloons.append((message, warning))
        )
        self.app.tray.failed_hotkeys = ["Ctrl+Alt+R", "Ctrl+Alt+S"]
        self.app._report_hotkey_failures()

        self.assertEqual(len(balloons), 1, "a lost hotkey went unreported")
        message, warning = balloons[0]
        self.assertIn("Ctrl+Alt+R", message)
        self.assertIn("Ctrl+Alt+S", message)
        self.assertTrue(warning)
        self.assertIn("Ctrl+Alt+R", self.app.status_var.get())

    def test_summary_mode_toggles_from_hotkey_and_tray_and_persists(self):
        balloons = []
        self.app.tray.notify = (
            lambda title, message, warning=False: balloons.append(message)
        )
        self.app.prefs["summary_mode"] = False

        self.app._handle_hotkey(global_reader.HOTKEY_SUMMARY)
        self.assertTrue(self.app.prefs["summary_mode"])
        self.assertTrue(settings.load()["summary_mode"])
        self.assertTrue(self.app.tray.snapshot()["summary_mode"])
        self.assertIn("summary", self.app.tray.tooltip_text().lower())
        self.assertEqual(balloons, ["Summary mode on"])

        self.app._handle_menu(tray.CMD_SUMMARY)
        self.assertFalse(self.app.prefs["summary_mode"])
        self.assertFalse(settings.load()["summary_mode"])
        self.assertFalse(self.app.tray.snapshot()["summary_mode"])
        self.assertEqual(balloons, ["Summary mode on", "Summary mode off"])

    def test_summary_mode_off_reads_the_text_verbatim(self):
        self.app.prefs["summary_mode"] = False
        full = reading.plan(SUMMARY_FIXTURE, summary=False).sentences

        self.app.speak(SUMMARY_FIXTURE, "clipboard")
        self.assertEqual(self.app.pieces, full)
        self.assertEqual(self.app.scope, "clipboard")
        self.app.stop()

    def test_summary_mode_on_reads_the_summary_and_says_so(self):
        self.app.prefs["summary_mode"] = True
        full = reading.plan(SUMMARY_FIXTURE, summary=False).sentences

        self.app.speak(SUMMARY_FIXTURE, "clipboard")
        self.assertLess(len(self.app.pieces), len(full), "nothing was summarized")
        for piece in self.app.pieces:
            self.assertIn(piece, full, "a sentence was invented")
        self.assertEqual(self.app.scope, "clipboard summary")
        self.app.stop()

    def test_the_queue_holds_raw_text_and_summarizes_at_dequeue(self):
        """Queued items are summarized when they come off the queue, not when
        they go on: flipping the mode mid-queue must apply to what is still
        waiting."""
        self.app.prefs["summary_mode"] = True
        self.app.set_rate(-2)
        self.app.speak("A short item that is playing right now.", "clipboard")
        self.app.toggle_pause()

        self.app._enqueue_auto_read(SUMMARY_FIXTURE)
        self.assertEqual(
            self.app.auto_queue, [SUMMARY_FIXTURE], "the queue stored a summary"
        )

        self.app.engine.stop()
        self.app._finish()
        full = reading.plan(SUMMARY_FIXTURE, summary=False).sentences
        self.assertLess(len(self.app.pieces), len(full), "dequeue did not summarize")
        self.assertEqual(self.app.auto_queue, [])
        self.app.stop()

    def test_queue_order_survives_summarization(self):
        self.app.prefs["summary_mode"] = True
        self.app.set_rate(6)
        spoken = self._record_spoken()

        first = SUMMARY_FIXTURE
        second = SUMMARY_FIXTURE.replace("migration", "overnight import")
        self.app.speak("Playing first of all.", "clipboard")
        self.app._enqueue_auto_read(first)
        self.app._enqueue_auto_read(second)
        self.assertEqual(self.app.auto_queue, [first, second])

        self.assertTrue(
            pump(self.app, 60, lambda: self.app.state_name == "idle" and not self.app.auto_queue),
            "the queue never drained",
        )
        self.assertEqual(spoken, ["Playing first of all.", first, second])

    def test_skip_drops_the_whole_summarized_item(self):
        self.app.prefs["summary_mode"] = True
        self.app.set_rate(-2)
        self.app.speak(SUMMARY_FIXTURE, "clipboard")
        self.assertGreater(len(self.app.pieces), 1, "need more than one sentence")
        self.app._enqueue_auto_read("The item that comes after it.")

        self.app._handle_hotkey(global_reader.HOTKEY_NEXT)
        self.assertEqual(self.app.pieces, ["The item that comes after it."])
        self.assertEqual(self.app.auto_queue, [])
        self.app.stop()

    def _fresh_summarizer(self, source, budget=None):
        """A scorer with no duplicate memory, for comparing two paths on the
        same text without the second one being called a repeat."""
        import summarize as _s
        return _s.ExtractiveSummarizer(
            log_path=self.app.summarizer.log_path, source=source,
            budget=budget or self.app.summarizer.budget,
        )

    def _record_engine(self):
        """Everything actually handed to SAPI, so the cue can be seen."""
        uttered = []
        original = self.app.engine.speak

        def recording(text):
            uttered.append(text)
            original(text)

        self.app.engine.speak = recording
        return uttered

    def test_the_summary_cue_is_spoken_before_a_summarized_item(self):
        self.app.prefs["summary_mode"] = True
        uttered = self._record_engine()

        self.app.speak(SUMMARY_FIXTURE, "clipboard")
        self.assertTrue(uttered)
        self.assertTrue(
            uttered[0].startswith(reading.CUE), f"no cue: {uttered[0]!r}"
        )
        self.assertIn(self.app.pieces[0], uttered[0])
        self.app.stop()

    def test_no_cue_is_spoken_for_text_that_was_not_trimmed(self):
        self.app.prefs["summary_mode"] = True
        uttered = self._record_engine()

        short = (
            "The build failed again this morning after the deploy. "
            "Nobody can reproduce it. We are blocked until someone looks."
        )
        self.app.speak(short, "clipboard")
        self.assertTrue(uttered)
        self.assertFalse(
            uttered[0].startswith(reading.CUE), "cued text it never trimmed"
        )
        self.app.stop()

    def test_the_cue_is_spoken_once_not_before_every_sentence(self):
        self.app.prefs["summary_mode"] = True
        self.app.set_rate(8)
        uttered = self._record_engine()

        self.app.speak(SUMMARY_FIXTURE, "clipboard")
        self.assertTrue(
            pump(self.app, 45, lambda: self.app.state_name == "idle"),
            "the summary never finished",
        )
        cued = [u for u in uttered if u.startswith(reading.CUE)]
        self.assertEqual(len(cued), 1, uttered)

    def test_read_full_source_reads_the_untrimmed_text_with_summary_on(self):
        self.app.prefs["summary_mode"] = True
        full = reading.plan(SUMMARY_FIXTURE, summary=False).sentences

        self.app.speak(SUMMARY_FIXTURE, "clipboard")
        self.assertLess(len(self.app.pieces), len(full), "nothing was summarized")
        self.assertEqual(self.app.last_source, SUMMARY_FIXTURE)

        self.app._handle_hotkey(global_reader.HOTKEY_FULL)
        self.assertEqual(self.app.pieces, full, "Ctrl+Alt+F did not read it all")
        self.assertEqual(self.app.scope, "full text")
        self.assertFalse(self.app.cue_pending, "cued untrimmed text")
        self.app.stop()

    def test_read_full_source_works_with_summary_mode_off_too(self):
        self.app.prefs["summary_mode"] = False
        full = reading.plan(SUMMARY_FIXTURE, summary=False).sentences

        self.app.speak(SUMMARY_FIXTURE, "clipboard")
        self.app.stop()
        self.app._handle_hotkey(global_reader.HOTKEY_FULL)
        self.assertEqual(self.app.pieces, full)
        self.app.stop()

    def test_read_full_source_before_anything_was_read_says_so(self):
        self.app._handle_hotkey(global_reader.HOTKEY_FULL)
        self.assertEqual(self.app.state_name, "idle")
        self.assertIn("nothing", self.app.status_var.get().lower())

    def test_read_full_source_leaves_the_queue_where_it_was(self):
        self.app.prefs["summary_mode"] = True
        self.app.set_rate(-2)
        self.app.speak(SUMMARY_FIXTURE, "clipboard")
        self.app._enqueue_auto_read("Still waiting its turn.")

        self.app._handle_hotkey(global_reader.HOTKEY_FULL)
        self.assertEqual(
            self.app.auto_queue, ["Still waiting its turn."], "the queue jumped"
        )
        self.app.stop()

    def test_a_second_copy_bows_out_and_leaves_the_hotkeys_alone(self):
        """Two copies would fight over the hotkeys, and the loser goes silent."""
        handle, _already = global_reader.claim_single_instance()
        try:
            second = subprocess.run(
                [sys.executable, str(Path(global_reader.__file__).resolve())],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertIn("already running", second.stdout.lower())
        finally:
            global_reader.release_single_instance(handle)

        # ...and it did not take Ctrl+Alt+R down with it on the way out.
        stolen = tray.user32.RegisterHotKey(None, 987, global_reader._MODS, ord("R"))
        if stolen:
            tray.user32.UnregisterHotKey(None, 987)
        self.assertFalse(stolen, "the first copy lost Ctrl+Alt+R")

    # -------------------------------------------------------------- playback

    def test_reads_the_clipboard_on_hotkey(self):
        self.app.clipboard_clear()
        self.app.clipboard_append("First sentence here. Second sentence here.")
        self.app.update()

        self.app._handle_hotkey(global_reader.HOTKEY_CLIPBOARD)
        self.assertEqual(self.app.state_name, "speaking")
        self.assertEqual(len(self.app.pieces), 2)
        self.assertIn("clipboard", self.app.status_var.get())

        self.assertTrue(
            pump(self.app, 30, lambda: self.app.state_name == "idle"),
            "clipboard reading never finished",
        )

    def test_empty_clipboard_is_reported(self):
        self.app.clipboard_clear()
        self.app.clipboard_append("   ")
        self.app.update()
        self.app._handle_hotkey(global_reader.HOTKEY_CLIPBOARD)
        self.assertEqual(self.app.state_name, "idle")
        self.assertIn("empty", self.app.status_var.get().lower())

    def test_pause_and_stop_hotkeys(self):
        self.app.clipboard_clear()
        self.app.clipboard_append("One two three four five six seven eight nine ten.")
        self.app.set_rate(-2)
        self.app.update()

        self.app._handle_hotkey(global_reader.HOTKEY_CLIPBOARD)
        pump(self.app, 0.8)

        self.app._handle_hotkey(global_reader.HOTKEY_PAUSE)
        self.assertEqual(self.app.state_name, "paused")
        self.assertEqual(self.app.pause_btn.cget("text"), "Resume")

        self.app._handle_hotkey(global_reader.HOTKEY_PAUSE)
        self.assertEqual(self.app.state_name, "speaking")

        self.app._handle_hotkey(global_reader.HOTKEY_STOP)
        self.assertEqual(self.app.state_name, "idle")
        self.assertEqual(self.app.pieces, [])

    def test_stop_when_idle_is_harmless(self):
        self.app._handle_hotkey(global_reader.HOTKEY_STOP)
        self.assertEqual(self.app.state_name, "idle")

    def test_read_hotkey_stops_when_already_reading(self):
        """Ctrl+Alt+R is a toggle — pressing it again shuts the voice up."""
        self.app.clipboard_clear()
        self.app.clipboard_append("A fairly long sentence to give us time to react.")
        self.app.set_rate(-2)
        self.app.update()

        self.app._handle_hotkey(global_reader.HOTKEY_CLIPBOARD)
        pump(self.app, 0.6)
        self.assertEqual(self.app.state_name, "speaking")

        self.app._handle_hotkey(global_reader.HOTKEY_READ)
        self.assertEqual(self.app.state_name, "idle", "second press did not stop it")
        self.assertEqual(self.app.status_var.get(), "Stopped")

    # ------------------------------------------------------------- clipboard

    def test_no_selection_times_out_with_a_helpful_message(self):
        self.app.clipboard_clear()
        self.app.update()
        self.app._saved_clipboard = "previous value"

        self.app._collect_copy(global_reader.CLIPBOARD_WAIT_MS)
        self.assertEqual(self.app.state_name, "idle")
        self.assertIn("No text selected", self.app.status_var.get())

    def test_clipboard_is_restored_after_a_capture(self):
        original = "something the user had copied earlier"
        self.app.clipboard_clear()
        self.app.clipboard_append(original)
        self.app.update()

        self.app._saved_clipboard = self.app._read_clipboard()
        self.app.clipboard_clear()
        self.app.clipboard_append("temporary selection text.")
        self.app.update()

        self.app._restore_clipboard()
        self.app.update()
        self.assertEqual(self.app._read_clipboard(), original)
        self.assertIsNone(self.app._saved_clipboard)

    def test_a_clipboard_another_app_grabbed_is_not_reported_empty(self):
        """A failed read is not an empty clipboard.

        Windows lets one process hold the clipboard at a time, so in the moment
        after a copy -- while a clipboard manager or the history service is
        still reading it -- Tk's get raises. The reader announces "Clipboard is
        empty" out loud, and saying that about text you can see is the bug.
        """
        self._clipboard(SUMMARY_FIXTURE)
        real_get = self.app.clipboard_get
        refused = []

        def grabbed(*args, **kwargs):
            if len(refused) < 2:
                refused.append(1)
                # Tk's own wording, caught in the wild by reading the clipboard
                # immediately after writing it with the reader running.
                raise tk.TclError(
                    "clipboard cannot be opened, another application grabbed it"
                )
            return real_get(*args, **kwargs)

        self.app.clipboard_get = grabbed
        try:
            self.assertEqual(self.app._read_clipboard(), SUMMARY_FIXTURE)
        finally:
            self.app.clipboard_get = real_get
        self.assertEqual(len(refused), 2, "the read never retried")

    def test_a_clipboard_that_never_opens_gives_up(self):
        """The retry runs on the UI thread, so it has to be bounded."""
        self._clipboard(SUMMARY_FIXTURE)
        real_get = self.app.clipboard_get

        def always_grabbed(*args, **kwargs):
            raise tk.TclError(
                "clipboard cannot be opened, another application grabbed it"
            )

        self.app.clipboard_get = always_grabbed
        started = time.monotonic()
        try:
            self.assertEqual(self.app._read_clipboard(), "")
        finally:
            self.app.clipboard_get = real_get
        self.assertLess(
            time.monotonic() - started, 2.0, "the retry sat on the UI thread too long"
        )

    def test_an_empty_clipboard_reads_as_empty_without_waiting(self):
        """The retry is for contention only. Nothing on the clipboard has to
        come back at once, or every capture pays the wait."""
        self._clipboard(None)
        started = time.monotonic()
        self.assertEqual(self.app._read_clipboard(), "")
        self.assertLess(
            time.monotonic() - started, 0.2, "waited out a clipboard that was empty"
        )

    def test_captured_selection_is_spoken(self):
        self.app.clipboard_clear()
        self.app.clipboard_append("Captured selection text. And a second part.")
        self.app._saved_clipboard = "older clipboard"
        self.app.update()

        self.app._collect_copy(0)
        self.assertEqual(self.app.state_name, "speaking")
        self.assertEqual(len(self.app.pieces), 2)
        self.assertIn("selection", self.app.status_var.get())

    # ------------------------------------------------------ voice / speed / volume

    # ----------------------------------------------------------------- brief

    def test_the_brief_hotkey_is_registered(self):
        self.assertIn(global_reader.HOTKEY_BRIEF, HOTKEYS)
        _mods, vk, label, _desc = HOTKEYS[global_reader.HOTKEY_BRIEF]
        self.assertEqual(label, "Ctrl+Alt+B")
        self.assertEqual(vk, ord("B"))

    def test_the_brief_hotkey_captures_the_selection(self):
        """Same capture as Ctrl+Alt+R: it must reuse that path, not repeat it."""
        called = []
        self.app._capture_selection = lambda brief=False: called.append(brief)
        self.app._handle_hotkey(global_reader.HOTKEY_BRIEF)
        self.assertEqual(called, [True], "the brief did not go through capture")

    def test_a_captured_selection_is_briefed_and_the_clipboard_restored(self):
        original = "something the user had copied earlier"
        self.app.clipboard_clear()
        self.app.clipboard_append(SUMMARY_FIXTURE)
        self.app._saved_clipboard = original
        self.app._capture_brief = True
        self.app.update()

        handed = []
        real = self.app.summarizer.summarize
        self.app.summarizer.summarize = lambda text: (handed.append(text)
                                                      or real(text))

        self.app._collect_copy(0)
        self.assertEqual(self.app.state_name, "speaking")
        self.assertEqual(len(handed), 1, "the summarizer was not handed the text")
        self.assertEqual(handed[0], SUMMARY_FIXTURE)
        self.assertLess(len(self.app.pieces), len(reading.plan(
            SUMMARY_FIXTURE, summary=False).sentences))

        self.app.stop()
        self.app._restore_clipboard()
        self.app.update()
        self.assertEqual(self.app._read_clipboard(), original)

    def test_a_brief_with_no_selection_behaves_exactly_as_a_read_does(self):
        """Inherited, not reimplemented: the same timeout, the same restore."""
        def outcome(brief):
            self.app.clipboard_clear()
            self.app.update()
            self.app._saved_clipboard = "previous value"
            self.app._capture_brief = brief
            spoken = self._record_spoken()
            self.app._collect_copy(global_reader.CLIPBOARD_WAIT_MS)
            self.app.update()
            self.app._restore_clipboard()
            self.app.update()
            return (self.app.state_name, list(spoken),
                    self.app._read_clipboard(), self.app._saved_clipboard)

        as_read = outcome(False)
        as_brief = outcome(True)
        self.assertEqual(as_read[0], as_brief[0], "state diverged")
        self.assertEqual(as_read[1], [], "the read path spoke something")
        self.assertEqual(as_brief[1], [], "the brief path spoke something")
        self.assertEqual(as_read[2], as_brief[2], "clipboard diverged")
        self.assertIsNone(as_brief[3])
        self.assertIn("No text selected", self.app.status_var.get())
        self.assertIn("Ctrl+Alt+B", self.app.status_var.get())

    def test_a_brief_speaks_the_opener_and_the_closing_count(self):
        uttered = self._record_engine()
        self.app.speak(SUMMARY_FIXTURE, "selection", summary=True, brief=True)
        self.assertTrue(uttered)
        self.assertTrue(
            uttered[0].startswith(reading.BRIEF_CUE), f"no opener: {uttered[0]!r}"
        )
        self.app.set_rate(8)
        self.assertTrue(
            pump(self.app, 45, lambda: self.app.state_name == "idle"),
            "the brief never finished",
        )
        self.assertTrue(
            uttered[-1].endswith("."), "the trailer was not spoken last"
        )
        self.assertIn("End of brief.", uttered[-1])

    def test_the_trailer_counts_what_was_kept_and_what_came_in(self):
        plan = reading.plan(SUMMARY_FIXTURE, summary=True, source="hotkey",
                            summarizer=self.app.summarizer)
        expected = reading.BRIEF_END.format(kept=plan.n_output,
                                            total=plan.n_input)
        self.assertIn(str(plan.n_input), expected)
        self.assertLess(plan.n_output, plan.n_input)

    def test_a_brief_does_not_turn_summary_mode_on(self):
        """A single request, not a mode. This is the whole point of Ctrl+Alt+B."""
        self.assertFalse(self.app.prefs["summary_mode"])
        self.app.speak(SUMMARY_FIXTURE, "selection", summary=True, brief=True)
        self.assertFalse(self.app.prefs["summary_mode"],
                         "the brief flipped the mode")
        self.app.stop()
        self.assertFalse(settings.load()["summary_mode"])

    def test_short_text_is_briefed_verbatim_without_the_framing(self):
        uttered = self._record_engine()
        short = "The build failed. Nobody knows why yet. We are blocked."
        self.app.speak(short, "selection", summary=True, brief=True)
        self.assertTrue(uttered)
        self.assertFalse(uttered[0].startswith(reading.BRIEF_CUE),
                         "framed text it never trimmed")
        self.app.stop()

    def test_briefing_the_same_text_twice_says_so_instead(self):
        self.app.speak(SUMMARY_FIXTURE, "selection", summary=True, brief=True)
        self.app.stop()
        uttered = self._record_engine()
        self.app.speak(SUMMARY_FIXTURE, "selection", summary=True, brief=True)
        self.assertEqual(uttered, [reading.DUPLICATE])
        self.assertEqual(self.app.state_name, "idle")

    def test_briefing_nothing_says_nothing_to_brief(self):
        uttered = self._record_engine()
        self.app.speak("   ", "selection", summary=True, brief=True)
        self.assertEqual(uttered, [reading.NOTHING])
        self.assertEqual(self.app.state_name, "idle")

    def test_the_tray_item_briefs_the_clipboard(self):
        self._clipboard(SUMMARY_FIXTURE)
        self.app._handle_menu(tray.CMD_BRIEF)
        self.assertEqual(self.app.state_name, "speaking")
        self.assertIn("brief", self.app.scope)
        self.app.stop()

    def test_a_brief_leaves_the_auto_read_queue_where_it_was(self):
        """It interrupts, it does not enqueue, and it does not clear."""
        self.app.auto_queue = ["First queued item.", "Second queued item."]
        self.app.speak(SUMMARY_FIXTURE, "selection", summary=True, brief=True)
        self.assertEqual(len(self.app.auto_queue), 2, "the brief ate the queue")
        self.app.stop()

    def test_private_clipboard_content_is_never_briefed(self):
        self._clipboard("a password", extra=((global_reader.CF_CLIPBOARD_HISTORY, 0),))
        spoken = self._record_spoken()
        self.app._handle_menu(tray.CMD_BRIEF)
        self.assertEqual(spoken, [], "private content was briefed")
        self.assertEqual(self.app.state_name, "idle")

    def test_the_queue_and_the_hotkey_pick_the_same_sentences(self):
        """One scorer, proven rather than assumed."""
        from_hotkey = reading.plan(SUMMARY_FIXTURE, summary=True,
                                   source="hotkey",
                                   summarizer=self._fresh_summarizer("hotkey"))
        from_queue = reading.plan(SUMMARY_FIXTURE, summary=True,
                                  source="queue",
                                  summarizer=self._fresh_summarizer("queue"))
        self.assertTrue(from_hotkey.summarized)
        self.assertEqual(from_hotkey.sentences, from_queue.sentences)
        self.assertEqual(from_hotkey.n_output, from_queue.n_output)

    def test_the_queue_path_respects_the_settings_budget(self):
        """The budget moved into settings.json; the queue reads it too."""
        import summarize as _s
        wide = _s.Budget(ratio=0.9, min_sentences=1, max_sentences=99,
                         min_chars=0)
        # ratio 0.9 would keep nearly everything; the ceiling has to bind.
        capped = _s.Budget(ratio=0.9, min_sentences=1, max_sentences=2,
                           min_chars=0)
        # ratio 0.01 would keep one; the floor has to bind.
        floored = _s.Budget(ratio=0.01, min_sentences=4, max_sentences=99,
                            min_chars=0)
        many = reading.plan(SUMMARY_FIXTURE, summary=True, source="queue",
                            summarizer=self._fresh_summarizer("queue", wide))
        few = reading.plan(SUMMARY_FIXTURE, summary=True, source="queue",
                           summarizer=self._fresh_summarizer("queue", capped))
        least = reading.plan(SUMMARY_FIXTURE, summary=True, source="queue",
                             summarizer=self._fresh_summarizer("queue", floored))
        self.assertGreater(len(many.sentences), len(few.sentences))
        self.assertEqual(len(few.sentences), 2, "the ceiling did not bind")
        self.assertEqual(len(least.sentences), 4, "the floor did not bind")

    def test_the_weight_set_was_recorded_once_at_startup(self):
        import json as _json
        rows = [_json.loads(line) for line
                in self.app.summarizer.log_path.read_text("utf-8").splitlines()
                if line.strip()]
        weights = [r for r in rows if r.get("event") == "weights"]
        self.assertTrue(weights, "no weight set was written at startup")
        self.assertEqual(weights[0]["source"], "hotkey")

    # ------------------------------------------- brief reaches the engine

    def _brief_and_drain(self, text):
        """Brief `text` through the capture path and return what the engine got.

        Deliberately entered at _collect_copy rather than at speak(): that is
        where the hotkey actually lands, and speak() rewrites state_name on the
        way in, so a path that leaves the app wedged looks fine from there.
        send_copy() is still never called -- it would inject a real Ctrl+C into
        whatever window happens to be focused.
        """
        self.app.clipboard_clear()
        self.app.clipboard_append(text)
        self.app._saved_clipboard = "older clipboard"
        self.app._capture_brief = True
        self.app.update()

        uttered = self._record_engine()
        self.app.set_rate(8)
        self.app._collect_copy(0)
        pump(self.app, 45, lambda: self.app.state_name == "idle")
        # Wedged state is the failure mode this whole group exists to catch.
        self.assertEqual(self.app.state_name, "idle",
                         "the brief path did not return to idle")
        self.assertFalse(self.app._capture_brief, "the capture flag stuck on")
        return list(uttered)

    def test_a_brief_hands_every_picked_sentence_to_the_engine(self):
        """Scoring and logging working proves nothing on its own: the picks
        have to arrive at the player."""
        plan = reading.plan(SUMMARY_FIXTURE, summary=True, source="hotkey",
                            summarizer=self._fresh_summarizer("hotkey"))
        self.assertTrue(plan.summarized, "the fixture stopped being summarized")

        uttered = self._brief_and_drain(SUMMARY_FIXTURE)
        self.assertEqual(len(uttered), len(plan.sentences),
                         "the engine did not get one utterance per sentence")
        for sentence, said in zip(plan.sentences, uttered):
            self.assertIn(sentence, said, "a picked sentence never reached the engine")
        self.assertTrue(uttered[0].startswith(reading.BRIEF_CUE))
        self.assertIn("End of brief.", uttered[-1])

    def test_a_verbatim_pass_through_reaches_the_engine_too(self):
        """The bypass paths speak the source; they are not a silent return."""
        short = "The build failed. Nobody knows why yet. We are blocked."
        expected = reading.plan(short, summary=False).sentences

        uttered = self._brief_and_drain(short)
        self.assertEqual(len(uttered), len(expected))
        for sentence, said in zip(expected, uttered):
            self.assertIn(sentence, said, "verbatim text never reached the engine")
        self.assertFalse(uttered[0].startswith(reading.BRIEF_CUE))

    def test_the_brief_after_a_duplicate_still_reaches_the_engine(self):
        """The regression the bug report named: a duplicate must not leave the
        brief path in a state where the next one is silent."""
        expected = reading.plan(SUMMARY_FIXTURE, summary=True, source="hotkey",
                                summarizer=self._fresh_summarizer("hotkey")).sentences
        first = self._brief_and_drain(SUMMARY_FIXTURE)
        # Count, not "more than one": a dropped first sentence still leaves the
        # rest audible, and "some noise came out" is not the assertion worth
        # making about a handoff.
        self.assertEqual(len(first), len(expected),
                         "the first brief did not reach the engine intact")

        repeat = self._brief_and_drain(SUMMARY_FIXTURE)
        self.assertEqual(repeat, [reading.DUPLICATE])

        other = (
            "The venue put its rate up in March and the increase is not "
            "sustainable past the summer. We are late filing the annual return "
            "and the deadline has already passed once. The treasurer is away "
            "until the end of the month, which leaves nobody able to sign the "
            "forms. Attendance was steady through the quarter but the Tuesday "
            "group has grown noticeably. Two people asked about transport, "
            "which we still cannot help with. We should decide about the venue "
            "before September or lose the slot entirely."
        )
        after_expected = reading.plan(other, summary=True, source="hotkey",
                                      summarizer=self._fresh_summarizer("hotkey")).sentences
        after = self._brief_and_drain(other)
        self.assertEqual(len(after), len(after_expected),
                         "silent or truncated after a duplicate -- the reported bug")
        for sentence, said in zip(after_expected, after):
            self.assertIn(sentence, said)
        self.assertTrue(after[0].startswith(reading.BRIEF_CUE))
        self.assertIn("End of brief.", after[-1])

    # ------------------------------------------------------ replay (Ctrl+Alt+L)

    def _log_rows(self):
        return [json.loads(line) for line
                in self.app.summarizer.log_path.read_text("utf-8").splitlines()
                if line.strip()]

    def _replay_and_drain(self):
        """Replay, and return only what this replay handed the engine.

        Sliced from a mark rather than trusting a fresh list: _record_engine()
        wraps whatever is already wrapped, so an earlier recorder keeps
        collecting and two of them cannot be told apart by identity.
        """
        uttered = self._record_engine()
        mark = len(uttered)
        self.app.replay_last()
        pump(self.app, 45, lambda: self.app.state_name == "idle")
        self.assertEqual(self.app.state_name, "idle", "the replay wedged")
        return list(uttered[mark:])

    def _menu_state(self, command):
        """The real popup menu's flags for one command.

        Built through the tray's own builder rather than asserted on the
        snapshot: the snapshot saying can_replay is not the same claim as the
        menu actually offering the item, and it is the menu the user clicks.
        """
        menu, submenus = self.app.tray._build_menu()
        try:
            return user32.GetMenuState(menu, command, MF_BYCOMMAND)
        finally:
            # Destroying the parent takes the submenus with it, but only
            # those actually attached to it; be explicit rather than leak
            # a menu handle per call in a suite that calls this often.
            user32.DestroyMenu(menu)
            for handle in submenus:
                user32.DestroyMenu(handle)

    def test_the_tray_offers_replay_only_once_something_has_been_spoken(self):
        state = self._menu_state(tray.CMD_REPLAY)
        self.assertNotEqual(state, MENU_ITEM_MISSING,
                            "there is no Replay item in the tray menu")
        self.assertTrue(state & tray.MF_GRAYED,
                        "replay was offered with nothing stored to replay")

        self._brief_and_drain(SUMMARY_FIXTURE)
        self.app._push_snapshot()
        self.assertFalse(self._menu_state(tray.CMD_REPLAY) & tray.MF_GRAYED,
                         "replay stayed greyed out after a brief")

    def test_a_replay_hands_the_engine_the_identical_text(self):
        """Equality, not "something came out": a replay that dropped the cue or
        the trailer would still make noise, and noise is what a listener cannot
        tell from the real thing."""
        first = self._brief_and_drain(SUMMARY_FIXTURE)
        self.assertTrue(first, "the brief never reached the engine")
        self.assertTrue(first[0].startswith(reading.BRIEF_CUE))

        self.assertEqual(self._replay_and_drain(), first,
                         "the replay was not word for word what was said")

    def test_replaying_twice_says_the_same_thing_twice(self):
        """A replay is playback, so it must not consume what it plays."""
        first = self._brief_and_drain(SUMMARY_FIXTURE)
        self.assertEqual(self._replay_and_drain(), first)
        self.assertEqual(self._replay_and_drain(), first,
                         "the second replay was not the same as the first")

    def test_a_replay_can_be_stopped_and_replayed_again(self):
        """Ctrl+Alt+X has to stop a replay like any other read, and stopping one
        must not be what empties the store."""
        first = self._brief_and_drain(SUMMARY_FIXTURE)

        self.app.replay_last()
        self.assertEqual(self.app.state_name, "speaking", "the replay never started")
        self.app.stop()
        pump(self.app, 5, lambda: self.app.state_name == "idle")
        self.assertEqual(self.app.state_name, "idle", "stop did not stop the replay")

        self.assertEqual(self._replay_and_drain(), first,
                         "the replay after a stop was not intact")

    def test_replay_with_nothing_stored_says_so_out_loud(self):
        """The empty case is the one that must never be silent: silence is
        exactly what the reader looks like when it is broken."""
        self.assertIsNone(self.app.last_spoken, "something was stored already")
        uttered = self._record_engine()
        self.app.replay_last()
        self.app.update()
        self.assertEqual(uttered, [reading.NOTHING_TO_REPLAY])
        self.assertEqual(self.app.state_name, "idle")

    def test_a_new_brief_replaces_what_a_replay_says(self):
        other = (
            "The venue put its rate up in March and the increase is not "
            "sustainable past the summer. We are late filing the annual return "
            "and the deadline has already passed once. The treasurer is away "
            "until the end of the month, which leaves nobody able to sign the "
            "cheque. Attendance has held up well since the spring and the "
            "group has grown noticeably. Two people asked about transport, "
            "which we still cannot help with. We should decide about the venue "
            "before September or lose the slot entirely."
        )
        first = self._brief_and_drain(SUMMARY_FIXTURE)
        second = self._brief_and_drain(other)
        self.assertNotEqual(first, second, "the two fixtures brief the same")

        self.assertEqual(self._replay_and_drain(), second,
                         "the replay said the older read")

    def test_a_replay_writes_no_new_score_row(self):
        """Replay is playback, not a read. The scorer is never asked, so the
        tuning log must not gain a row that says it was."""
        self._brief_and_drain(SUMMARY_FIXTURE)
        rows_before = self._log_rows()
        before = [r for r in rows_before if r.get("event") == "summary"]
        self.assertTrue(before, "the brief itself logged nothing to compare against")
        # A delta, not a count: the whole module shares one scratch log, so
        # every sibling test's replay is already sitting in this file.
        replays_before = len([r for r in rows_before if r.get("event") == "replay"])

        self._replay_and_drain()

        rows = self._log_rows()
        self.assertEqual([r for r in rows if r.get("event") == "summary"], before,
                         "the replay wrote a summary score row")
        replays = [r for r in rows if r.get("event") == "replay"]
        self.assertEqual(len(replays) - replays_before, 1,
                         "the replay wrote no lightweight event, or more than one")
        self.assertEqual(replays[0]["mode"], "brief")
        self.assertEqual(replays[0]["rate_now"], int(self.app.prefs["rate"]))

    # ---------------------------------------------- training capture (opt-in)

    def _corpus_rows(self):
        return [json.loads(line) for line
                in self.app.corpus_path.read_text("utf-8").splitlines()
                if line.strip()]

    def test_reading_alone_never_writes_a_training_file(self):
        """Capture is per document and opt-in, so an ordinary read must leave
        nothing on disk -- including a file written relative to wherever the
        process happens to be running, which is how one would reach the repo."""
        self.assertEqual(Path.cwd().name, "app",
                         "this only proves what it claims when run from app/")
        beside_the_source = Path("training") / "corpus.jsonl"
        self.assertFalse(beside_the_source.exists(), "a corpus was there already")

        self._brief_and_drain(SUMMARY_FIXTURE)

        self.assertFalse(self.app.corpus_path.exists(),
                         "an ordinary read wrote the training corpus")
        self.assertFalse(beside_the_source.exists(),
                         "a read leaked a corpus into the source tree")

    def test_saving_writes_one_well_formed_record(self):
        expected = reading.plan(SUMMARY_FIXTURE, summary=True, source="hotkey",
                                summarizer=self._fresh_summarizer("hotkey"))
        self.assertTrue(expected.summarized, "the fixture stopped being summarized")

        self._brief_and_drain(SUMMARY_FIXTURE)
        self.app.save_last_for_training()

        rows = self._corpus_rows()
        self.assertEqual(len(rows), 1, "a save wrote something other than one record")
        row = rows[0]
        self.assertEqual(row["event"], "corpus")
        self.assertEqual(row["schema"], training.SCHEMA)
        self.assertEqual(row["mode"], "brief")
        self.assertIsNone(row["rating"], "a fresh record arrived already rated")
        self.assertTrue(row["id"], "the record has no id for a rating to name")
        self.assertEqual(row["n_sentences"], len(row["sentences"]))
        self.assertEqual(row["selected"], list(expected.indices))
        # The indices are the whole point: they have to pick out the sentences
        # the brief actually spoke, or the example teaches the wrong lesson.
        self.assertEqual([row["sentences"][i] for i in row["selected"]],
                         expected.sentences)
        self.assertEqual(len(row["rules_sha256"]), 64)
        self.assertEqual(row["rules_version"],
                         self.app.summarizer.effective_rules["version"])
        self.assertEqual(self.app.training_count, 1)

    def test_a_rating_is_appended_rather_than_edited_in(self):
        """Rewriting a line in place is how a corpus gets truncated by a crash
        halfway through the write."""
        self._brief_and_drain(SUMMARY_FIXTURE)
        self.app.save_last_for_training()
        self.app.rate_last_save("good")

        rows = self._corpus_rows()
        self.assertEqual(len(rows), 2, "the rating did not arrive as its own line")
        self.assertIsNone(rows[0]["rating"], "the saved record was edited in place")
        self.assertEqual(rows[1]["event"], "rating")
        self.assertEqual(rows[1]["rating"], "good")
        self.assertEqual(rows[1]["id"], rows[0]["id"], "the rating names no record")
        # Rating lines are not examples.
        self.assertEqual(training.count(self.app.corpus_path), 1)

    def test_purge_removes_the_corpus(self):
        self._brief_and_drain(SUMMARY_FIXTURE)
        self.app.save_last_for_training()
        self.assertTrue(self.app.corpus_path.exists())

        self.app._confirm_purge = lambda records: True
        self.app.purge_training_corpus()

        self.assertFalse(self.app.corpus_path.exists(), "purge left the file behind")
        self.assertEqual(self.app.training_count, 0)

    def test_purge_deletes_nothing_without_a_yes(self):
        self._brief_and_drain(SUMMARY_FIXTURE)
        self.app.save_last_for_training()

        self.app._confirm_purge = lambda records: False
        self.app.purge_training_corpus()

        self.assertTrue(self.app.corpus_path.exists(),
                        "purge deleted the corpus without a confirmation")

    def test_the_save_item_is_disabled_until_a_brief_has_played(self):
        self.assertTrue(self._menu_state(tray.CMD_TRAIN_SAVE) & tray.MF_GRAYED,
                        "save was offered with nothing read yet")
        self._brief_and_drain(SUMMARY_FIXTURE)
        self.app._push_snapshot()
        self.assertFalse(self._menu_state(tray.CMD_TRAIN_SAVE) & tray.MF_GRAYED,
                         "save stayed disabled after a brief")

    def test_a_bypassed_brief_leaves_nothing_to_save(self):
        """The second disabled case. A pass-through chose nothing, so there are
        no indices to record and the example would be structurally empty."""
        short = "The build failed. Nobody knows why yet. We are blocked."
        uttered = self._brief_and_drain(short)
        self.assertFalse(uttered[0].startswith(reading.BRIEF_CUE),
                         "the fixture stopped being a bypass")

        self.assertIsNone(self.app.last_training)
        self.app._push_snapshot()
        self.assertTrue(self._menu_state(tray.CMD_TRAIN_SAVE) & tray.MF_GRAYED,
                        "save was offered for a brief that chose nothing")
        self.app.save_last_for_training()
        self.assertFalse(self.app.corpus_path.exists(),
                         "a bypassed brief was saved anyway")

    def test_the_suite_never_writes_the_real_settings_file(self):
        """A test run must not be able to leave the installed reader muted."""
        self.assertNotEqual(settings.SETTINGS_PATH, _REAL_SETTINGS)
        self.app.set_volume(3)
        self.app.update()
        self.assertFalse(
            _REAL_SETTINGS.exists()
            and json.loads(_REAL_SETTINGS.read_text("utf-8")).get("volume") == 3,
            "the suite wrote the user's real settings file",
        )

    def test_volume_control_changes_the_setting(self):
        self.app.set_volume(35)
        self.assertEqual(self.app.prefs["volume"], 35)
        self.assertIn("35", self.app.volume_label.cget("text"))

    def test_speed_control_changes_the_setting(self):
        self.app.set_rate(-4)
        self.assertEqual(self.app.prefs["rate"], -4)
        self.assertIn("slow", self.app.speed_label.cget("text"))

    def test_voice_control_changes_the_setting(self):
        voices = list(self.app.voice_box.cget("values"))
        self.assertTrue(voices, "no voices available")
        self.app.set_voice(voices[-1])
        self.assertEqual(self.app.prefs["voice"], voices[-1])

    def test_scale_floats_do_not_break_the_handlers(self):
        self.app.volume_var.set(43.7)
        self.app._on_volume_change()
        self.assertEqual(self.app.prefs["volume"], 44)
        self.app.rate_var.set(-2.4)
        self.app._on_rate_change()
        self.assertEqual(self.app.prefs["rate"], -2)

    def test_settings_persist_to_the_shared_file(self):
        import settings

        self.app.set_volume(58)
        self.app.set_rate(2)
        self.assertEqual(settings.load()["volume"], 58)
        self.assertEqual(settings.load()["rate"], 2)

    # ------------------------------------------------------------ tray menu

    def test_tray_snapshot_tracks_the_app(self):
        self.app.set_volume(70)
        self.app.set_rate(-4)
        snap = self.app.tray.snapshot()
        self.assertEqual(snap["volume"], 70)
        self.assertEqual(snap["rate"], -4)
        self.assertEqual(snap["voice"], self.app.voice_var.get())
        self.assertEqual(snap["state"], "idle")
        self.assertEqual(snap["voices"], list(self.app.voice_box.cget("values")))

    def test_tray_menu_sets_the_volume(self):
        for index, (value, _label) in enumerate(tray.VOLUME_PRESETS):
            self.app._handle_menu(tray.CMD_VOLUME_BASE + index)
            self.assertEqual(self.app.prefs["volume"], value)

    def test_tray_menu_sets_the_speed(self):
        for index, (value, _label) in enumerate(tray.RATE_PRESETS):
            self.app._handle_menu(tray.CMD_RATE_BASE + index)
            self.assertEqual(self.app.prefs["rate"], value)

    def test_tray_menu_sets_the_voice(self):
        voices = list(self.app.voice_box.cget("values"))
        for index, name in enumerate(voices):
            self.app._handle_menu(tray.CMD_VOICE_BASE + index)
            self.assertEqual(self.app.prefs["voice"], name)

    def test_tray_menu_out_of_range_ids_are_ignored(self):
        before = dict(self.app.prefs)
        self.app._handle_menu(tray.CMD_VOICE_BASE + 400)
        self.app._handle_menu(tray.CMD_RATE_BASE + 400)
        self.app._handle_menu(tray.CMD_VOLUME_BASE + 400)
        self.assertEqual(self.app.prefs, before)

    def test_tray_menu_stops_reading(self):
        self.app.clipboard_clear()
        self.app.clipboard_append("Something long enough to still be playing.")
        self.app.set_rate(-2)
        self.app.update()
        self.app._handle_menu(tray.CMD_READ_CLIPBOARD)
        pump(self.app, 0.6)
        self.assertEqual(self.app.state_name, "speaking")

        self.app._handle_menu(tray.CMD_STOP)
        self.assertEqual(self.app.state_name, "idle")

    def test_tray_menu_pauses_and_resumes(self):
        self.app.clipboard_clear()
        self.app.clipboard_append("One two three four five six seven eight nine ten.")
        self.app.set_rate(-2)
        self.app.update()
        self.app._handle_menu(tray.CMD_READ_CLIPBOARD)
        pump(self.app, 0.6)

        self.app._handle_menu(tray.CMD_PAUSE)
        self.assertEqual(self.app.state_name, "paused")
        self.app._handle_menu(tray.CMD_PAUSE)
        self.assertEqual(self.app.state_name, "speaking")
        self.app.stop()

    def test_tray_show_command_restores_the_window(self):
        self.app.hide_to_tray()
        self.app.update()
        self.assertEqual(self.app.state(), "withdrawn")
        self.app._handle_menu(tray.CMD_SHOW)
        self.app.update()
        self.assertEqual(self.app.state(), "normal")

    def test_events_from_the_tray_thread_are_dispatched(self):
        self.app.events.put(("menu", tray.CMD_VOLUME_BASE + 2))  # 50%
        pump(self.app, 1.0, lambda: self.app.prefs["volume"] == 50)
        self.assertEqual(self.app.prefs["volume"], 50)

    def test_menu_ids_do_not_collide(self):
        fixed = {
            tray.CMD_SHOW, tray.CMD_READ_CLIPBOARD, tray.CMD_READ_SELECTION,
            tray.CMD_PAUSE, tray.CMD_STOP, tray.CMD_QUIT,
            tray.CMD_AUTO_READ, tray.CMD_NEXT,
        }
        self.assertEqual(len(fixed), 8)
        self.assertTrue(max(fixed) < tray.CMD_VOICE_BASE)
        self.assertTrue(tray.CMD_VOICE_BASE + 500 <= tray.CMD_RATE_BASE)
        self.assertTrue(tray.CMD_RATE_BASE + 500 <= tray.CMD_VOLUME_BASE)

    # ------------------------------------------------------------- auto-read

    def test_auto_read_speaks_newly_copied_text(self):
        self.assertTrue(
            self.app.tray.clipboard_listener_ok, "no clipboard listener registered"
        )
        self.app.prefs["auto_read_clipboard"] = True
        self._clipboard("Something freshly copied.")
        self._update_now()

        self.assertTrue(
            pump(self.app, 3, lambda: self.app.state_name == "speaking"),
            "auto-read never started",
        )
        self.assertEqual(self.app.pieces, ["Something freshly copied."])
        self.app.stop()

    def test_auto_read_ignores_an_identical_repeat(self):
        self.app.prefs["auto_read_clipboard"] = True
        self._clipboard("Copied once, then copied again.")
        self._update_now()
        self.assertTrue(pump(self.app, 3, lambda: self.app.state_name == "speaking"))
        self.app.stop()

        self._clipboard("Copied once, then copied again.")
        self._update_now()
        pump(self.app, 1.0)
        self.assertEqual(self.app.state_name, "idle", "the repeat was read again")

    def test_auto_read_ignores_updates_without_text(self):
        self.app.prefs["auto_read_clipboard"] = True
        self._clipboard(text=None, extra=[(CF_BINARY_JUNK, 1)])
        self.assertFalse(global_reader.clipboard_has_text())
        self._update_now()

        pump(self.app, 1.0)
        self.assertEqual(self.app.state_name, "idle")

    def test_auto_read_never_touches_content_marked_private(self):
        secret = "correct horse battery staple"
        self.app.prefs["auto_read_clipboard"] = True
        spoken = []
        self.app.engine.speak = spoken.append

        self._clipboard(secret, extra=[(global_reader.CF_EXCLUDE_MONITOR, 1)])
        self.assertTrue(global_reader.clipboard_is_private())
        self._update_now()
        pump(self.app, 1.0)

        # CanIncludeInClipboardHistory = 0 is the other way apps say the same.
        self._clipboard(secret, extra=[(global_reader.CF_CLIPBOARD_HISTORY, 0)])
        self.assertTrue(global_reader.clipboard_is_private())
        self._update_now()
        pump(self.app, 1.0)

        self.assertEqual(spoken, [], "a password reached the speech engine")
        self.assertEqual(self.app.state_name, "idle")
        self.assertIsNone(self.app._last_auto_read)
        self.assertNotIn(secret, self.app.status_var.get())

    def test_auto_read_ignores_our_own_copy_and_restore(self):
        self.app.prefs["auto_read_clipboard"] = True

        self.app._begin_own_clipboard()
        self._clipboard("What our synthetic Ctrl+C put there.")
        self._update_now()
        pump(self.app, 0.6)
        self.assertEqual(self.app.state_name, "idle", "read our own copy")

        self._clipboard("What the user had copied before.")
        seq = tray.clipboard_sequence()
        self.app._end_own_clipboard()
        self.app._on_clipboard_update(seq)
        pump(self.app, 0.6)
        self.assertEqual(self.app.state_name, "idle", "read our own restore")

        # ...and the very next copy, outside the window, is fair game again.
        self._clipboard("A copy the user actually made.")
        self._update_now()
        self.assertTrue(pump(self.app, 3, lambda: self.app.state_name == "speaking"))
        self.app.stop()

    def test_a_burst_of_updates_is_read_once(self):
        self.app.prefs["auto_read_clipboard"] = True
        spoken = self._record_spoken()

        started = time.monotonic()
        for text in ("Burst one.", "Burst two.", "Burst three."):
            set_clipboard(self.app.winfo_id(), text)
            self._update_now()
        self.assertLess(
            time.monotonic() - started,
            global_reader.AUTO_READ_DEBOUNCE_MS / 1000,
            "the burst took longer than the debounce; test is inconclusive",
        )

        self.assertTrue(pump(self.app, 3, lambda: len(spoken) == 1))
        pump(self.app, 0.5)
        self.assertEqual(spoken, ["Burst three."])
        self.app.stop()

    def test_auto_read_caps_long_text_and_says_there_is_more(self):
        self.app.prefs["auto_read_clipboard"] = True
        self.app.prefs["auto_read_max_chars"] = 40
        spoken = self._record_spoken()

        self._clipboard("plenty of words to go around " * 20)
        self._update_now()
        self.assertTrue(pump(self.app, 3, lambda: bool(spoken)))

        self.assertTrue(spoken[0].startswith("plenty of words"))
        self.assertTrue(spoken[0].endswith(global_reader.AUTO_READ_TAIL))
        self.assertLessEqual(len(spoken[0]), 40 + len(global_reader.AUTO_READ_TAIL) + 1)
        self.app.stop()

    def test_auto_read_toggle_persists_and_both_routes_flip_it(self):
        self.app.prefs["auto_read_clipboard"] = False

        self.app._handle_hotkey(global_reader.HOTKEY_AUTO_READ)
        self.assertTrue(self.app.prefs["auto_read_clipboard"])
        self.assertTrue(settings.load()["auto_read_clipboard"])
        self.assertTrue(self.app.tray.snapshot()["auto_read"])
        self.assertIn("Auto-read: on", self.app.tray.tooltip_text())

        self.app._handle_menu(tray.CMD_AUTO_READ)
        self.assertFalse(self.app.prefs["auto_read_clipboard"])
        self.assertFalse(settings.load()["auto_read_clipboard"])
        self.assertFalse(self.app.tray.snapshot()["auto_read"])
        self.assertIn("Auto-read: off", self.app.tray.tooltip_text())

    # ----------------------------------------------------------- the queue

    def test_copies_are_read_in_the_order_they_were_made(self):
        self.app.prefs["auto_read_clipboard"] = True
        self.app.set_rate(6)
        spoken = self._record_spoken()

        for text in ("Queued first.", "Queued second.", "Queued third."):
            self._clipboard(text)
            self._update_now()
            pump(self.app, 0.3)

        self.assertTrue(
            pump(self.app, 45, lambda: len(spoken) == 3 and self.app.state_name == "idle"),
            f"the queue never drained: {spoken}",
        )
        self.assertEqual(spoken, ["Queued first.", "Queued second.", "Queued third."])

    def test_stop_empties_the_whole_queue(self):
        self.app.set_rate(-2)
        self.app.speak("The item that happens to be playing.", "clipboard")
        self.app.toggle_pause()  # hold it so the queue cannot drain under us

        self.app._enqueue_auto_read("Waiting one.")
        self.app._enqueue_auto_read("Waiting two.")
        self.assertEqual(len(self.app.auto_queue), 2)

        self.app._handle_hotkey(global_reader.HOTKEY_STOP)
        self.assertEqual(self.app.auto_queue, [])
        self.assertEqual(self.app.state_name, "idle")

    def test_skip_to_next_starts_the_next_queued_item(self):
        self.app.set_rate(-2)
        self.app.speak("The item we are about to skip past.", "clipboard")
        self.app._enqueue_auto_read("The item that comes after it.")
        self.assertEqual(len(self.app.auto_queue), 1)

        self.app._handle_hotkey(global_reader.HOTKEY_NEXT)
        self.assertEqual(self.app.state_name, "speaking")
        self.assertEqual(self.app.pieces, ["The item that comes after it."])
        self.assertEqual(self.app.auto_queue, [])

        # Nothing left to move on to, so the next press just stops.
        self.app._handle_hotkey(global_reader.HOTKEY_NEXT)
        self.assertEqual(self.app.state_name, "idle")

    def test_pause_holds_the_queue_and_resumes_the_same_item(self):
        self.app.set_rate(-4)
        self.app.speak("A deliberately unhurried sentence, to leave time.", "clipboard")
        self.app._enqueue_auto_read("The one that must wait its turn.")
        playing = list(self.app.pieces)

        self.app._handle_hotkey(global_reader.HOTKEY_PAUSE)
        self.assertEqual(self.app.state_name, "paused")
        pump(self.app, 1.5)
        self.assertEqual(self.app.auto_queue, ["The one that must wait its turn."])
        self.assertEqual(self.app.pieces, playing)

        self.app._handle_hotkey(global_reader.HOTKEY_PAUSE)
        self.assertEqual(self.app.state_name, "speaking")
        self.assertEqual(self.app.pieces, playing, "resume started something else")
        self.assertEqual(len(self.app.auto_queue), 1)
        self.app.stop()

    def test_turning_auto_read_off_still_finishes_the_queue(self):
        self.app.prefs["auto_read_clipboard"] = True
        self.app.set_rate(6)
        spoken = self._record_spoken()

        self.app.speak("Already playing.", "clipboard")
        self.app._enqueue_auto_read("Already queued and still owed.")

        self.app._handle_hotkey(global_reader.HOTKEY_AUTO_READ)
        self.assertFalse(self.app.prefs["auto_read_clipboard"])

        self._clipboard("Copied after the switch went off.")
        self._update_now()
        pump(self.app, 0.6)
        self.assertNotIn("Copied after the switch went off.", self.app.auto_queue)

        self.assertTrue(
            pump(self.app, 45, lambda: self.app.state_name == "idle"),
            "the queue never drained",
        )
        self.assertEqual(
            spoken, ["Already playing.", "Already queued and still owed."]
        )

    def test_the_queue_drops_the_oldest_unread_when_it_overflows(self):
        self.app.set_rate(-2)
        self.app.speak("The item playing while the queue fills up.", "clipboard")
        self.app.toggle_pause()

        for n in range(1, global_reader.AUTO_READ_QUEUE_MAX + 2):
            self.app._enqueue_auto_read(f"Item {n}.")

        self.assertEqual(len(self.app.auto_queue), global_reader.AUTO_READ_QUEUE_MAX)
        self.assertNotIn("Item 1.", self.app.auto_queue)
        self.assertEqual(self.app.auto_queue[0], "Item 2.")
        self.assertEqual(self.app.auto_queue[-1], "Item 21.")
        self.assertTrue(self.app.queue_dropped)
        self.assertIn("oldest dropped", self.app.tray.tooltip_text())
        self.app.stop()


    # ---------------------------------------------------------- adaptive pace

    PACE_TEXT = (
        "The committee met on Tuesday and agreed on the plan. The p-value was "
        "0.05, so the ANOVA result held; heteroscedasticity was not an issue.\n\n"
        "Everyone went home early after that."
    )

    def _record_protocol(self):
        """Every SPEAK, SSML and RATE line the speech server is sent, verbatim.
        Below engine.speak on purpose: the claim is about bytes on the pipe."""
        lines = []
        original = self.app.engine._send

        def recording(*fields):
            if fields and fields[0] in ("SPEAK", "SSML", "RATE"):
                lines.append("|".join(fields))
            original(*fields)

        self.app.engine._send = recording
        return lines

    @staticmethod
    def _heard(line):
        """What a protocol line says out loud: the text, or the SSML stripped."""
        kind, _bar, payload = line.partition("|")
        text = base64.b64decode(payload).decode("utf-8")
        return html.unescape(re.sub(r"<[^>]+>", "", text)) if kind == "SSML" else text

    def _adaptive(self, on):
        section = copy.deepcopy(settings.ADAPTIVE_PACE_DEFAULTS)
        section["enabled"] = on
        self.app.prefs["adaptive_pace"] = section

    def test_adaptive_off_hands_the_engine_byte_identical_input(self):
        """Toggle off is today, byte for byte: one SPEAK per piece, carrying
        exactly the piece, and no SSML and no rate change on the way."""
        self._adaptive(False)
        expected = ["SPEAK|" + base64.b64encode(p.encode("utf-8")).decode("ascii")
                    for p in reading.plan(self.PACE_TEXT, summary=False).sentences]
        lines = self._record_protocol()
        self.app.speak(self.PACE_TEXT, "clipboard")
        pump(self.app, 45, lambda: self.app.state_name == "idle")
        self.assertEqual(self.app.state_name, "idle")
        self.assertEqual(lines, expected)
        self.assertIsNone(self.app.pacer)

    def test_adaptive_on_paces_every_chunk_but_the_first(self):
        self._adaptive(True)
        pieces = reading.plan(self.PACE_TEXT, summary=False).sentences
        lines = self._record_protocol()
        self.app.speak(self.PACE_TEXT, "clipboard")
        pump(self.app, 60, lambda: self.app.state_name == "idle")
        self.assertEqual(self.app.state_name, "idle")
        self.assertEqual([line.split("|")[0] for line in lines],
                         ["SPEAK"] + ["SSML"] * (len(pieces) - 1))
        self.assertEqual([self._heard(line) for line in lines], pieces)
        # The last piece sits after a blank line: a paragraph pause first.
        last = base64.b64decode(lines[-1].split("|")[1]).decode("utf-8")
        self.assertTrue(last.startswith("<break"), last)

    def test_a_brief_with_adaptive_on_picks_the_same_sentences(self):
        """Addendum 7: pace applies to what a brief says; what a brief picks
        is the scorer's business and does not move."""
        plan = reading.plan(SUMMARY_FIXTURE, summary=True, source="hotkey",
                            summarizer=self._fresh_summarizer("hotkey"))
        self.assertTrue(plan.summarized)

        self._adaptive(True)
        lines = self._record_protocol()
        uttered = self._brief_and_drain(SUMMARY_FIXTURE)
        self.assertEqual(self.app.last_spoken["pieces"], plan.sentences)
        self.assertEqual(self.app.last_training["selected"], list(plan.indices))
        speech = [line for line in lines if not line.startswith("RATE")]
        self.assertEqual(speech[0].split("|")[0], "SPEAK")
        self.assertTrue(all(line.startswith("SSML|") for line in speech[1:]))
        expected = list(plan.sentences)
        expected[0] = f"{reading.BRIEF_CUE} {expected[0]}"
        expected[-1] = f"{expected[-1]} " + reading.BRIEF_END.format(
            kept=plan.n_output, total=plan.n_input)
        self.assertEqual([self._heard(line) for line in speech], expected)
        # Only the first goes through engine.speak(); the rest are SSML.
        self.assertEqual(uttered, expected[:1])

    def test_a_replay_of_a_paced_read_says_the_same_words(self):
        self._adaptive(True)
        lines = self._record_protocol()
        self.app.speak(self.PACE_TEXT, "clipboard")
        pump(self.app, 60, lambda: self.app.state_name == "idle")
        first = [self._heard(line) for line in lines if not line.startswith("RATE")]
        mark = len(lines)
        self.app.replay_last()
        pump(self.app, 60, lambda: self.app.state_name == "idle")
        again = [self._heard(line) for line in lines[mark:] if not line.startswith("RATE")]
        self.assertEqual(again, first)

    def test_a_replay_follows_the_toggle_as_it_is_now(self):
        """Replay plays at the current voice and speed, and pace is part of
        speed: a flat read replays paced once the toggle is on, and a paced
        read replays flat once it is off."""
        self._adaptive(False)
        lines = self._record_protocol()
        self.app.speak(self.PACE_TEXT, "clipboard")
        pump(self.app, 60, lambda: self.app.state_name == "idle")
        flat = [line for line in lines if not line.startswith("RATE")]
        self.assertTrue(all(line.startswith("SPEAK|") for line in flat))

        self._adaptive(True)
        mark = len(lines)
        self.app.replay_last()
        pump(self.app, 60, lambda: self.app.state_name == "idle")
        paced = [line for line in lines[mark:] if not line.startswith("RATE")]
        self.assertEqual([line.split("|")[0] for line in paced],
                         ["SPEAK"] + ["SSML"] * (len(paced) - 1))
        self.assertEqual([self._heard(line) for line in paced],
                         [self._heard(line) for line in flat])
        # The paragraph break was remembered from the original read.
        last = base64.b64decode(paced[-1].split("|")[1]).decode("utf-8")
        self.assertTrue(last.startswith("<break"), last)

        self._adaptive(False)
        mark = len(lines)
        self.app.replay_last()
        pump(self.app, 60, lambda: self.app.state_name == "idle")
        self.assertEqual([line for line in lines[mark:] if not line.startswith("RATE")], flat,
                         "a replay with the toggle off was not the flat read, byte for byte")

    def test_a_paced_replay_steps_from_the_speed_set_now(self):
        self._adaptive(True)
        self.app.set_rate(3)
        self.app.speak(self.PACE_TEXT, "clipboard")
        pump(self.app, 60, lambda: self.app.state_name == "idle")

        self.app.set_rate(6)
        lines = self._record_protocol()
        self.app.replay_last()
        pump(self.app, 60, lambda: self.app.state_name == "idle")
        cfg = self.app.prefs["adaptive_pace"]
        ssml = [line for line in lines if line.startswith("SSML|")]
        self.assertTrue(ssml)
        for i, line in enumerate(ssml, start=1):
            body = base64.b64decode(line.split("|")[1]).decode("utf-8")
            step = pacing.choose_step(self.app.pacer.scores[i].multiplier, 6,
                                      cfg["min_multiplier"], cfg["max_multiplier"])
            self.assertEqual(self.app.pacer.steps[i], step)
            if step:
                self.assertIn(pacing.prosody_open(step), body)
            breaks = re.findall(r"<break time='(\d+)ms'/>", body)
            pace = self.app.pacer.scores[i]
            wanted = ([pace.pause_before_ms] if pace.pause_before_ms else []) +                 [ms for _at, ms in pace.breaks]
            self.assertEqual([int(b) for b in breaks],
                             [pacing._request_ms(ms, 6 + step) for ms in wanted])

    def test_adaptive_pace_toggles_from_the_tray_and_persists(self):
        balloons = []
        self.app.tray.notify = (
            lambda title, message, warning=False: balloons.append(message)
        )
        self._adaptive(False)
        rate = self.app.prefs["rate"]
        self.assertNotEqual(self._menu_state(tray.CMD_ADAPTIVE), MENU_ITEM_MISSING)

        self.app._handle_menu(tray.CMD_ADAPTIVE)
        self.assertTrue(self.app.prefs["adaptive_pace"]["enabled"])
        self.assertTrue(settings.load()["adaptive_pace"]["enabled"])
        self.assertTrue(self.app.tray.snapshot()["adaptive_pace"])
        self.assertTrue(self._menu_state(tray.CMD_ADAPTIVE) & tray.MF_CHECKED)

        self.app._handle_menu(tray.CMD_ADAPTIVE)
        self.assertFalse(settings.load()["adaptive_pace"]["enabled"])
        self.assertFalse(self._menu_state(tray.CMD_ADAPTIVE) & tray.MF_CHECKED)
        self.assertEqual(balloons, ["Adaptive pace on", "Adaptive pace off"])
        # The speed setting is the anchor and is never what the toggle moves.
        self.assertEqual(self.app.prefs["rate"], rate)
        self.assertEqual(settings.load()["adaptive_pace"]["weights"],
                         settings.ADAPTIVE_PACE_DEFAULTS["weights"])

    def test_skip_to_next_logs_the_chunk_without_its_text(self):
        self._adaptive(True)
        log = self.app.summarizer.log_path
        before = len(log.read_text("utf-8").splitlines()) if log.exists() else 0
        self.app.speak(self.PACE_TEXT, "clipboard")
        self.app.pacer.join(5)
        self.app.skip_to_next()
        pump(self.app, 5, lambda: self.app.state_name == "idle")
        rows = [json.loads(line) for line in log.read_text("utf-8").splitlines()[before:]]
        events = {row["event"]: row for row in rows}
        feedback = events["pace_feedback"]
        self.assertEqual(feedback["action"], "next_queued")
        self.assertEqual(feedback["source"], "hotkey")
        self.assertIn(feedback["rarity_bucket"], ("none", "low", "high"))
        self.assertIn(feedback["length_bucket"], ("short", "medium", "long"))
        self.assertIsInstance(feedback["has_numbers"], bool)
        self.assertIsInstance(feedback["multiplier"], float)
        self.assertIn("pace_read", events)
        raw = log.read_text("utf-8")
        for word in ("committee", "heteroscedasticity", "Tuesday", "ANOVA"):
            self.assertNotIn(word, raw)

    # ------------------------------------------------- clipboard restore, whole

    def _write_formats(self, formats):
        """Put raw (format, bytes) pairs on the clipboard, nothing else."""
        hwnd = self.app.winfo_id()
        for _attempt in range(20):
            if user32.OpenClipboard(hwnd):
                break
            time.sleep(0.05)
        else:
            raise RuntimeError("another process is holding the clipboard open")
        try:
            user32.EmptyClipboard()
            for fmt, data in formats:
                user32.SetClipboardData(fmt, _moveable(data))
        finally:
            user32.CloseClipboard()
        self.app.update()

    def _capture_with(self, selection):
        """Ctrl+Alt+R end to end, with the copy the focused app would make
        stood in for: no real Ctrl+C is ever sent to a real window."""
        def fake_copy():
            if selection is not None:
                self._write_formats([(global_reader.CF_UNICODETEXT,
                                      selection.encode("utf-16-le") + bytes(2))])

        real = global_reader.send_copy
        global_reader.send_copy = fake_copy
        try:
            self.app._capture_selection()
            pump(self.app, 5, lambda: self.app._restore_job is None
                 and self.app._saved_formats is None
                 and self.app._own_clip_to is not None)
        finally:
            global_reader.send_copy = real
        self.app.stop()
        self.app.update()

    def _rich_clipboard(self):
        html_format = user32.RegisterClipboardFormatW("HTML Format")
        private = user32.RegisterClipboardFormatW("ReadAloud.Test.Opaque")
        CF_DIB = 8
        header = (40).to_bytes(4, "little") + (1).to_bytes(4, "little", signed=True) * 2 \
            + (1).to_bytes(2, "little") + (32).to_bytes(2, "little") + bytes(24)
        return [
            (global_reader.CF_UNICODETEXT, "rich text".encode("utf-16-le") + bytes(2)),
            (html_format, b"Version:0.9\r\n<b>rich</b> text\x00"),
            (CF_DIB, header + b"\x10\x20\x30\xff"),
            (private, bytes(range(256))),
        ]

    def _formats_by_id(self, snapshot):
        return {fmt: data for fmt, data in snapshot}

    def test_a_capture_puts_back_every_format_not_just_the_text(self):
        """An image, the HTML behind rich text, and an app's private format
        all come back after Ctrl+Alt+R, byte for byte."""
        original = self._rich_clipboard()
        self._write_formats(original)
        before = self._formats_by_id(global_reader.snapshot_clipboard(self.app.winfo_id()))
        for fmt, data in original:
            self.assertEqual(before[fmt][:len(data)], data)

        self._capture_with("The selected sentence to read.")

        after = self._formats_by_id(global_reader.snapshot_clipboard(self.app.winfo_id()))
        for fmt, data in original:
            self.assertIn(fmt, after, f"format {fmt} was not restored")
            self.assertEqual(after[fmt][:len(data)], data, f"format {fmt} came back changed")
        self.assertEqual(self.app._read_clipboard(), "rich text")

    def test_a_capture_with_nothing_selected_restores_too(self):
        original = self._rich_clipboard()
        self._write_formats(original)
        self._capture_with(None)
        after = self._formats_by_id(global_reader.snapshot_clipboard(self.app.winfo_id()))
        for fmt, data in original:
            self.assertEqual(after.get(fmt, b"")[:len(data)], data)

    def test_an_empty_clipboard_is_empty_again_after_a_capture(self):
        """It used to keep the copied selection, which the user never put there."""
        self._write_formats([])
        self._capture_with("A selection that must not stay behind.")
        self.assertEqual(global_reader.snapshot_clipboard(self.app.winfo_id()), [])
        self.assertFalse(global_reader.clipboard_has_text())

    def test_reading_the_clipboard_never_changes_it(self):
        """Ctrl+Alt+C only reads: nothing to restore, because nothing moves."""
        self._write_formats(self._rich_clipboard())
        seq = tray.clipboard_sequence()
        self.app._handle_hotkey(global_reader.HOTKEY_CLIPBOARD)
        self.app.update()
        self.assertEqual(self.app.state_name, "speaking")
        self.app.stop()
        self.assertEqual(tray.clipboard_sequence(), seq, "Ctrl+Alt+C wrote to the clipboard")


class SingleInstance(unittest.TestCase):
    """A second launch finds the first, says so, and leaves: no reader is
    built, so no hotkey is registered and the clipboard is never opened.
    Needs no app of its own, so it runs whether or not the tray is up."""

    def test_a_second_launch_builds_nothing_and_leaves(self):
        built, warned = [], []
        real = (global_reader.GlobalReader, global_reader.warn_already_running,
                global_reader.claim_single_instance)
        handle, _already = real[2]()
        try:
            global_reader.GlobalReader = lambda *a, **k: built.append(1)
            global_reader.warn_already_running = lambda: warned.append(1)
            seq = tray.clipboard_sequence()
            self.assertEqual(global_reader.main(), 0)
            self.assertEqual(tray.clipboard_sequence(), seq)
        finally:
            (global_reader.GlobalReader, global_reader.warn_already_running,
             global_reader.claim_single_instance) = real
            global_reader.release_single_instance(handle)
        self.assertEqual(built, [], "a second copy built the reader")
        self.assertEqual(warned, [1], "a second copy left without saying why")

    def test_a_real_second_process_says_so_and_touches_no_clipboard(self):
        handle, _already = global_reader.claim_single_instance()
        try:
            seq = tray.clipboard_sequence()
            second = subprocess.run(
                [sys.executable, str(Path(global_reader.__file__).resolve())],
                capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(tray.clipboard_sequence(), seq,
                             "the second copy wrote to the clipboard")
        finally:
            global_reader.release_single_instance(handle)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("already running", second.stdout.lower())


class AutoReadDefault(unittest.TestCase):
    """Auto-read reads everything you copy. Off unless you turn it on."""

    def setUp(self):
        self._real = settings.SETTINGS_PATH
        settings.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"

    def tearDown(self):
        settings.SETTINGS_PATH = self._real

    def test_off_in_code_and_in_a_fresh_file(self):
        self.assertFalse(settings.DEFAULTS["auto_read_clipboard"])
        self.assertFalse(settings.load()["auto_read_clipboard"])   # no file yet
        settings.save(settings.load())
        self.assertFalse(json.loads(settings.SETTINGS_PATH.read_text("utf-8"))
                         ["auto_read_clipboard"])

    def test_only_the_toggle_ever_turns_it_on(self):
        """Every place the reader assigns the setting, found in the source."""
        source = Path(global_reader.__file__).read_text("utf-8")
        writes = re.findall(r'self\.prefs\["auto_read_clipboard"\]\s*=\s*(.+)', source)
        self.assertEqual(writes, ["on"], writes)
        toggle = source[source.index("def toggle_auto_read"):]
        toggle = toggle[:toggle.index("\n    def ", 10)]
        self.assertIn('on = not self.prefs["auto_read_clipboard"]', toggle)


if __name__ == "__main__":
    unittest.main()
