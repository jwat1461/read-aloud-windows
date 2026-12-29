# Read Aloud

Text-to-speech for Windows, in three places: a desktop app you paste into, a
Chrome extension that reads highlighted text on any page, and a background
listener that reads the selected text in **any** application.

Everything uses the speech engine already built into Windows. No API keys, no
accounts, no network calls, no pip installs. The one exception is the
[optional AI voices](#ai-voices-optional), which you install yourself, and
[talking to Claude](#voice-commands-optional), which sends what you say to Watson to Anthropic.

---

## What you get

| | What it does | How you start it |
|---|---|---|
| **Desktop app** | Paste text, press Read. Sentence-by-sentence highlighting, voice/speed/volume, save to WAV. | `Read Aloud.bat` |
| **Read Aloud Anywhere** | Tray icon + global hotkeys. Select text in Word, a PDF, Slack, anywhere — press `Ctrl+Alt+R`. | `Read Aloud Anywhere.bat` |
| **Chrome extension** | Highlight text on a page → right-click → **Read aloud**. Highlights each sentence as it reads. | Load `extension\` in Chrome |
| **Explorer menu** | Right-click a `.txt`/`.md`/`.sql`/… file → **Read aloud**. | `Add Right-Click Menu.bat` |

Double-click **`Add to Startup.bat`** to have the OS-wide reader running from
every login.

---

## Requirements

- Windows 10 or 11
- Python 3.10+ on `PATH` (tkinter ships with the standard installer)
- Google Chrome, for the extension
- Node.js, only if you want to run the chunker parity test

---

## 1. Desktop app

```powershell
.\"Read Aloud.bat"
# or
python app\tts_app.py
python app\tts_app.py notes.txt      # load a file and start reading
```

Paste into the big box and press **Read**. The sentence being spoken is
highlighted and scrolls into view.

**Select part of the text first and only that part is read.**

| Key | Action |
|---|---|
| `Ctrl+Enter` | Read (or resume) |
| `Ctrl+Space` | Pause / resume |
| `Esc` | Stop |
| `Ctrl+←` / `Ctrl+→` | Previous / next sentence |
| `Ctrl+Shift+V` | Paste from clipboard and start reading |
| `Ctrl+S` | Save the spoken audio as a WAV file |

Voice, speed (−10…+10) and volume sit along the bottom and are remembered
between runs in `%APPDATA%\ReadAloud\settings.json`. Changing the voice or speed
mid-sentence re-reads that sentence so you hear the change immediately.

---

## 2. Read Aloud Anywhere (the whole OS)

```powershell
.\"Read Aloud Anywhere.bat"
```

It puts a **W** icon in the notification area by the clock and stays out of the
way. From then on, in **any** application:

| Hotkey | Action |
|---|---|
| `Ctrl+Alt+R` | Read the selected text — **press again to stop** |
| `Ctrl+Alt+C` | Read whatever is on the clipboard |
| `Ctrl+Alt+A` | Auto-read the clipboard — on / off |
| `Ctrl+Alt+S` | Summary mode — on / off |
| `Ctrl+Alt+B` | Brief the selection **once**, without changing the mode |
| `Ctrl+Alt+F` | Read the full untrimmed source of the current item |
| `Ctrl+Alt+L` | Replay the last thing spoken, exactly as it was spoken |
| `Ctrl+Alt+N` | Skip to the next queued item |
| `Ctrl+Alt+P` | Pause / resume |
| `Ctrl+Alt+X` | Stop (also empties the auto-read queue) |

> `Ctrl+Alt+X` stops, not `Ctrl+Alt+S`. Summary mode took `S`; stop moved to
> `X` in the same change.

### Auto-read the clipboard

Press `Ctrl+Alt+A`, or tick **Auto-read clipboard** in the tray menu, and
anything that lands on the clipboard from then on is read without you pressing
anything else. Toggling says "on" or "off" out loud so you know it took, and the
switch is remembered in `settings.json` like everything else, so it survives a
restart. Copies queue in the order you made them: a new copy waits its turn
rather than cutting the current one off, `Ctrl+Alt+N` skips to the next,
`Ctrl+Alt+P` holds the line, and `Ctrl+Alt+X` is the only thing that empties it.
Twenty items can be waiting; past that the oldest unread one is dropped.
Anything longer than 20,000 characters (`auto_read_max_chars` in the settings
file) is read up to that point and finished with "and more". Hover the tray icon
to see whether it is on and how many copies are waiting.

### What a password manager marks private is never fetched

Not merely never spoken — never fetched. When an update arrives, the clipboard
*formats* are inspected first: if the content carries
`ExcludeClipboardContentFromMonitorProcessing`, or has
`CanIncludeInClipboardHistory` set to zero, the reader returns before it asks
for the text at all. Nothing enters the process, so there is nothing to reach
the speech engine, the status line or a log.

The evidence for that is not the silence — silence is what you would also get
from reading the password and deciding not to say it. It is the memory. The
reader keeps the last thing it auto-read, to avoid repeating a re-copy; after a
private copy, that record still holds the *previous* text, which it could not if
the new one had ever been read. The `global` suite asserts exactly this, and so
does a live trial against a real password-manager-style clipboard write.

If the formats are present but unreadable — another process has the clipboard
open — the content counts as private too. Staying quiet costs one read; guessing
costs a password.

**While it is on it reads everything you copy**, so turn it off before copying
anything you would rather not hear out loud.

### Summary mode

Press `Ctrl+Alt+S`, or tick **Summary mode** in the tray menu, and text stops
being read out in full. What you hear instead is the handful of sentences that
carry the problem: what failed, what is blocked, what is late, what costs money,
and what someone is being asked to decide. It applies to `Ctrl+Alt+R` reads and
to auto-read clipboard items alike, and it is off by default.

Every summarized item is announced with a single spoken word, **"Summary"**, so
you always know text was cut rather than wondering why a message sounded so
short. `Ctrl+Alt+F` reads the full untrimmed source of whatever is playing or
was last played, and works with the mode off too, where it is simply a re-read.

Nothing is written. Sentences are **chosen**, never generated, so every word you
hear appeared in the text you copied — which is a promise a language model
cannot make, and the reason the default engine is not one.

### Brief me — one summary, on demand

`Ctrl+Alt+S` is a mode: it changes everything you hear until you turn it off.
Often that is not what you want. You want *this* passage summarized, once, and
everything after it read normally.

Press `Ctrl+Alt+B`, or pick **Brief me** from the tray menu, and the selection is
captured exactly the way `Ctrl+Alt+R` captures it, summarized, and spoken as a
brief. Summary mode is left exactly where it was. The brief opens with
**"Brief:"** and closes with **"End of brief. 4 sentences from 22."**, so you
know both that text was cut and how much of it. Anything already playing is
interrupted the way `Ctrl+Alt+F` interrupts — the auto-read queue keeps its
place and carries on once the brief finishes.

It is the same scorer the queue uses, so a passage briefs identically however you
ask for it. Four things send text through unsummarized and read it as it is:

- shorter than 400 characters — a brief of a paragraph is noise
- a summary that would not be at least two sentences shorter than the source
- a table: evenly spaced picks that nearly all carry a figure, which is a price
  list or a schedule rather than prose
- the same text again within ten minutes, which says **"Same as the last brief"**
  instead of reading the identical summary twice

The duplicate window is in memory only and never written down: a record of what
you have read that survived a restart would be a reading history, and this app
does not keep one.

### Replay the last thing

You looked away, or the room got loud, and the brief is gone. Press
`Ctrl+Alt+L`, or pick **Replay last** from the tray menu, and the last thing
spoken is said again word for word — the same sentences, the same **"Brief:"**
opener and the same **"End of brief. 4 sentences from 22."** trailer.

It is playback, not a second read. Nothing is captured, nothing is
re-summarized, and the scorer is never asked, so a replay writes no score row
and neither trips nor refreshes the ten-minute duplicate window. Replaying
does not use the stored text up: press it twice and you hear the same brief
twice. A new `Ctrl+Alt+B` or `Ctrl+Alt+F` is what replaces it.

A replay plays at whatever **speed is set now**, not the speed it was first
read at — the speed slider is the thing you reach for when a read went past
too fast, and a replay that ignored it would be the one useless thing it could
do. `Ctrl+Alt+X` stops a replay like any other read. If nothing has been
spoken yet it says **"Nothing to replay"** out loud rather than doing nothing:
silence is exactly what this reader looks like when it is broken.

Like the duplicate window, the stored read is in memory only and never written
down. Quitting forgets it.

Some things are read as they arrived, with no cue: anything under four sentences
or sixty words, source code, a bare URL, and a list of short lines. Inside
ordinary prose, a code line, a URL or a bullet is never *chosen* either, because
a summary that reads out a link is worse than one sentence too long.

**Tuning it.** The vocabulary and the weights live in
`%APPDATA%\ReadAloud\summary_rules.json`, written with defaults the first time
summary mode runs. Add words to `pain_words` for whatever your own trouble
sounds like — a project name, a client, a system that is always down — and they
count from the next read. No rebuild.

| Weight | Default | What it does |
|---|---|---|
| `pain_word` | 1.0 | Per pain word, square-rooted so one furious sentence cannot own the summary |
| `question` | 0.8 | The sentence asks something |
| `figure` | 0.7 | A number with a unit or a currency |
| `first_paragraph` | 0.25 | Opening nudge — small, because this is email, not news copy |
| `last_paragraph` | 0.2 | Closing nudge |
| `cue_blend` | 0.6 | How much the above counts against… |
| `luhn_blend` | 0.4 | …term frequency after stopword removal |

**Seeing why.** Every summary appends one JSON line to
`%APPDATA%\ReadAloud\summary_log.jsonl` — when it ran, where the text came
from (`hotkey`, `queue`, `app`), how many sentences and words it saw, which
bypass rule fired if any, `k`, and for each sentence it kept: its index, its
total score, and what every signal contributed.

```json
{"bypass_reason": null, "k": 2, "picked": [
   {"index": 2, "score": 0.602843, "pain": 1.0, "negation_hits": 0,
    "question": 0.0, "number": 0.0, "position": 0.0, "frequency": 0.707107}],
 "sentence_count": 8, "source": "hotkey", "word_count": 87,
 "timestamp": "2026-08-27T15:09:03+00:00"}
```

That is enough to tune against: if the wrong sentence keeps winning, the line
says whether it won on `pain`, on `frequency`, or on `position`, and you change
that weight rather than guessing. `negation_hits` counts pain words the window
suppressed, so you can watch the negation rule doing its job.

**The sentences themselves are not logged.** Scores and indices are all you
need to tune, and they are not a copy of everything you have ever put on the
clipboard. Set `"log_sentence_text": true` in `settings.json` while you are
actively tuning, and turn it back off — that is the only way text reaches the
file. Bypasses are logged too, so "it read that one verbatim" is never a
mystery. The file rotates to `summary_log.1.jsonl` at 5 MB, and a log that
cannot be written never breaks a read.

`negations` and `negation_window` (3) are in the same file. A pain word within
the window after a negator does not count, so *"no errors"* and *"not broken"*
score neutral instead of shouting. Plurals are folded, so `error` catches
`errors`.

The same input always produces the same output. There is no randomness, no
clock, and no graph ranking — TextRank and its relatives order by node insertion
and sum floats non-associatively, so near-tied sentences can swap places between
runs, which would make the whole thing untestable.

### Adaptive pace (experimental, off)

Reads the way a good reader would: a little slower through a sentence with a
rare word in it the first time that word appears, with a short pause after
numbers, acronyms, symbols and code, stretched clause pauses in long
sentences, and a longer breath at a paragraph or a heading. Plain prose goes a
little faster. Turn it on with **Adaptive pace** in the tray menu or the
checkbox under the speed slider in the desktop app. There is no hotkey.

Your speed setting stays the anchor: each sentence moves between 0.80× and
1.25× of it. SAPI only has whole speed steps, so at the default range that is
five speeds (about 0.80, 0.89, 1.0, 1.11 and 1.23×). The first sentence of a
read always goes out at your normal speed, so nothing waits on the scorer.
Summaries and briefs are paced too, but what they pick does not change.

Every weight lives in the `adaptive_pace` section of `settings.json`. A missing
section means the defaults, and a bad value is rejected on its own with a
warning. Pauses are in milliseconds as heard, and anything under 75 is
rejected, because SAPI cannot render it. See how a text would be paced without
speaking it:

```powershell
python tools\pace_report.py page.txt --show 5
```

Pacing writes two kinds of rows to `summary_log.jsonl`, neither with any text:
one per read (`pace_read`: multiplier spread, clamp hits, speed steps, scoring
time) and one per seek or skip (`pace_feedback`: rarity, numbers and length
buckets, and the multiplier of the sentence you skipped from).

Word rarity comes from `app\word_freq_en.txt`, the top 50,000 English words
from [wordfreq](https://github.com/rspeer/wordfreq). That file is CC BY-SA 4.0
(see its header). `tools\make_word_freq.py` regenerates it; the app never
imports wordfreq.

### Summary mode with a local model (optional, off)

If you run [Ollama](https://ollama.com) locally, summary mode can hand the text
to it instead. Set `summary_engine` to `"ollama"` in `settings.json`;
`summary_model` defaults to `llama3.2`, and `qwen2.5:3b` is a smaller
alternative. The model is asked for the pain points as at most eight short
spoken sentences, at temperature 0 and seed 0, and is preloaded once per session
so the first summary is not paying the load cost with you waiting. **"Summarizing"**
is spoken before the request, so the wait is not dead air.

If Ollama is not running, times out, or answers with nonsense, the extractive
summarizer takes over silently and you find out on your next toggle, when the
balloon says *"Summary mode on (local model unavailable, using extractive)"*.

This talks to `127.0.0.1` and nothing else. `summary_host` exists only so that
any other value can be rejected and logged — there is no configuration that
turns this into a network call. The request is synchronous: with the model
resident it returns in well under a second, but a cold or wedged one can hold
the window for up to the 20-second read timeout. That is the cost of the opt-in
tier, and the reason the default is a summarizer that cannot stall at all.

### Training capture — opt-in, and off

Tuning the weights by hand against a log of scores gets you a long way, but
eventually you want examples: this passage, these sentences, that was the right
call. Keeping examples means keeping the source text, which is the one thing the
rest of this app refuses to do — the duplicate window, the replay store and the
score log are all built specifically not to become a record of what you have
read.

So capture is **off, per document, and explicit**. Nothing about ordinary use
writes source text to disk, ever. After a brief plays, **Training → Save last
brief for training** in the tray menu writes one record to

```
%APPDATA%\ReadAloud\training\corpus.jsonl
```

and says **"Saved, 14 records"** so a save is never silent. There is deliberately
**no hotkey**: an accidental save writes down text you never meant to keep, which
is a much worse failure than having to reach for the menu.

The item is greyed out unless there is something worth saving. That means no
read yet — and also a brief that **bypassed**, because a pass-through kept every
sentence rather than choosing any, so there are no picks to learn from. A summary
from the optional Ollama tier is greyed out for the same reason: it writes new
sentences instead of choosing source ones, so it has no indices to record.

**Rate last save: good / bad** appends a verdict. It arrives as its own line
naming the record's id rather than being edited into the record, because
rewriting a line in place is how a corpus gets truncated by a crash halfway
through a write. Fold by id when you read it back: the last rating for an id
wins.

**Purge training corpus** deletes the file after a confirmation. It is the one
delete here that cannot be undone by reading something again.

One record looks like this — the whole source, split, plus which sentences were
picked out of it:

```json
{"event": "corpus", "schema": 1, "id": "9f2c…", "timestamp": "2026-08-31T12:41:02+00:00",
 "sentences": ["The migration failed twice overnight…", "We are blocked on…"],
 "selected": [0, 2, 4], "n_sentences": 8, "mode": "brief",
 "rules_sha256": "3f9c…", "rules_version": 4, "rating": null}
```

The sentences are stored **split**, not as one blob, and `selected` indexes into
that list. Storing one blob and re-splitting at tuning time would silently
re-map every historical example the first time the chunker changed.
`rules_sha256` fingerprints the weights actually in effect — `rules_version`
alone is a schema number, and two people on version 4 can be running completely
different weights.

`corpus.jsonl` is covered by `.gitignore`. The app writes it under `%APPDATA%`,
outside the tree, so that rule is there for the other way one could reach a
commit: a test or a script run from inside the repo writing a corpus relative to
its working directory. The suite has a test that runs from `app\` and asserts no
file appears, either place.

### The tray icon

**Right-click the W by the clock** to change things without opening anything:

- **Voice** — every installed voice, with the current one ticked
- **Speed** — Very slow · Slow · Normal · Fast · Faster · Fastest
- **Volume** — Mute · 25% · 50% · 75% · 100%
- **Auto-read clipboard** — tick it and every copy is read; `Ctrl+Alt+A`
- **Summary mode** — tick it and you hear the pain points only; `Ctrl+Alt+S`
- **Brief me** — summarize the clipboard once, leaving the mode alone;
  `Ctrl+Alt+B`
- **Replay last** — say the last thing again, word for word; `Ctrl+Alt+L`
- **Training** — save the last brief as a tuning example, rate it, or purge
  the corpus. Off by default, no hotkey, and nothing here is written without
  a click
- Read selection · Read clipboard · Read full text · Pause · Skip to next · **Stop reading**
- Open Read Aloud · Quit

Left-click the icon to open the window, which has the same voice dropdown plus
speed and volume sliders for finer control than the menu presets. Closing that
window hides it back to the tray; **Quit** is how you actually exit.

> On Windows 11 new tray icons start in the hidden-icons flyout — click the `^`
> next to the clock, then drag the W onto the taskbar to keep it visible.

Every one of these is the same setting: change the speed in the tray, the
Anywhere window or the desktop app and the other two follow, because they share
`%APPDATA%\ReadAloud\settings.json`.

Start it automatically at login — double-click **`Add to Startup.bat`**, or:

```powershell
powershell -ExecutionPolicy Bypass -File tools\install_startup.ps1
powershell -ExecutionPolicy Bypass -File tools\install_startup.ps1 -Remove   # undo
```

`Add to Startup.bat` puts a shortcut in your own Startup folder and launches it
straight away, so you don't have to sign out first. Undo with
**`Remove from Startup.bat`**.

Only one copy runs at a time. Start a second and it says
*"Read Aloud Anywhere is already running"* in a balloon by the clock and exits,
rather than starting up with every hotkey silently dead — `RegisterHotKey` is
first come, first served. If a hotkey is taken by some *other* program, the
balloon names the combination so you are never left wondering why nothing
happens.

### How it reads other applications

Windows gives no way to ask another program for its selected text. So on
`Ctrl+Alt+R` the app synthesises a `Ctrl+C` into the focused window and reads
what lands on the clipboard, then puts your previous clipboard contents back.

Two consequences worth knowing:

- **The app must support Ctrl+C.** Almost everything does. A few custom controls
  do not, and there is nothing to read in that case.
- **Programs running as administrator are out of reach** unless this app is also
  running as administrator. Windows blocks synthetic input from a lower
  integrity level.

---

## 3. Chrome extension

### Install

1. Open `chrome://extensions`
2. Turn on **Developer mode** (top right)
3. **Load unpacked** → select the `extension` folder in this project
4. Pin **Read Aloud** to the toolbar

### Use

**Highlight any text on a page, then either:**

- click the **Read aloud** button that pops up next to the selection, or
- right-click → **Read aloud: "…"**, or
- press `Alt+Shift+R`

The sentence being spoken is highlighted on the page as it goes, and the page
scrolls to follow along.

The right-click menu also has:

- **Read from here to the end of the page** — start at your selection, keep going
- **Read this page aloud** — skips nav, headers, footers and sidebars
- **Reading speed** → Slow / Normal / Fast / Faster
- **Volume** → Mute / 25% / 50% / 75% / 100%
- **Stop reading**

| Shortcut | Action |
|---|---|
| `Alt+Shift+R` | Read the highlighted text |
| `Alt+Shift+P` | Pause / resume |
| `Alt+Shift+S` | Stop |

Click the toolbar icon for a popup with a paste box, voice, speed, pitch and
volume, plus **Read highlighted text** and **Read whole page** buttons. Playback
lives in the background worker, so closing the popup does not stop it.

Page highlighting uses the CSS Custom Highlight API, which paints ranges without
inserting elements — no `<span>` wrappers, so pages built with React and similar
frameworks are not disturbed. On a browser without it, reading still works and
only the highlight is skipped.

### Permissions, and why

| Permission | Reason |
|---|---|
| `tts` | Speak text |
| `contextMenus` | The right-click menu |
| `storage` | Remember your voice and speed |
| `scripting` | Find which frame holds your selection |
| `http://*/*`, `https://*/*` | Read text from the page you are on |

Nothing leaves your machine. The extension makes no network requests.

---

## 4. Explorer right-click menu

Adds a **Read aloud** entry when you right-click a text file, the way DiffMerge
adds its own entry. Double-click **`Add Right-Click Menu.bat`**, or:

```powershell
powershell -ExecutionPolicy Bypass -File tools\install_context_menu.ps1
powershell -ExecutionPolicy Bypass -File tools\uninstall_context_menu.ps1   # undo
```

Covers `.txt .md .log .csv .json .xml .yml .yaml .sql .py .js .ts .html .css
.ini .rtf` by default; pass `-Extensions` to change that. Everything is written
under `HKCU:\Software\Classes`, so no administrator rights are needed and no
other user is affected.

On Windows 11 the entry may sit under **Show more options** (`Shift+F10`).

---

## Voices

Windows ships with two SAPI voices (David and Zira). More can be added in
**Settings → Time & Language → Speech → Manage voices**.

Windows also has a second, larger set of voices used by the modern speech
platform, which `System.Speech` does not see. The Chrome extension often lists
more voices than the desktop app for that reason — Chrome talks to both.

### AI voices (optional)

More natural voices from [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M),
running on your own machine. Needs Python 3.12:

```powershell
powershell -ExecutionPolicy Bypass -File tools\install_ai_voice.ps1
```

This is the one part of the app that installs packages and downloads anything:
about 354 MB of model into `models\`, once. After that, restart Read Aloud and
pick an **AI …** voice from the voice list or the tray menu. The first read
after choosing one waits while the model loads. Adaptive pace keeps its pauses
with an AI voice but not its speed changes.

### Voice commands (optional, off)

Needs the AI voices installed, plus:

```powershell
.venv\Scripts\python -m pip install faster-whisper==1.2.1 uiautomation==2.0.29
.venv\Scripts\python -c "from faster_whisper.utils import download_model; download_model('base.en', output_dir='models/whisper-base.en')"
```

Restart Read Aloud Anywhere, then pick a mode under **Voice commands** in the
tray menu:

- **Hold Ctrl+Alt+V to talk** - the mic is open only while you hold the keys.
  Reading pauses while you speak. No wake phrase needed.
- **Always listening** - start with **"Hey Watson"**. Say just the name and
  it answers "Yes?"; your next sentence then needs no wake phrase. The same
  goes for about 8 seconds after it finishes an answer, for one follow-up of
  three words or more (or a command such as "read the page").

| Say | It does |
|---|---|
| read the page | Reads the selection, or the text of the window in front |
| read this | Reads the selection |
| stop / pause / resume / next | Controls the reading |
| anything else (three words or more) | Claude answers while the Claude app is open; the local model answers offline when it is closed |
| local, ... | Answered on this computer only; Claude never sees it |
| ask Claude ... | Claude answers it itself |
| ask Claude that | Passes the last question the local model answered on to Claude, unless you asked it with "local" |
| new chat | Starts both conversations afresh |

Speech is recognised on this computer and audio is never saved. If it mishears
a command, **Voice commands > Teach** remembers that wording in
`%APPDATA%\ReadAloud\voice_commands.json`.

**Local answers** need [Ollama](https://ollama.com) running. The model is
`chat_model` in `settings.json`, `llama3.1:8b` by default. It answers when the
Claude desktop app is closed (quit from the tray, not just the window), when
Claude cannot be reached, and for greetings Claude hands to it. It is loaded
when voice commands are switched on. Small local models get facts and numbers
wrong more often than Claude. "local, ..." depends on the word being heard
correctly: if it is misheard, the question goes to Claude.

**Talking to Claude** needs [Claude Code](https://claude.com/claude-code) signed in.
Your question's text goes to Anthropic and counts against your plan. It runs
with every tool and extension off, so it can only answer. These conversations
are separate from the chats in the Claude desktop window.

Through speakers the mic also hears the reading, so headphones work best.

If a command seems to go nowhere, set `"voice_debug": true` in
`settings.json` (with the reader closed). It logs what the listener reports to
`%APPDATA%\ReadAloud\voice.log`, including the words of anything said to
Watson.

### What Claude never sees

Before anything goes to Claude, `app\scrub.py` swaps private details for
placeholders such as `[EMAIL_1]`, and swaps them back in the reply before it is
spoken. Claude sees "write to [EMAIL_1]"; you hear the real address.

| Layer | Hides |
|---|---|
| Patterns | emails, phone numbers, Social Security numbers, card numbers, bank and account numbers, API keys and tokens, private key blocks, street addresses, VINs, passwords you say aloud |
| Your list | any word or phrase in `"private_terms": ["...", "..."]` in `settings.json`, whatever its case |
| Names | names of people you know, found by the local model (4 second limit) |

- It covers everything sent: your question, the note about a local answer, and
  what Watson remembers. There is one place in the code that sends, and it
  scrubs first.
- Ordinary numbers, dates and prices are left alone.
- A placeholder keeps its meaning for one conversation. The list of what each
  one stands for is held in memory only, never saved or logged, and "new chat"
  clears it.
- If scrubbing fails, nothing is sent and the local model answers instead.
- If only the name check is down (Ollama closed, or slow to load), the question
  is still sent with the other two layers, and the status line says so.
- It is a filter, not a guarantee: a detail in a shape it does not know can get
  through. For anything that must not leave, say "local, ...".

How well it does is measured, not assumed. `tools\scrub_eval_make.py` builds 351
invented examples (251 with something private, 100 ordinary questions), written
by someone who had not seen the scrubber, and split in two before any tuning.
`python tools\scrub_eval.py --split tune --names` scores one half. The other
half was scored once, on 23 December 2026: 96 of 103 structured details caught
(93.2%), 11 of 11 names, and 0 of 50 ordinary questions changed. Email, phone,
Social Security, card, VIN and private-key examples were all caught; one account
number, two keys, one address and three passwords were missed. Those seven
shapes were fixed afterwards and have their own tests, but that half has now
been seen, so there is no second honest score from it.

That ordinary set turned out to be too easy, so a second one is harder:
`tools\scrub_ordinary_hard.json` holds 200 everyday questions written to tempt the
patterns, by an agent that never saw the scrubber. `python tools\scrub_ordinary_hard.py
--split tune` scores the odd half. The even half was scored once: 4 of 100 changed with
patterns alone, 6 of 100 with the name check on. All were well-known addresses (221B
Baker Street, 10 Downing Street), a song title and the month May taken for a name. A
street address is hidden whether or not it is famous; the reply is restored either way,
but Claude cannot answer a question about a place it cannot see.

### When a local job gets stuck (optional, off)

`app\escalate.py` lets a background job that runs on the local model ask Claude
for help when it is stuck. It is a building block: nothing in the app uses it
yet, and it is off until `"escalation_enabled": true` is in `settings.json`.

- **Stuck is decided by plain rules, not by a model:** its answer failed its
  check twice, it ran out of time, or it gave the same answer twice in a row.
- **One way out.** The task, what was tried and why it is stuck go through the
  same scrubber as everything else said to Claude.
- **Claude's answer is checked** with the check the local answer failed. With no
  check the result is "unverified", never "solved".
- **Limits:** `"escalation_per_task": 1` and `"escalation_per_day": 20`. At a
  limit the job stops and reports that it is stuck.
- **"local, ..." never escalates.** A spoken task only escalates after a yes.
- **The watcher** (`app\watcher.py`) writes one line per task to
  `%APPDATA%\ReadAloud\escalations.jsonl`: time, agent, task type, local model,
  reason, seconds, result. No question or answer text. If it cannot write its
  log, escalation stops.
- `python tools\escalation_report.py` shows where the local models keep getting
  stuck, once there are 20 events.

### Claude Desktop

`app\mcp_server.py` lets Claude read text aloud when you ask it to. Add it to
`claude_desktop_config.json` (Settings > Developer > Edit config), then restart
Claude:

```json
"mcpServers": {
  "read-aloud": {
    "command": "python",
    "args": ["C:\\path\\to\\texttospech\\app\\mcp_server.py"]
  }
}
```

---

## Testing

```powershell
powershell -ExecutionPolicy Bypass -File run_tests.ps1
powershell -ExecutionPolicy Bypass -File run_tests.ps1 -Quiet     # no sound, no windows
powershell -ExecutionPolicy Bypass -File run_tests.ps1 -Browser   # extension DOM suite
```

Twelve suites. `neural`, `voice` and `mcp` cover the AI voices, voice
commands and the Claude Desktop connection with no model or sound:

| Suite | Tests | What it covers |
|---|---|---|
| `chunker` | 11 | Sentence splitting: punctuation, paragraphs, long runs, unicode |
| `summary` | 118 | The extractive summarizer: bypasses, negation windows, determinism, the rules file and its migration, the score log, the corpus snapshot |
| `model` | 29 | The optional Ollama tier against a real local stub server: request shape, warm-up, every failure mode |
| `parity` | 5 | The Python and JavaScript chunkers produce identical sentences |
| `pacing` | 45 | Adaptive pace: the scorer and its signals, term normalization, SAPI steps, break correction, the SSML offset map, the settings section |
| `engine` | 15 | Live round trip against the PowerShell SAPI server, including WAV output; paced SSML, heard break lengths and SpeakProgress mapped back to source words |
| `app` | 29 | Drives the real Tk window: playback, highlighting, seeking, settings, the summary pane, adaptive pace on and off |
| `global` | 104 | Real system hotkeys and tray icon, menu commands, clipboard capture and contention, auto-read and its queue, single-instance guard, window-class lifetime, summary mode, the brief and its duplicate guard, replay, training capture, adaptive pace |
| `dom` | 18 | Extension text extraction, DOM range mapping and highlighting, in Chrome |

`summary`, `pacing` and `model` are silent and need nothing running: the Ollama tests
start their own HTTP server on 127.0.0.1 and point the client at it, so the
connection, both timeouts and the JSON handling are genuinely exercised rather
than mocked. The corpus snapshot in `app/test_summary_snapshot.json` records
what the summarizer picks and fails on any drift; regenerate it deliberately
with `python tools\resnapshot.py` and read the diff before committing it.

The `engine`, `app` and `global` suites make sound (at low volume) and briefly
open windows, because they exercise the real speech engine rather than a mock.

`global` skips its hotkey check when the installed reader is already running:
that copy owns every `Ctrl+Alt` combination while it is up, so quit it from the
tray if you want that one checked.

The `dom` suite runs in a browser, because flattening a real document and
mapping sentences back onto DOM ranges is exactly what a mock would not test.
`-Browser` serves `extension\` and opens `test\harness.html`; the page reports
pass/fail inline and leaves the results in `window.__testResults`.

---

## How it fits together

```
app/
  tts_app.py         desktop window
  global_reader.py   OS-wide hotkeys and tray-menu handling
  tray.py            Win32 tray icon, popup menu and hotkey registration
  speech_engine.py   talks to the PowerShell server over stdin/stdout
  speech_server.ps1  the SAPI process: speak, pause, stop, save WAV
  chunker.py         text -> sentences (with offsets, for highlighting)
  reading.py         the one place text becomes what the engine is handed
  summarize.py       extractive pain-point summary, plus the score log
  local_model.py     optional Ollama tier, 127.0.0.1 only, fails soft
  settings.py        shared preferences

extension/
  background.js      service worker: owns all playback state
  content.js         extracts page text, maps sentences onto DOM ranges
  chunker.js         the same splitter as chunker.py
  popup.html/js/css  controls

tools/
  make_icons.py             generates the icons (no Pillow needed)
  install_context_menu.ps1  Explorer right-click entry
  install_startup.ps1       run at login
  test_parity.py            cross-checks the two chunkers
```

Python talks to SAPI through a long-lived PowerShell process using a small
line-based protocol. Text is base64-encoded on the way across, so newlines,
pipes and non-ASCII survive intact.

The tray icon and the global hotkeys share one Win32 thread. They have to:
`RegisterHotKey` delivers `WM_HOTKEY` to whichever thread registered it, and a
tray icon needs a window with a message loop — so one loop serves both. Tk never
touches Win32; it reads events off a queue and pushes a state snapshot back, so
the menu can show the current voice, speed and volume without either thread
reaching into the other's objects.

Both the app and the extension split text into sentences before speaking. That
buys three things: highlighting has something to point at, seeking has somewhere
to jump to, and stopping is immediate instead of waiting out a long utterance.

`tools/test_parity.py` runs both chunkers over the same corpus and requires
identical sentences, so the two implementations cannot drift apart. Their
*offsets* differ by design — Python counts code points, JavaScript counts UTF-16
code units — and each is checked against its own runtime.

---

## Troubleshooting

**Nothing is spoken.** Check Windows volume and that a voice is selected in the
dropdown. Then run `python app\tts_app.py` from a terminal to see any error.

**`Ctrl+Alt+R` does nothing.** Another program already owns that combination. A
balloon by the clock names it at startup and the window lists it too. Also check
the target app is not running as administrator.

**Summary mode reads out something useless.** Look at the last line of
`%APPDATA%\ReadAloud\summary_log.jsonl`: it says which signal won. Then either
add the words your own trouble uses to `pain_words` in `summary_rules.json`,
or move the weight the log is blaming. `Ctrl+Alt+F` reads the full text
whenever the summary missed something.

**No W icon by the clock.** Windows 11 hides new tray icons: click the `^` next
to the clock and drag the W out onto the taskbar.

**The extension's right-click entry is missing.** Reload the extension at
`chrome://extensions`, then reload the page. Content scripts are not injected
into `chrome://` pages, the Chrome Web Store, or PDFs.

**Nothing reads on one particular site.** Some pages render text inside a canvas
or a cross-origin frame that extensions cannot reach. Copy the text and use the
popup's paste box.

## What Watson remembers

Each question and answer is saved on this computer in `WatsonMemory` in your
user folder, encrypted so only your Windows account can open it. A new session
starts with the last 20 messages and a running summary (`memory.md`, plain
text, written by the local model). Anything asked with "Hey Watson, local ..."
is never sent to Claude and is left out of the summary. Delete the folder to
forget everything, or set `"memory_folder": ""` in `settings.json` to turn it
off. Claude's own command line also keeps plain-text transcripts under
`.claude\projects`.

