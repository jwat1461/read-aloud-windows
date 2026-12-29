# Read Aloud + Watson

Windows app that reads text aloud, with a voice assistant called Watson.

## Layout

- `app/global_reader.py` - the running app (tray, hotkeys, reading)
- `app/voice_listener.py` - microphone and speech recognition (runs in `.venv`)
- `app/voice_control.py`, `voice_commands.py` - what was said, and what to do
- `app/claude_chat.py` - Claude through the `claude` command line
- `app/scrub.py` - hides private details from Claude, puts them back in replies
- `app/escalate.py`, `app/watcher.py` - a stuck local job may ask Claude (off by default); the watcher logs labels only
- `app/local_chat.py`, `local_model.py` - Ollama on 127.0.0.1
- `app/kokoro_server.py`, `speech_server.ps1` - AI and Windows voices
- `app/mcp_server.py` - tools for Claude Desktop

## Running and testing

- Start: `Read Aloud Anywhere.bat`. System Python 3.14 runs the app; `.venv`
  (3.12) holds the AI packages.
- Silent tests: `run_tests.ps1 -Quiet`. The `engine`, `app` and `global` suites
  make sound; `test_global_reader` takes about 8 minutes. Close the app first.

## Rules

- "Hey Watson, local ..." never reaches Claude.
- Everything sent to Claude goes through `ClaudeChat._send`, which scrubs it
  (`app/scrub.py`). No other path to Claude may exist. The placeholder map is
  never written or logged.
- Audio is never saved. What is said to Watson, and its answers, are.
- Do not commit or push unless asked.

## Current work

Conversation memory is built (`app/memory.py`, data in
`%USERPROFILE%\WatsonMemory`). Search and a memory tool for other agents are not
built; see `plan.md`.
