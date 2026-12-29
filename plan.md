# Watson memory: plan

Status: context saving is built (`app/memory.py`): Python, `llama3.1:8b`, data
in `%USERPROFILE%\WatsonMemory`, Claude still through the command line. Every
message is saved at once. **Not built:** search, a search tool for other agents,
and the 30 second timeout. Claude's command line still keeps its own plain-text
transcripts.

## Goal

Watson, and other agents, remember past conversations across sessions.

## Already built

| Piece | File | Today |
|---|---|---|
| Speech recognition | `app/voice_listener.py` | on this computer |
| Claude | `app/claude_chat.py` | through the Claude Code command line, not the API |
| Local model | `app/local_chat.py` | Ollama `llama3.1:8b`, keeps 6 turns in RAM |
| Routing and fallback | `app/voice_control.py` | local model if Claude is closed or errors |
| Read aloud | `app/global_reader.py` | |
| Other agents | `app/mcp_server.py` | speak and stop, for Claude Desktop |

Nothing is remembered after the app closes.

## Design

**A message** has a date and time, a session number, who said it (you, Claude,
local model), the text, and a private mark for "Hey Watson, local ...".

**In RAM:** the most recent 20 messages.

**Flush** when the buffer reaches 50 messages or 100 KB of text, whichever
comes first:

1. Append the raw messages to the archive (compressed with ZSTD, then
   encrypted).
2. The local model updates a short running summary in `memory.md`.
3. Run the `on_flush` callbacks other parts of the app have registered.

**Crash safety:** save the buffer on exit and every 2 minutes.

**Session start:** next session number; the summary and last 20 messages go
with the first request.

**Search** past chats by keyword, by voice ("Hey Watson, search for ...") and in
a window opened from the tray.

**Fallback:** if Claude fails or takes more than 30 seconds, ask the local model
(today the wait is 120 seconds).

**Project memory:** keep `CLAUDE.md` current.

## Choices

- **Private messages** are archived but never sent to Claude, and are left out
  of the summary, because the summary does go to Claude.
- **Encryption** uses your Windows sign-in (DPAPI): no password, opens only for
  your account. It covers the archive and the crash buffer. `memory.md` stays
  readable text, so anything in the summary is not protected.
- **Claude's own copy** (not changed): the command line saves every
  conversation as plain text under `%USERPROFILE%\.claude\projects`.
- **Retention:** keep everything until you delete it.
- **ZSTD** comes with Python 3.14 (`compression.zstd`), so nothing to install.

## Build order

Each step is tested before the next starts.

1. Messages, RAM window, buffer, session numbers, crash save.
2. Flush: compressed and encrypted archive, callbacks.
3. Running summary from the local model.
4. Load at session start for Claude and the local model; private filter;
   30 second fallback.
5. Search by voice and in a window.
6. Search tool for other agents in `mcp_server.py`.
