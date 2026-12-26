# History moved out of code comments

Paragraphs removed from the source on 2026-12-26 because they described how the code got here
rather than what it does: the Raspberry Pi port, renamed files, retired tiers. The wording is
unchanged, apart from one personal quotation taken out. The curated record of decisions is [DECISIONS.md](DECISIONS.md).

## agents/academic_agent.py

`read_from_vault` was added 2026-08-23 (D25). D23 had left this route calendar-only, which was
right while there was nothing else to read; D24 put the syllabi into the vault as plain
Markdown, and at that point the route that gets every coursework question was the one route
that could not reach them. LB: *"the Markdown Vault isn't a bloated vector DB — it's just
clean text files."* It is a substring scan over a folder of notes: no embeddings, no torch, no
retrieval machinery, and nothing on the answer path until the model actually asks for it.


## agents/os_agent.py

It said "You are an expert Linux System Administrator running on a Raspberry Pi" for three
days after the Pi was retired, while `tools/os_controller.execute_terminal_command` — the
only tool bound to this agent — told the same model, in its own docstring, that it was
running PowerShell on Windows 11.


## agents/persona_agent.py

The measured failure was not one bad call. It was **eight consecutive** dead calls
(2026-09-15), and paying 20s to rediscover the same thing eight times is exactly the waste
`engine/quota.py` was written to stop — *"Remember. Without this, EVERY subsequent turn still
pays a round trip to be told the same thing."* Same argument, different provider, so: same
remedy.

**One word has been changed, and only because it is a FACT rather than a character trait.**
The Pi was retired on 2026-08-26; he runs on LB's Windows PC. A persona that introduces
itself as living on hardware that is in a drawer will say so out loud the first time anybody
asks it where it lives, and it did. The grin, the oddness and the brevity are untouched.


## agents/quiz_agent.py

`where` names this call in the ledger. Without it the five identical ImportErrors of
2026-09-04 were logged and never remembered — the whole reason `_failure_line` records.


## agents/web_agent.py

extract_text_content used to live here. It was the right idea in the wrong place — the
hardware and math agents needed it too and did not have it, so their answers came back as
stringified block lists with kilobytes of base64 signature inside. It now lives in
engine/llm_text.py and is imported above, so there is one copy and the next agent added
cannot forget it.


## audio/say.py

Fixing it here rather than in WirePlumber (`session.suspend-timeout-seconds=0`)
is deliberate: this travels with the deploy, survives a rebuild of the Pi, and
does not hold an HDMI sink awake forever for a device that talks a few times an
hour.


## engine/core.py

On 2026-09-04 the quiz explanation call failed five times in one session with the same
ImportError. Every one was logged at ERROR with a full traceback — and **the mistake ledger
recorded none of them**, because `explain_quiz_answer` is documented as never raising: it
catches, returns a sentence, and `Engine.ask` sees a turn that succeeded.

**"Cheap" was 0.2s at `LLM_MAX_RETRIES=0`; it is ~3s at the 3 configured on
2026-10-01**, because three attempts add ~1s + ~2s of backoff before the 429
is believed. Still cheap, and still far from the 217s that made guessing
tempting — but it is no longer free, and this is the line that would have
gone quietly out of date.

Measured 2026-08-29. LB said some form of "sleep" twelve times; every one cost a
router call and a persona call, and not one of them put him to sleep. He was still
answering three turns later. That is the whole of the day's OpenRouter allowance —
50 requests — spent failing to go away.

On 2026-09-08 LB asked for two PDFs to be filed as quizzes. The request missed every
matcher, went to the general agent, and came back "Filed resistorcharts.pdf and trig
limits 2.pdf as quizzes. They're being indexed now" — a fluent paraphrase of the real
tool's return string, which was in that agent's PREVIOUS CONTEXT from a genuine filing
two days earlier. Both files were still in the inbox the next morning. Nothing in the log
between the request and the reply. He had described the work instead of doing it.


## engine/models.py

PowerShell, because this is where he runs now. This block used to give the bash
recipe (`read -rs KEY && ... && chmod 600`) prefixed "On the Pi" — and after the
port it printed those commands beside a Windows path, which is advice that
cannot be followed on the machine showing it. A wrong instruction is worse than
no instruction: it sends the reader to look for a shell they do not have.


## engine/run_voice.py

Measured in the 2026-09-10 gym: 468ms median once resident, 7,563ms on the cold call.
`ROUTER_DEADLINE_S` is 20s, so a cold load does not miss the deadline and fall through to
GENERAL — it simply makes the first question of the day take sixteen times longer than
every one after it, which is the difference LB would actually notice.

There is no Tier 1 to start and no llama-server to wait for. `router.py` decides who
answers and every agent is a network call, so the whole of the old startup block —
loading a GGUF, pre-warming its KV cache, checking two tiers were up — is one
constructor now.

That matters here more than it would elsewhere. This log is the first thing consulted when
something breaks — nine fixes on 2026-08-29 came straight out of it — and a startup banner
naming the wrong model sends the reader to check a quota that is not being spent.

It used to set his face to `listening` and open the conversation
window, which was honest while `conversation_s` was 25: the
microphone really was recording. With the window closed (Stage 26)
that same code would have shown a listening face over a
microphone that was reading frames and dropping every one — the
single most misleading thing this rig can do, and the reason
`rearm` refuses to fake his state anywhere else.

A microphone that vanishes is invisible from the chat panel: the WebSocket stays up,
the box still takes text, his face still animates, and he simply never answers
anything you say. Measured 2026-08-24 — the C270 stopped enumerating and the only
trace was a traceback in a log file nobody was tailing.


## engine/server.py

This lives here, in the layer with no dependencies, and `tools/file_manager.inbox_files`
calls it — because the first deploy to the Pi had the two counting differently. `/healthz`
reported `"waiting": 1` while the startup line that fires on a non-empty inbox stayed
silent, and both were describing the same empty directory. Two answers to one question is
how they disagree, which is the argument `engine/core.py` already makes about the
conversation log living in exactly one place.


## engine/turn.py

**What changed in the merge.** This file used to hold the tier ladder — Tier 0's router, then
`classify()`, then Tier 1 streaming or Tier 3 whole. All of it is now one call to
`Engine.ask()`, and that is the point of the merge: `router.py` decides who answers, and this
file goes back to being about audio and nothing else. `_escalate` and `_act` are gone; what is
left is capture, transcribe, show, speak.

`_ask_permission` used to live here, and it is gone on purpose. It asked the yes/no question
AND decided what the answer meant AND performed the consequence — three jobs, and the middle
one is now `orchestrator/classify_yes.is_yes` while the outer two are `Engine`'s. What is
left in this file is `_answer`, which captures the reply and hands it straight back to the
Engine. One place decides what a "yes" does; this file only supplies the ears.

`brain_s` is inside it from Phase 2 onward: on a Tier 1 or Tier 3 turn the model is
part of the wait, and leaving it out would report a number LB does not experience.

The whole of the old Tier 0 / classify / brains branch collapses into `Engine.ask()`.
That is the merge: one dispatcher, and this file goes back to being about audio.

"typed" only. The Engine's own extras are copied across by `_deliver`, which BOTH
paths go through — doing it here as well appended them twice, and the turn line read
`typed, deadline reminder (5), deadline reminder (5)`. Nine turns in the log to
2026-09-06, every one of them typed, because the spoken path never had the second
copy. Cosmetic in the end: the card itself is added once, inside `Engine.ask`.

A thumbs up at the camera was the fallback for a yes Whisper could not hear. It worked,
and it was still the wrong trade: it cost a subprocess and ~2.2 seconds (D15) on the
turns that needed rescuing, and on 2026-08-29 at 19:52 it cost **20 seconds** on a turn
that did not — `gesture read timed out after 20s`, on a machine with no camera
attached, to approve a launch LB then approved by saying "Yes".


## hud/float.py

ON, unlike the GTK build, and this is a deliberate difference rather than an
oversight. WebKitGTK's `set_enable_media(False)` was a memory saving on a Pi
with 8 GB shared with everything else; here it costs nothing, and leaving media
available means the rig can gain a sound or a video without this file changing.

**This survived the port to Windows unchanged, and it had to.** `shell:startup` gives
even less ordering than systemd did — there is no `After=`, no `ExecStartPre`, and no
way to say "not before the server". Waiting here is now the only mechanism there is.


## main.py

This file used to BE the assistant — a `while True:` around `input()`, with the router, the
mode state, the permission gates and the terminal formatting all interleaved. That last one is
what made the other three unreachable from anywhere else, so a voice turn could not have
answered `input("Allow execution? (y/n): ")` if it tried.


## orchestrator/classify_yes.py

It was proven against the cloud boundary in the standalone assistant, where the cost of
getting it wrong was spending the network without being asked. Here the cost is running a
shell command on the Pi without being asked, which is strictly worse, so it arrives unchanged.

The blocking terminal gates in `agents/os_agent.py` and `agents/web_agent.py` both used to
call `gesture_control.approve_by_gesture_or_keyboard`, which tried the camera first and
fell through to this. The camera is gone (2026-08-29) and what was left was identical in
both files, so it lives here once instead of twice.


## orchestrator/define.py

D43 scoped this table from the math and science rows of LB's degree audit, and those rows do
not contain his major — so on 2026-08-15 an EE student's encyclopedia answered 9 of 74 EE
questions and had no entry for "current" or "resistance" (D47). `ee_terms.py` is the fix.


## orchestrator/ee_terms.py

The `circuits` rows below were written by hand on 2026-08-15 — the foundational terms, where
the definition is not in dispute, seeded deliberately so that the integration path was proven
by content nobody has to second-guess.

Added 2026-08-19, from a measurement rather than a hunch. media/scripts/measure_turn.py
timed ten UTILITY questions; nine were answered from these tables in 0.61-1.14s and one,
"what does i2c stand for", missed and fell through to the persona agent at 2.20s.


## orchestrator/hud_bridge.py

Added 2026-08-19 for the merged copilot. The rig was a face; it is now a face with a
transcript and a card column beside it, because a firmware answer contains a C snippet
and a register table, and neither of those can be said out loud (engine/split.py).


## orchestrator/instant.py

**Renamed, not repurposed.** This was `orchestrator/router.py` and Tier 0 of the standalone
assistant. In the merged copilot the *tier system* is gone — `router.py` at the repo root is
the one thing that decides who answers, and it does it with a Gemini structured-output call.
What survives here is the other half of the old file's job: the instant-answer tables. It is
now reached as one destination among nine, `AgentRoute.UTILITY`, rather than as a tier that
sits in front of everything.

The rename matters because two modules called `router.py` doing different jobs is a trap, and
because "Tier 0" no longer names anything in this repo.

Extracted 2026-08-23 because this algorithm had been written out three times over —
`_is_dismissal`, `is_wake`, and the social intents that needed it before they could be
promoted in front of the router. Three copies of the one rule that holds D38 back is three
places for it to drift apart.

Until now a turn always ended by going straight back to sleep, so there was nothing to
dismiss. Now he stays listening between exchanges, which means he needs a way to be told
to stop — and LB asked for one by name.

What he says when Tier 0 has nothing. Phase 2 replaces this branch with the local model
rather than replacing the tier — that is the whole point of D2.


## tools/app_catalogue.py

**The alternative was tried, twice, and it was already wrong both times.**
`~/oddball/hardware/apps.py` is a hand-written table of three rows, and on 2026-08-21 a `which`
sweep of the Pi found `nautilus` **missing** — so one row in three would have failed exactly
the way that file's own comment predicted: *"he says he opened it and nothing appears."*

The Windows port asked for the same table again, in Windows spelling: KiCad, VS Code and
Firefox at hardcoded `C:\Program Files\...` paths. Measured on LB's workstation 2026-08-26,
that table would have scored one in three as well — KiCad and Firefox are not installed, and
VS Code lives under `AppData\Local\Programs`, not in Program Files. See the note above
`EXCLUDED_FOLDERS` for the full measurement.

`NoDisplay=true` and `Hidden=true` entries are dropped. Those are not applications LB can mean —
they are portals, notification daemons, URL handlers and settings shims. On this Pi that is 36
of the 62 entries. `Type=Application` is required for the same reason: `Link` and `Directory`
entries are not runnable.

Role words come from the entry's own `Categories=` key rather than a hand-written synonym list,
so "the browser" keeps working when the browser changes. It resolves to two candidates on this
Pi (Firefox and Chromium) and he asks which — which is the honest answer, not a shortcoming.

**This table lost five of its seven rows in the Windows port, and then got a different kind
of row back on 2026-08-26. Both halves are worth recording.**

On the Pi these were read off each entry's own `Categories=` key, which is part of the XDG
spec and genuinely describes what a program IS: `TextEditor`, `FileManager`, `Calculator`.
The machine told us the kind of thing, and no synonym list had to be maintained.

The one entry point, on both platforms. It dispatches to the reader for the list this
operating system actually keeps — `load_start_menu()` on Windows, `_load_xdg()` on the Pi
— and both hand back the same `DesktopApp`, so everything downstream is platform-free.

Better: "the browser" has a real answer. The Pi found two browsers and had to ask which;
Windows records a DEFAULT browser in the registry, so `ROLES` can name it. See
`_default_browser_target()`.

This is the one place Windows gives a better answer than the Pi did. `ROLES["browser"]`
on the Pi resolved to two candidates (Firefox and Chromium) and he had to ask which — the
honest answer there, because nothing on that system recorded a preference.


## tools/app_launcher.py

On the Pi this took `systemd-run --user` and a transient unit, with `--property=Type=exec` to
tell "started" from "started and instantly died", `--collect` so failures did not pile up in
`list-units --failed`, and a careful argument about services versus scopes. All of that was
machinery for one goal: **start it, disown it, and know whether the exec worked.**

So the three hardest parts of launching a long-lived process are, again, simply not this
program's problem. Roughly 120 lines of systemd argv construction deleted, and nothing that
was protecting anybody went with them.

On the Pi these were `_run` and `_which`. They are `_start` and `_exists` now — still two,
because there are still exactly two questions this module asks the operating system: "is
that program really there?" and "start this". What went away is the argv between them.

A much smaller thing than it was. On the Pi this held `XDG_RUNTIME_DIR`, the Wayland socket
name, the D-Bus address and every socket found, because the socket name changed whenever
the compositor restarted and a value baked into a config file was right until the first
session restart and silently wrong forever after.


## tools/memory_manager.py

`conversation_memory.json` since 2026-09-04. It was `sd_card_memory.json`, which was accurate
on the Pi — the whole repo lived on a removable card, and the 15-day reminder below exists
because that card was the only copy. The Pi was retired on 2026-08-26; this is a Windows 11
box with fixed drives and no card in it, and a filename that describes hardware nobody has is
a filename that makes people ask what it means.

**And an escape hatch nobody knows about does not get used.** On 2026-09-04 this file was
measured 60% test fixture again — the quiz harnesses added on 2026-09-02 drive a real
`Engine.ask()` and never set the variable, exactly as `verify_notes.py` had not in August.
Two harnesses fixed by hand, a third arriving by the same route, so the third fix is not
another hand-edit: `harness_env.harness_memory_file()` asks whether this process is a harness
at all, and a harness that never heard of any of this gets a temp file anyway.
See `tools/harness_env.py` for why a name-based test is allowed to be crude.


## tools/os_controller.py

So `FORBIDDEN` is now selected by platform at import. The Linux table is kept verbatim — the
Pi stays runnable from this same tree — and `_WINDOWS` is a fresh table written against the
Windows shapes rather than translated from the Linux one. Translation was tried on paper and
is wrong twice over: `vssadmin delete shadows` (destroy the backups, then the files) and
`iwr | iex` have no Linux equivalent to translate FROM, and half the Linux entries have no
Windows meaning to translate TO.


## tools/pdf_ocr.py

That was the honest thing to print and it was as far as it went. On 2026-08-29 LB uploaded
`esp32devkitv1_schematics.pdf`, was told "its text is being indexed in the background", and
the file contributed **zero chunks** — the sentence was true about the intent and false about
the outcome. Ask him about that board's pinout and the store has nothing to retrieve.

`rapidocr-onnxruntime` does the reading, and it is the natural fit rather than a new
dependency class: this repo already runs `onnxruntime` for the wake word and Piper, so the
OCR models sit on a runtime that is present and warm.


## tools/quiz_generate.py

That is the trade LB chose on 2026-09-09, in his words: spend one request up front, write the
questions to disk, and keep the asking and the marking completely local and free forever after.
A deck generated once from a chart he uploads in September is still being asked in December at
no cost, because `tools/quiz_grade.py` never needed a model to mark an answer and still does
not.


## tools/quiz_import.py

There is no key section and no "Answer:" marker, so `_parse_numbered` finds the questions,
fails to find anything to answer them with, and drops every one. Measured 2026-09-09 on LB's
own trig packet: 35 questions found, 35 dropped, a bank left empty.


## tools/reflections.py

Appending was the original behaviour and it was measured wrong on 2026-09-04: of 37 entries,
**22 were slow-turns carrying the identical lesson**, eight of them for false-wake noise
('ball.', 'Okay.', 'Mr. Albo.'). Six of those rode on every agent prompt, which meant the
PAST MISTAKES block — the thing that costs tokens on every question LB asks — was six copies
of one sentence about the persona path being slow.


## tools/screen_capture.py

grim              Wayland. This is the Pi — labwc under lightdm, see docs/DEPLOY.md.
spectacle/scrot/  X11 fallbacks. Not the target, but a Pi running X is a five-minute
imagemagick       configuration away and failing on it would be a puzzle, not a message.
powershell        Windows, authoring only. See below.

**Windows is included on purpose and it is not the target.** D7 requires every harness to run on
LB's authoring box, and a screen-awareness feature whose harness cannot capture a screen is a
harness that proves the argument parser works. Ten lines of `System.Drawing` means the same code
path — capture, size, encode, hand to the agent — is exercised where it is being written. The Pi
is still where it has to work.

Run directly as `python tools/screen_capture.py`, this file is not inside a package and the
repo root is not on the path, so `_wayland_env`'s `from tools.app_launcher import find_display`
fails with ModuleNotFoundError — which on the Pi is every capture, because the Pi is the
Wayland path. The guard fires ONLY in that case: imported normally as `tools.screen_capture`,
`__package__` is "tools" and nothing here runs.

There used to be four here — `grim` (Wayland), `scrot` and ImageMagick's `import` (X11), and
`gnome-screenshot` — each a single binary invocation with an argv builder and a flag saying
whether it needed a compositor socket. All four were deleted 2026-08-26 with the move to
Windows, along with `_wayland_env()`, which existed to hand `grim` a `WAYLAND_DISPLAY`.


## tools/system_state.py

CPU temperature, load average, memory and uptime all came from `/proc` and `/sys`. That is a
Linux interface; the Pi was retired on 2026-08-26 and this machine is Windows, where all four
returned `None` on every single turn. The block spent a line of every agent prompt saying
"CPU temperature: you cannot read it on this machine", which is true, honest, and of no use to
anybody several thousand times a day.


## tools/vector_db.py

`CHROMA_PATH` was `"../chroma_db"` and `DATA_PATH` was `"data"` — both relative to the
**current working directory**, not to the repo. That meant the database was written one level
ABOVE the project, outside anything git or the `tar`-over-ssh deploy would carry, and it moved
depending on where you happened to run Python from. Under a systemd unit the working directory
is not the repo at all, so on the Pi it would have built somewhere else again.

## config/oddball.toml

The full tuning notes, `[listen]` to the end, before they were condensed.

[listen]
Build-order step 5 — capturing what you actually said, after the wake word fires.
Voice activity detection is openWakeWord's own Silero wrapper, so there is no extra model
to download or keep in step; `silero_vad.onnx` is already on disk beside the wake models.

VAD score above which an 80ms frame counts as speech.

0.35, not Silero's usual 0.5. Measured from saved captures: "what time is it" came back as
"of all damage" and "with Amazon" because the quiet trailing syllables ("...is it") scored
under 0.5, the hangover expired, and the recording stopped while LB was still talking. Both
tiny.en AND base.en failed identically on those clips, which proves the words were never
recorded rather than misheard.

There is headroom: voiced peaks measure 0.94-0.99, so 0.35 is nowhere near the noise floor.
    threshold = 0.35

Give up if you never start talking. This is also what triggers the spoken greeting:
stay quiet this long after waking him and he asks "What's up LB?" instead of guessing.
    wait_s = 1.5

End the utterance after this much silence FOLLOWING speech. The one number you feel:
too short and he cuts you off mid-sentence, too long and every answer is late by the
difference. It is spent on every turn, so it is part of the latency budget.

2.00 as of 2026-08-22, raised from 1.10 — LB reported being cut off when he pauses
mid-sentence. This is the FOURTH raise for the same complaint: 0.6 -> 0.75 -> 1.10 -> 2.00.
Every previous one was too small, and a setting that has been raised three times and is still
wrong is a setting that was being nudged rather than solved. 2.0s is long enough to hold a
thinking pause ("what's the trace width for... uh... five amps"), which is the case that was
failing.

The pressure changed with Phase 2. Under Phase 1 every turn was a ~1.6s reflex answer, so a
third of a second of hangover was a third of the whole turn. Now a Tier 1 or Tier 3 answer
costs 3-4s anyway, so more silence is a much smaller share of the wait — and being cut off
mid-sentence costs a whole retry, which is far more expensive than the delay.

What this COSTS, stated plainly: 0.9s is added to every single turn, including the free
lookups that answer in milliseconds. "What time is it" now waits 2s of silence before he
starts. That is the trade LB asked for, and it is the right one only while being cut off is
the more common complaint. If he starts saying he is waiting on a fast answer, this is the
number to look at first.

NOTE the other half of this bug, already fixed above: `threshold = 0.35`. Quiet trailing
syllables scored under Silero's default 0.5, so the hangover started early and expired
mid-word. Lengthening the hangover cannot fix a clock that starts too soon — both are needed.
    hangover_s = 2.00

Hard cap on one utterance, so a television cannot record forever. 15, up from 10, after a
live turn hit the cap mid-question and was transcribed from a truncated recording.
    max_s = 15.0

The same cap, for the one turn where LB is DICTATING rather than asking — an open note draft
waiting on content. 2026-09-03.

## Why a second number instead of a bigger first one

It happened again, and worse. On 2026-09-02 at 17:10:37 he was dictating his English thesis
into a vault note and the 15s cap fired mid-clause:

[his dictated sentence, cut off mid-clause; removed here because this repo is public]

`vault/notes/english research question.md` still ends on that word. The remainder was spoken 90 seconds later, was no longer recognised as
note content, and was answered as chit-chat by the persona model instead of being written
down. Earlier the same afternoon he had said, out loud: that he was losing the rest of it.

The obvious fix is to raise `max_s`. It is the wrong fix, and the comment above already says
why: the cap is there so a television cannot record forever, and there IS television in that
log — a Fusion 360 tutorial was transcribed as a command on 2026-09-03.

So the cap follows the ACTIVITY. Asking a question is bounded at 15s; dictating a paragraph
is bounded at 90s, and only while a note draft is actually open, which is a single turn that
LB himself opened one utterance earlier. A television cannot open a note draft.

90s is about 220 spoken words at Piper's measured 160 wpm — comfortably a long paragraph, and
still a hard stop. `hangover_s` ends the utterance long before this in every normal case; the
cap only fires if speech is genuinely continuous for a minute and a half.
    dictation_max_s = 90.0

The same two caps again, for the turns where LB is ANSWERING A QUIZ QUESTION rather than
asking one. 2026-09-06, on his own report: *"i need him to take on a different persona so he
can wait for my answers especially if its math i need time to answer the question."*

## The knob is `wait_s`, and that is not the one you would guess

`max_s` is not what breaks. `wait_s` is — the time he has to BEGIN speaking, and it is 1.5
seconds. A numeric item is a calculation: he hears "the equivalent resistance of two 4.7k
resistors in parallel", starts working it, and at 1.5s `UtteranceRecorder` returns SILENT
while he is still doing the arithmetic. `engine/turn.py` then speaks the greeting — "What's
up LB?" — into the middle of his working, and a second silence ends the turn with nothing
heard, which does not extend the conversation window, which drops him to `resting_state`
with the quiz still logically open. One pause, and the machine interrupts, gives up, and
locks the door behind it.

## Why a generous number is free

**A wait budget is not spent unless it is needed.** `UtteranceRecorder._step` only returns
SILENT at this deadline if no voice ever started; the moment he speaks, `hangover_s` takes
over and this number stops mattering. Thirty seconds on a multiple-choice question he answers
in three costs exactly nothing.

That is also why there is ONE number here and not one per question kind. The obvious
refinement is a longer wait for `numeric` than for `mcq`; it is refused because
`quiz_bank.infer_kind` is a heuristic, and a maths question misfiled as `prose` would
silently lose its thinking time with nothing in the log to say why. There is no trade to
optimise, so there is nothing to buy by taking the risk.

30.0 is a first estimate and this comment says so rather than pretending otherwise. The
number that replaces it is ALREADY BEING RECORDED: `audio/listen.py` logs `waited %.2fs` on
every capture, so a session's real think-time distribution can be read straight out of
`data/oddball.log`. Replace this with the 95th percentile of that once a session exists.

Set to 0 to switch the quiz budget off entirely — quiz turns then get the ordinary 1.5s,
which is the behaviour up to 2026-09-06.
    quiz_wait_s = 30.0

And the hard cap on one spoken answer. 45s is about 110 words at Piper's measured 160 wpm —
far more than any answer he has given, and still a hard stop.

**Why 45 and not `dictation_max_s`'s 90.** The dictation cap is raised for ONE TURN, opened
by LB himself one utterance earlier: "A television cannot open a note draft." Quiz mode is
not a turn, it is a MODE — this cap stays raised for every turn of the session, which may be
twenty minutes. That is a genuinely weaker safety story than dictation's and it is written
down here rather than discovered later. What bounds it is not this number, it is
`[quiz] idle_turns`: a forgotten session with a television in the room leaves quiz mode after
four silent turns instead of recording all afternoon.
    quiz_max_s = 45.0

    [quiz]
How the quiz waits. Added 2026-09-06, and every key here answers the same sentence from LB:
*"i need him to take on a different persona so he can wait for my answers especially if its
math i need time to answer the question."*

The listen BUDGET lives in [listen] as `quiz_wait_s` / `quiz_max_s`, because those set the
recorder. These three set what he DOES with the time.

Nothing is graded until LB says so. His choice, given three options and picked deliberately:
he asks for the question, works it out for as long as he wants, and then says "my answer is
2x" or a bare "ready" — and only then is anything marked.

What this buys: a pause is never mistaken for an answer, and muttering through a derivation
out loud ("okay so one over 4.7k plus one over 4.7k...") is not marked as one either.

What it costs, and it is the reason `nudge_after_ignored` exists: he MUST say the phrase, and
`base.en` must hear it. A mangled "my answer is" leaves him repeating himself into a machine
that will never mark him. See `engine/core._QUIZ_COMMIT_CARRY`.

Set to false to restore the behaviour up to 2026-09-06, where the next thing he says after a
question is graded as the answer to it, whatever it was.
    commit_required = true

Consecutive turns that hear NOTHING AT ALL before the session gives up and leaves quiz mode.

At `quiz_wait_s = 30` this is about two minutes of complete silence. That is a hard question
he is still working on, not an abandoned room — and any utterance at all resets it, including
one that was ignored as thinking-aloud, because a man muttering is a man still there.

**This is the bound on the open microphone**, and it is the honest cost of `commit_required`.
Waiting until he says he is ready means waiting, and waiting means listening. `quiz_max_s`
caps any single recording at 45s; this caps how many times in a row he will re-open for one.
Four, not one, because the whole complaint was a machine that gave up too early.

Set to 0 to never give up, which leaves quiz mode running until he says "exit quiz" or the
wake word. That is legal and it is not recommended.
    idle_turns = 4

Utterances treated as thinking-aloud before he reminds LB of the commit phrase, once.

The trap this exists to spring: `commit_required` means an utterance that carries no commit
phrase is IGNORED, so a transcription that turns "my answer is" into something else leaves
him answering into a void with no feedback at all. After this many, he says "Say 'ready' when
you have it" — once, not every time.

Three, not one. Interrupting a man muttering through a derivation is the exact behaviour this
whole change exists to remove, and one stray phrase is not evidence of anything.
    nudge_after_ignored = 3

    [stt]
===================================================================================
tiny.en -> base.en on 2026-08-28. EVERYTHING BELOW THIS BLOCK IS SUPERSEDED — it is
kept because it argues for tiny.en on a machine that no longer exists, and because
it names in advance the exact condition that has now been met.

It said: *"Measured on SYNTHESISED speech, not on LB's voice. If he is misheard in
practice, switch to base.en and accept a slower turn; it is one word."*

He is misheard in practice. `captures/` holds "sync my schedule" said SIX times over
two days and transcribed by tiny.en as "sink my schedule" (x3), "i think my
schedule" (x2) and "sick mass schedule". None of those spellings is in
`route_hint._SYNC`, so **none of the six reached ACADEMIC**. The feature was not
degraded, it was not working at all, and LB kept repeating himself.

Re-measured on HIS 27 recordings, on this workstation (int8, 4 threads, Ryzen 7
5700X). Scored on where the transcript ROUTES, which needs no ground truth:

median   worst    "sync my schedule"   all known intents   false routes
tiny.en     0.29s   1.99s          0 / 6                8 / 14              0
base.en     0.57s   2.63s          3 / 6                9 / 14              1
small.en    1.76s   4.63s          4 / 6               11 / 14              1

**The latency argument below is dead.** It said tiny.en "is the ONLY one that fits
PLAN.md's under-2s turn". On this box base.en runs in 0.57s — faster than tiny.en
managed on the Pi (1.05-1.40s). All three fit. The number that chose the model was a
property of the Cortex-A76, and the Cortex-A76 is retired.

WHAT THIS COSTS, stated rather than discovered later — base.en is not a clean win:
"thank you"          -> "Okay."     loses a free social ack
"can you save a note -> "can you say the note"   loses one of the two note clips
"So."                -> "That's all."           A FALSE DISMISSAL. 1 of 7 noise
clips ends the conversation. This is the real cost, it is
shared with small.en, and it is not cheaply fixable: a
minimum-duration guard was investigated and refused,
because every recording is 2.4-4.4s and 2.0s of that is
`listen.hangover_s` silence — the length of a recording
says nothing about the length of the speech in it.

small.en is the accuracy winner and is NOT chosen: 1.76s median and 4.63s worst
spends the whole turn budget on transcription alone, before routing, the agent, or
~0.4s of Piper. It is now *possible* on this hardware in a way it never was on the
Pi, which is worth knowing; it is not affordable.

Revert with one word. media/data/2026-08-28-stt-tiny-vs-base.csv holds every
transcript, media/charts/2026-08-28-stt-models.svg is the figure, and
`python media/scripts/measure_stt_models.py` re-runs the whole thing offline.
===================================================================================

"tiny.en" or "base.en". Measured on the Pi (int8, 4 threads), nine synthesised commands:

tiny.en   1.05-1.40s   7/9 exact
base.en   2.03-2.49s   8/9 exact

tiny.en is the default because it is the ONLY one that fits PLAN.md's under-2s turn once
~0.4s of Piper synthesis is added on. Most of what it gets wrong survives the router, which
matches on keywords rather than sentences — its "What is today?" still routes to the date.

Measured on SYNTHESISED speech, not on LB's voice. If he is misheard in practice, switch to
base.en and accept a slower turn; it is one word.
    model = "base.en"

int8 is ~4x faster than float32 on this CPU with no accuracy difference worth the time.
    compute_type = "int8"

The Pi 5 has four cores and the default did not use them.
    cpu_threads = 4

    [speech]
Build-order step 4 — his voice. Local Piper TTS; nothing leaves the machine.
    engine = "piper"

A voice name (looked up in voices/) or a path to a .onnx. Voices are gitignored at ~63MB
each and are re-downloaded in seconds:
python -m piper.download_voices en_US-joe-medium --data-dir voices
Audition candidates with `python audio/say.py "..." --voice NAME --wav out.wav`.
    voice = "en_US-joe-medium"

Output device: "" means the system default. `python audio/say.py --list-devices` lists them.
Prefer a name substring over an index — indices renumber when Bluetooth devices reconnect,
which is what made the microphone silently unusable in step 3.
    device = ""

Playback level, 0..1. Applied to the audio only, never to the mouth envelope, so turning
him down does not make him mumble visually.
    volume = 0.8

How long the microphone stays shut *after* he finishes speaking. It covers the room's
reverberation and the audio still sitting in the card's buffer, both of which outlive the
last sample written. Measured, not guessed — see docs/SPEECH.md.
    gate_tail_s = 0.35

**A press can now land inside this tail, where a spoken wake word never could.** Noted
2026-09-23, during the review of the talk button; judged and not changed.

`turn_finished` returns him to the resting state the moment `Turn._say` exits, which
re-enables the talk button — but `MicGate.speaking` reopens the microphone `gate_tail_s` LATER,
and while the gate is shut `_listen_thread` drops each frame before it reaches even the 0.4s
pre-roll. So a question begun inside that window loses its first syllables outright.

It was unreachable before. The wake path put ~1s of wake phrase over the tail, and conversation
mode re-armed a capture from inside the turn. Press-to-talk is the first way in that can be
used within 350ms of his last word.

**Left at 0.35 because the press itself is slower than the window.** Reaching for the button
and clicking it is mouse travel plus a click — comfortably past 350ms from the last sample of
his answer. Lowering this instead costs the thing it exists for: he hears his own voice, and
`audio/gate.py` is the only reason he does not answer himself.

If a first word ever does go missing right after an answer, this is the knob — and the honest
fix is to keep the button disabled until the gate actually reopens, not to shorten the tail.

Output latency the sound card does NOT report, in milliseconds, added to what PortAudio
says when deciding how far to delay his mouth behind the audio.

This exists for Bluetooth. A2DP buffers 150-250ms downstream of everything PortAudio can
see — on the Pi, with the Bose connected, PortAudio reports 20ms and is wrong by an order
of magnitude. Leave it at 0 for wired or HDMI output; raise it until his lips line up.
Set it too high and his mouth lags the words instead, which looks equally wrong.

CHECKED 2026-08-15 and deliberately left at 0. `wpctl status` on the Pi shows exactly one
sink — `Built-in Audio Digital Stereo (HDMI)`, marked default. The Bose is PAIRED but NOT
CONNECTED, so nothing is going over A2DP and there is no buffer to compensate for. Raising
this now would CREATE the lag it exists to remove.

docs/STATE.md said this value was "now wrong" because the Bose had reconnected. It had since
dropped. **The right value depends on which sink is live, and nothing detects that** — so if
lip-sync ever looks wrong, check the sink before touching the number:

ssh oddball-pi 'XDG_RUNTIME_DIR=/run/user/$(id -u) wpctl status | grep -A3 Sinks:'

HDMI or USB -> 0. Bose connected -> start at 200 and tune by watching his mouth.
    output_latency_ms = 0

Silence written BEFORE the first real sample, to wake a sink that has gone to sleep.

PipeWire suspends an idle output node. Measured on the Pi 2026-08-15 with `pw-dump`, with
nothing playing:

node: alsa_output.platform-107c701400.hdmi.hdmi-stereo    state: "suspended"

Resuming that node swallows the start of whatever arrives, and LB heard it exactly that way:
**"mr odd ball speaks the beginning is inaudible"** — the first word clipped on every reply,
and worst after a pause, which is when the node has had time to suspend.

200ms is the wake-up paid where nothing is lost. It does NOT delay his mouth: audio/say.py
writes this silence before on_start(), so the animation still begins on the first real
syllable. It DOES add 200ms to every reply, which is the honest cost.

Set it to 0 for a sink that never suspends. Raise it if the first word is still clipped.
    prime_ms = 200

What he says when woken AND you then say nothing for listen.wait_s. He does not greet you
if you carry straight on ("Hey Mr Odd Ball, what time is it?") — his face is the
acknowledgment, and the mic is muted while he talks, so greeting unconditionally made a
single-breath command impossible. One is chosen at random, so he is not a parrot.

Careful: anything here is played through a speaker his own microphone can hear. A line
containing his wake phrase would put him in a loop, and the gate is what stops that —
tools/verify_speech.py scores every line against the live wake model and fails if one
would wake him.
    greeting = [
        "What's up LB? What can I do for you?",
    ]

    [hud]
The rig connects here. Loopback only: nothing about this should be reachable off-box.
    host = "127.0.0.1"
    port = 8765

The file-upload endpoint — the other end of the paperclip in the chat panel. It has to be a
SECOND port and cannot share 8765: that port is served by `websockets`, whose process_request
hook is handed a request with headers and no BODY, so a POST body is unreadable there.
engine/server.py has the full argument.

8766 is deliberately skipped — that is `tools/face_stage.py`'s documented port, and a stage
has to be able to run beside the live assistant.

The rig hardcodes 8767 as its default and takes `?up=host:port` as an override, so changing
this means changing the URL the rig is opened with too.
    upload_port = 8767

## requirements.txt

LOWER BOUNDS, NOT PINS — the same convention the assistant half already used.

These were `~=` pins copied from a Windows environment where the packages were already
installed in a mutually compatible set. On a FRESH aarch64 venv that set is unreachable:
pinning langchain-core to ~=1.5 while langchain-community and langchain-google-genai each
constrain it from opposite directions gave pip a ResolutionImpossible, and its error named
langchain-core, which resolves fine on its own. An hour of the Pi bring-up went into that.

A pin that only works on the machine it was captured on is not a pin, it is a snapshot. Let
pip solve it, and pin exactly only if the two boxes ever actually disagree.


                                     # Declared 2026-08-28, after tools/verify_agents.py caught
                                     # it IMPORTED BUT NOT DECLARED. It was already installed
                                     # here — transitively, by chance — so nothing failed
                                     # locally and a fresh clone would have died on import.
                                     # Same class as pypdf at the bottom of this file.

The assistant half — wake word, ears, voice, face. Merged from mroddball89/mr-odd-ball-ai.

Lower bounds rather than pins, matching that repo: built against Python 3.12.10 on Windows
and 3.13.5 on the Pi.

TWO THINGS THAT ARE NOT IN THIS FILE and are not optional on the Pi:

  sudo apt install libportaudio2 pipewire-alsa
  pip install --no-deps "openwakeword>=0.6.0"

`pipewire-alsa` is the one that is easy to miss: PortAudio speaks ALSA, and without that
plugin ALSA has no route to the PipeWire sink the Bluetooth speaker lives on — playback
"succeeds" into the HDMI card while the speaker sits silent.

`--no-deps` because openWakeWord declares tflite-runtime as a hard dependency on Linux, and
tflite-runtime publishes no wheels for Python 3.12+, so pip refuses to install it at all on
the Pi. We never load tflite — config/oddball.toml sets framework = "onnx" on both boxes.
Its real dependencies are listed at the bottom, which is what makes the flag safe.
=======================================================================================

=======================================================================================
Gesture approval. Added 2026-08-21.

There was briefly a `fastapi` / `uvicorn` / `pywebview` block here, for a floating avatar
window. It is gone: the rig in hud/face-preview.html already renders the character, so the
ball was a second copy of him sitting in the corner of his own desktop (D17). The rolling
and bouncing now animate the real face and need no new dependency at all.
=======================================================================================

Gestures — REMOVED 2026-08-29, along with mediapipe and opencv-python.

The camera pointer and the thumbs-up approval gate are gone. LB's call, and the reason is
worth keeping: approval by voice already worked, so the camera was a second way to say a
word he could already say — and it charged for the privilege. On 2026-08-29 at 19:52 a
launch approval waited `gesture read timed out after 20s` on a box with no webcam attached,
then completed the moment he said "Yes".

What went with them: tools/gesture_control.py, tools/gesture_pointer.py, tools/win_input.py
(the virtual mouse), their two harnesses, the live tester, and models/hand_landmarker.task
(7.8 MB, gitignored, re-fetchable from the MediaPipe URL in git history).

The Pi-era measurement that justified a 400 MB sidecar venv — mediapipe 1.0.1 SIGKILLing at
XNNPACK on py3.13, 0.10.18 working on py3.12 at 88 ms/frame, 0.10.20+ publishing no aarch64
wheel — is preserved in git history and in docs/DECISIONS.md. It is no longer a dependency
question, because there is no longer a dependency.

The charts and CSVs in media/ STAY. A feature that was built, measured and then removed is
the most useful thing in the repo to have measured, and media/data/2026-08-22-gesture-*.csv
is what makes the removal an argument rather than an opinion.

It is ~150 MB, which is the single largest thing in this file, and on the Pi that trade
could never have been made. It is the first place the new hardware actually bought something.

This replaces GTK4 + WebKitGTK, which was never a pip dependency at all — it was
`sudo apt install gir1.2-gtk-4.0 gir1.2-webkit-6.0 libwebkitgtk-6.0-4 python3-gi`, because
PyGObject is a system package on Debian and building it from source on the Pi is a fight
nobody needs. On Windows there is no system package and no fight; it is a wheel.

## requirements-rag.txt

Everything here exists to answer questions from PDFs LB uploaded himself — firmware
questions grounded in his datasheets, and coursework questions grounded in his syllabi.
Both live in the same Chroma store under separate collections; see tools/vector_db.py.


`sentence-transformers` pulls **torch**, which on aarch64 is a multi-gigabyte wheel and a
slow install on an SD card. Measured 2026-08-19: importing `agents/firmware_agent.py` pulled
torch and transformers into memory before this split, for a retriever that returns None
until PDFs have been ingested — paying the whole cost for none of the benefit.


## THE CPU INDEX IS NOT OPTIONAL — measured 2026-08-21

`sentence-transformers` -> `torch`, and on Linux/aarch64 the default PyPI torch is the
CUDA-linked build. It drags the entire NVIDIA stack onto a Raspberry Pi 5, which has no
NVIDIA GPU and never will. From `pip install --dry-run` on the Pi itself:

  nvidia-* wheels + triton (12 measured)     2,377 MB
  torch (PyPI, CUDA-linked)                    427 MB
  ...plus cuda-toolkit, cuda-bindings, nvidia-cuda-cupti/runtime/cufile/nvjitlink/nvtx

Roughly 3.3 GB downloaded and 6 GB+ unpacked onto an SD card, for silicon that is not in the
machine. The CPU index resolves for this exact platform (cp313 / aarch64 / Python 3.13.5):

  torch-2.13.0+cpu-cp313-cp313-manylinux_2_28_aarch64.whl     155 MB
  Would install: Jinja2, MarkupSafe, networkx, torch+cpu      <- zero nvidia packages

**155 MB against 2,804 MB.** The `--extra-index-url` below is what buys that, and it is why
this file must be installed with `-r`, never by naming the packages by hand.

The check that proves it worked is NOT the version string — it is the absence of the wheels:

  ls venv/lib/python3.13/site-packages | grep -c nvidia      # must be 0

A `+cpu` torch with CUDA wheels beside it means the index was ignored and the 2.4 GB landed
anyway.

NOT DONE, and worth its own decision: onnxruntime is ALREADY installed on the Pi for the wake
word and Piper, and Chroma ships an ONNX build of the same all-MiniLM-L6-v2 model — so torch
could be dropped entirely. That changes tools/vector_db.py's embedding path and needs its own
re-verification. Tracked in tasks/todo.md.

## Order of operations on the Pi

  1. Get him talking on requirements.txt alone.
  2. Put datasheet PDFs under data/ (subdirectories are fine, the loader recurses), and
     syllabus PDFs under data/academic/ — that one directory is kept OUT of the datasheet
     collection, so a syllabus can never be cited as a datasheet.
  3. pip install -r requirements-rag.txt   # DETACHED — see docs/DEPLOY.md
  4. python tools/vector_db.py           # builds chroma_db/, both collections
  5. python tools/academic_calendar.py   # syllabi -> academic_calendar.json. Needs a key;
                                         # costs one API call per syllabus file, once.

The embedding model itself is ~90MB and downloads on first use, then runs locally forever.
Nothing here talks to a paid API.

## config/start_oddball.bat

 That was the fix attempted on the Pi and it is not the fix. Port 8765 binds only after
 faster-whisper has loaded, which is seconds of variable
 work, so any sleep is either too short (and the face shows a connection error) or too
 long (and he is late for no reason). `hud/float.py::_keep_trying()` retries the page load
 forever with backoff and is the actual answer. It survived the port for this reason.


This was NOT the case in the first
version and it cost a real diagnosis:

  `pythonw.exe` has no console, so its stdout and stderr handles are invalid unless they
  are redirected somewhere. And a redirection written on a `start` line binds to `start`
  itself, not to the process it launches. So `main.py` exited on the missing-API-key check
  - printing a perfectly good multi-line explanation - and NOT ONE BYTE of it was written
  anywhere. The observable symptom was: the face is on screen, the assistant is not, and
  the log contains only this script's own header.

  That is the worst shape a startup failure can have. The program said exactly what was
  wrong and the plumbing threw it away.


`--log ""` and NOT a missing --log. Two writers were opening one file: this line passed
`--log <path>` AND redirected stdout to that same path, so `run_voice`'s FileHandler lost
the race and warned "could not open the log file ... Permission denied" at every single
start-up. Harmless in itself - the redirect below still captured everything - but it meant
the log was always the CONSOLE format, with no logger names, which is why log parsers cannot
rely on one.

**Deleting `--log` would have been worse, not neutral.** It DEFAULTS to "oddball.log", a
relative path, and this script has already pushd'd to %REPO% - so the FileHandler would
have succeeded against a SECOND file at %REPO%\oddball.log, and the timing lines would
have gone there while everything else went to data/. Two logs disagreeing is worse than
one log missing a column. `""` is the documented way to switch the handler off; see the
--log help text in engine/run_voice.py.


On the Pi this same line
in a .desktop file needed quoting for the same reason and for a different parser, which is
a good sign that the quoting is real and not superstition.

## FRAMELESS AND TRANSPARENT - and on Windows you cannot have both of those and a title
## bar. Measured 2026-08-26.

This was briefly decorated, to give LB a normal window he could move and resize after he
reported being unable to type. The typing turned out to be a separate bug entirely
(WS_EX_NOACTIVATE - see hud/float.py), and fixing THAT is what made this configuration
possible: the frameless window can be clicked into and typed in now.

The decorated version was then measured and could not be kept, because it was not
transparent:

  decorated  + --transparent  ->  WS_EX_LAYERED False   (NOT transparent)
  frameless  + --transparent  ->  WS_EX_LAYERED True    (transparent)

A native title bar means a standard window frame, and Windows will not composite a
layered translucent client area behind one. Qt does not work around it and neither
should this file. So it is one or the other, and transparency is the one LB asked for.

