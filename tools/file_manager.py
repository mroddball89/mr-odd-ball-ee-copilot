#!/usr/bin/env python3
"""
Module:  file_manager.py
Purpose: Empty `data/inbox/` — file what LB uploaded, and rebuild whatever index it feeds.
Author:  LB
Date:    2026-08-23

    python tools/file_manager.py --list                       # what is waiting
    python tools/file_manager.py --file syllabus.pdf --as academic
    python tools/file_manager.py --file amp.kicad_sch --as schematic --project amp_board

`engine/server.py` receives a file from the paperclip in the chat panel and drops it in
`data/inbox/`. Everything after that is these tools, bound to the agents — so the sorting is a
decision Mr Odd Ball makes out loud, and LB can disagree with it in the same sentence.

## Three destinations, and what each one costs

    academic     -> data/academic/           stored only — nothing reads it (D23)
    datasheet    -> data/<folder>/           rebuild the vector store
    schematic    -> data/projects/<project>/ nothing, unless it brought a PDF with it

Only the datasheet path indexes anything now. Deadlines come from Canvas, and the syllabus RAG
that answered policy questions was removed at LB's request.

`tools/kicad_parser.py` reads `.kicad_sch` and `.kicad_pcb` live off the disk, so a schematic is
usable the instant it is moved. A PDF is not: nothing in this repo can read a PDF except through
the vector store, so a PDF landing anywhere under `data/` means an index rebuild.

## The rebuild does NOT run inline, and that is the load-bearing decision here

`tools/vector_db.build_vector_database()` imports `langchain_huggingface`, which imports **torch
and transformers**, and then re-embeds every page under `data/`.

**Measured on the Pi 2026-08-23: 11.4 s before a single chunk is embedded**, then 14.4 ms per
chunk — `import torch` 2.1 s, `import langchain_huggingface` 1.3 s, and 8.0 s loading
`all-MiniLM-L6-v2` off local disk. The first rebuild after a reboot pays ~2 s more for a cold
page cache. `media/data/2026-08-23-index-rebuild-familyhub.csv`.

That fixed toll is paid however small the upload, and the per-chunk part multiplies by **the
whole corpus** rather than by the new file, because `build_vector_database()` rebuilds the
datasheet collection from scratch. So the first datasheet costs ~15 s and the fiftieth costs a
great deal more, which is why nothing here promises LB a duration.

These tools are called from inside an agent turn. Even the 11.4 s floor is a face frozen in the
`thinking` pose with the microphone shut and an LLM call waiting underneath it — and it only
grows, because it is the whole corpus being re-embedded. `run_voice.py`'s idle timer would
eventually drop him to `sleeping` mid-work, which is the exact shape of the bug `engine/turn.py`
documents at its permission gate ("he falls asleep while running a command").

Eleven seconds is not the number that was assumed when this was written — "minutes" was, and
every sentence in this repo that said so has been corrected to the measurement. It still settles
the design the same way, which is the useful thing about having measured it: an eleven-second
freeze on every upload is not acceptable either, and the alternative was never in doubt once
there was a number instead of a guess.

So `process_inbox_file` does the part that is instantaneous and always true — the move — and
hands the rebuild to a background thread. **What it returns says which of the two happened**,
and it deliberately does not say how long, because the honest answer depends on how much LB has
uploaded so far. `index_status` is how he answers "is it ready yet".

## A syllabus is stored, not read

Filing one used to do two things: extract its dates with a model, and embed its prose for
retrieval. **Both are gone** — dates come from `tools/canvas_sync.py` (D22) and the academic
RAG was removed entirely (D23). `_file_academic` now moves the file and says so, and requests
no rebuild at all, because `data/academic/` is excluded from the datasheet walk and a rebuild
would re-embed the datasheets for nothing.

The category is kept rather than deleted, and that is deliberate. Without it an uploaded
syllabus has nowhere to go, so it would be filed as a `datasheet` — landing in the one pool the
FIRMWARE agent retrieves from, and grounding a register-level answer in a course outline. A
destination that stores and admits it cannot read is better than no destination at all.
"""

from __future__ import annotations

import logging
import re
import shutil
import threading
import time
import zipfile
from dataclasses import dataclass, field
from io import StringIO
from pathlib import Path

from langchain_core.tools import tool

# The upload endpoint owns two things this module also needs: where the inbox is, and what
# counts as waiting in it. Imported rather than restated — `engine/server.py` is stdlib-only, so
# this costs nothing, and the alternative is two definitions that were already measured
# disagreeing on the Pi. `tools/academic_calendar.py` imports from `engine/` for the same reason.
#
# The fallback is for `python tools/file_manager.py`, which puts `tools/` on `sys.path` and NOT
# the repo root — so this import works when an agent imports the module and fails when the CLI
# runs it. `main()` inserts the root, but that is far too late: module-level imports have
# already run by then. Caught on the Pi, by running the CLI after the deploy.
#
# Guarded rather than an unconditional `sys.path.insert`, so importing this module from an
# agent has no side effect on the interpreter's search path.
try:
    from engine.server import (INBOX_DIR, pending_uploads, safe_segment as _safe_segment,
                               unique_path as _unique)
except ModuleNotFoundError:                                           # pragma: no cover
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from engine.server import (INBOX_DIR, pending_uploads, safe_segment as _safe_segment,
                               unique_path as _unique)

LOG = logging.getLogger("oddball.files")

__all__ = ["INBOX_DIR", "PROJECTS_DIR", "FILE_TOOLS", "FILE_INSTRUCTION",
           "list_inbox", "process_inbox_file", "list_project_files", "index_status",
           "run_file_calls", "file_followup_prompt"]

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = REPO_ROOT / "data"

# Anchored to the repo, not to the working directory — a systemd unit starts from its own
# WorkingDirectory, and `Path("data")` would put these somewhere else there. Same reasoning as
# `HUD_DIR` in orchestrator/hud_bridge.py and `VAULT_DIR` in tools/knowledge_vault.py.
#
# `INBOX_DIR` is NOT redefined here — it is imported from `engine/server.py` above, because the
# endpoint that writes into it and the tool that empties it must not be able to disagree about
# where it is. These two are this module's alone: nothing else writes them.
ACADEMIC_DIR = DATA_DIR / "academic"
PROJECTS_DIR = DATA_DIR / "projects"

# Where an uploaded practice paper lands. The PDF is KEPT after its questions are parsed out —
# `tools/quiz_bank.py` stores the question text, not the paper, and LB will want to look at the
# original when he disagrees with an answer. Every question carries its source filename and page
# so that lookup is a ten-second job.
QUIZ_PDF_DIR = DATA_DIR / "quiz_pdfs"

# Where a datasheet goes when the model does not name a folder. `data/` already holds
# `arduino/`, `espressif/`, `raspberry_pi/` and `sensors/`, and the prompt below lists them so
# the model can pick one — this is the fallback for a part that fits none of them.
DEFAULT_DATASHEET_FOLDER = "datasheets"

# What a KiCad-shaped file is, for the "this obviously belongs in a project" guess in
# `list_inbox`. Imported nowhere else — `tools/kicad_parser.py` owns the two it can PARSE, and
# this is the wider set that belongs beside them in a project folder.
_PROJECT_SUFFIXES = frozenset({".kicad_sch", ".kicad_pcb", ".kicad_pro", ".kicad_prl",
                               ".net", ".zip"})

# One safe path segment. Everything else becomes an underscore, so a project name chosen by a
# model cannot walk out of `data/projects/`. Same rule as tools/knowledge_vault._safe_segment.

# Zip guards. A gerber bundle is a few dozen small files; these bounds are two orders of
# magnitude above that and exist to make a zip bomb a sentence rather than a full disk.
_MAX_ZIP_MEMBERS = 2000
_MAX_ZIP_BYTES = 256 * 1024 * 1024


def _slug(text: str) -> str:
    """Lowercase alphanumerics only, so 'the Amp Board.pdf' and 'amp_board' compare equal.

    He is voice-first, and a filename read back by Whisper keeps none of its punctuation. Same
    function, for the same reason, as `tools/kicad_parser._slug`.
    """
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


# Categories the model may pass, and the one word each maps to. A family rather than one exact
# string for the same reason `engine/quiz_session._QUIZ_EXITS` is a family: the model will say
# "syllabus" where the prompt said "academic", and refusing that is a tool that does not
# trigger for a reason nobody can see.
#
# Keys are SLUGGED at build time, because the lookup slugs what the model sent — and the
# harness caught `project_file` failing for exactly that reason: it is a word the prompt offers
# by name, `_slug` turns it into `projectfile`, and the literal key with the underscore in it
# could never be hit. A lookup table whose keys are not in the form the lookup uses is a table
# with silent holes in it.
_CATEGORIES = {_slug(word): key for word, key in {
    "academic": "academic", "syllabus": "academic", "syllabi": "academic",
    "course": "academic", "coursework": "academic", "class": "academic",
    "datasheet": "datasheet", "datasheets": "datasheet", "component": "datasheet",
    "part": "datasheet", "reference": "datasheet", "manual": "datasheet",
    "schematic": "schematic", "project_file": "schematic", "project": "schematic",
    "projectfile": "schematic", "pcb": "schematic", "board": "schematic",
    "kicad": "schematic", "gerber": "schematic",
    # The fourth destination, added 2026-09-02. A practice exam is not a syllabus and not a
    # datasheet, and before this it had to be filed as one of them — which meant a calculus
    # paper landing in `data/academic/` unread, or worse, in the pool the FIRMWARE agent
    # retrieves from. The spellings are wide for the reason the others are: the model will say
    # "practice exam" where the prompt said "quiz".
    "quiz": "quiz", "quizzes": "quiz", "practice": "quiz", "practicequiz": "quiz",
    "practiceexam": "quiz", "practicetest": "quiz", "exam": "quiz", "test": "quiz",
    "questions": "quiz", "questionbank": "quiz", "qanda": "quiz", "flashcards": "quiz",
    "studyguide": "quiz", "reviewquestions": "quiz", "problemset": "quiz",
}.items()}


# ---------------------------------------------------------------------------------------
# Which project a board file belongs to
# ---------------------------------------------------------------------------------------
#
# 2026-08-29: LB uploaded three schematics in four minutes and got three folders —
#
#     data/projects/ESP32/                                 esp32devkitv1_schematics.pdf
#     data/projects/Schematic__ESP32 Development Board_V2/ ...the same board family
#     data/projects/arduino-uno-schematic/                 arduino-uno-schematic.pdf
#
# The model named a project once out of three, and the other two fell to "name the folder
# after the file", which is what `_file_schematic` did when `project` came back empty. That
# default is the bug: a filename is not a project name, and two exports of one board are two
# filenames. The result is a projects tree that grows a folder per upload and can never
# answer "show me everything for the ESP32".
#
# So an unnamed file is filed under the BOARD it names, and a board that already has a folder
# reuses it.
#
# **Longest match first, and that ordering is load-bearing.** "arduinouno" has to be seen
# before "arduino" and "esp32cam" before "esp32", or every board in a family collapses into
# the family name and an ESP32-CAM doorbell lands in with a DevKit.
_BOARD_FAMILIES: tuple[tuple[str, str], ...] = (
    # Espressif. The bare "esp32" is LAST of its group on purpose.
    ("esp32cam", "ESP32-CAM"), ("esp32s3", "ESP32-S3"), ("esp32s2", "ESP32-S2"),
    ("esp32c6", "ESP32-C6"), ("esp32c3", "ESP32-C3"), ("esp8266", "ESP8266"),
    ("esp32", "ESP32"),
    # Arduino. Same rule: the model name before the brand.
    ("arduinonanoevery", "Arduino Nano Every"), ("arduinonano", "Arduino Nano"),
    ("arduinouno", "Arduino Uno"), ("arduinomega", "Arduino Mega"),
    ("arduinoleonardo", "Arduino Leonardo"), ("arduinomicro", "Arduino Micro"),
    ("arduinodue", "Arduino Due"), ("arduino", "Arduino"),
    # Raspberry Pi. "pico" is its own board and must not be swallowed by "raspberrypi".
    ("raspberrypipico", "Raspberry Pi Pico"), ("rpipico", "Raspberry Pi Pico"),
    ("rp2040", "RP2040"), ("raspberrypi5", "Raspberry Pi 5"),
    ("raspberrypi4", "Raspberry Pi 4"), ("raspberrypizero", "Raspberry Pi Zero"),
    ("raspberrypi", "Raspberry Pi"),
    # The rest of what turns up on LB's bench.
    ("atmega328", "ATmega328"), ("atmega", "ATmega"), ("attiny", "ATtiny"),
    ("stm32", "STM32"), ("msp430", "MSP430"), ("nrf52", "nRF52"), ("teensy", "Teensy"),
)


def board_family(text: str) -> str:
    """The board `text` names, or "" when it names none.

    Matched on the slug, so "esp32devkitv1_schematics", "Schematic__ESP32 Development Board_V2"
    and "ESP32" all reduce to the same answer — which is the whole point, since those were the
    three spellings that produced three folders.
    """
    slug = _slug(text)
    if not slug:
        return ""
    for needle, name in _BOARD_FAMILIES:
        if needle in slug:
            return name
    return ""


def _existing_project(candidate: str, by_family: bool) -> str:
    """An existing folder under `data/projects/` that `candidate` means, or "".

    Args:
        candidate: the folder name being proposed.
        by_family: also match on board family, not just on an equal slug.

    `by_family` is False when the MODEL named the project explicitly, and that asymmetry is
    deliberate. An explicit name is an instruction: if it says "ESP32 Buzzer Rig" it gets
    "ESP32 Buzzer Rig", even with an "ESP32" folder sitting next to it. Family matching exists
    to clean up the case where nobody named anything, which is where the mess came from.
    """
    want = _slug(candidate)
    if not want:
        return ""
    try:
        existing = sorted(d for d in PROJECTS_DIR.iterdir() if d.is_dir())
    except OSError:
        return ""

    for directory in existing:
        if _slug(directory.name) == want:
            return directory.name
    if not by_family:
        return ""

    family = board_family(candidate)
    if family:
        # A folder NAMED for the board beats one that merely mentions it. Without this the
        # answer depends on `sorted()`, and an empty "arduino-uno-schematic/" left behind by a
        # regroup could outrank the "Arduino Uno/" the regroup had just created.
        for directory in existing:
            if directory.name == family:
                return directory.name
        for directory in existing:
            if board_family(directory.name) == family:
                return directory.name
    return ""


def project_folder_for(project: str, source: Path) -> str:
    """The folder under `data/projects/` this file belongs in.

    Args:
        project: what the model passed, often "".
        source:  the file being filed.

    Returns:
        A single safe path component. Never empty.
    """
    named = _safe_segment(project, "") if (project or "").strip() else ""
    if named:
        return _existing_project(named, by_family=False) or named

    candidate = _safe_segment(board_family(source.stem) or source.stem, "project")
    return _existing_project(candidate, by_family=True) or candidate


def regroup_projects(apply_changes: bool = False) -> list[str]:
    """Move existing project folders onto the board-family naming. Returns what it did.

    A dry run by default, because this moves LB's files. Everything it does is a directory
    merge inside `data/projects/`, so undoing it is moving the files back — but he should see
    the list before it happens rather than after.
    """
    lines: list[str] = []
    try:
        folders = sorted(d for d in PROJECTS_DIR.iterdir() if d.is_dir())
    except OSError:
        return ["data/projects/ does not exist yet — nothing to regroup."]

    for folder in folders:
        family = board_family(folder.name)
        if not family or family == folder.name:
            continue
        target = PROJECTS_DIR / family
        if target.resolve() == folder.resolve():
            continue

        moved = [f for f in folder.rglob("*") if f.is_file()]
        if moved:
            lines.append(f"{folder.name}/ -> {family}/  ({len(moved)} file(s))")
        if not apply_changes:
            continue

        target.mkdir(parents=True, exist_ok=True)
        for item in moved:
            shutil.move(str(item), str(_unique(target, item.name)))
        # Only ever remove a directory that is now empty, and only with rmdir, which refuses
        # to do anything else. A recursive delete here would be one bad match away from taking
        # a project with it.
        for directory in sorted((d for d in folder.rglob("*") if d.is_dir()), reverse=True):
            try:
                directory.rmdir()
            except OSError:
                pass
        try:
            folder.rmdir()
        except OSError as exc:
            # Distinguish the two, because they need different things from LB. A folder with
            # files in it is a match this function got wrong; one that is empty and will not
            # go is the repo living under OneDrive, which holds a handle on a synced directory
            # and answers rmdir with WinError 5 indefinitely. Measured 2026-08-29 — it does
            # not clear on retry. Harmless: `_existing_project` prefers the folder NAMED for
            # the board, so an empty leftover never captures a future upload.
            leftover = [f for f in folder.rglob("*") if f.is_file()]
            if leftover:
                lines.append(f"   (left {folder.name}/ — it still has {len(leftover)} file(s))")
            else:
                lines.append(f"   (emptied {folder.name}/, but the directory will not delete: "
                             f"{type(exc).__name__}. Remove it by hand if it bothers you.)")

    return lines or ["Every project folder is already named after its board."]



# ---------------------------------------------------------------------------------------
# The background rebuild
# ---------------------------------------------------------------------------------------

@dataclass
class _IndexState:
    """What the rebuild thread is doing, readable from any thread. See `index_status`."""

    running: bool = False
    started: float = 0.0
    finished: float = 0.0
    ok: bool = True
    detail: str = ""
    jobs: set[str] = field(default_factory=set)


class _Indexer:
    """Runs `vector_db` off the turn path, one rebuild at a time.

    Two properties matter and neither is obvious:

    **Coalescing.** Uploading three datasheets in ten seconds must not queue three full
    re-embeddings of `data/`. A request that arrives while a rebuild is running sets a flag; the
    running thread notices at the end and goes round once more. Three uploads therefore cost at
    most two passes, and the second one sees all three files.

    **Never raising.** This runs on a thread nobody joins. An exception here would be swallowed
    by the interpreter and leave `running` stuck True forever, so every path sets `finished`.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: set[str] = set()
        self._sources: set[str] = set()
        self._thread: threading.Thread | None = None
        self.state = _IndexState()

    def request(self, jobs: set[str], sources: set[str] | None = None) -> None:
        """Ask for `jobs` — only "vectors" today — starting the worker if it is idle.

        Still a SET rather than a boolean. The second job was the deadline extraction, retired
        when Canvas became the source of dates; keeping the shape means the next background
        build is an entry here rather than a rewrite of the coalescing and the status reporting,
        which are the parts that were hard to get right.
        """
        with self._lock:
            self._pending |= jobs
            self._sources |= (sources or set())
            if self._thread is not None and self._thread.is_alive():
                LOG.info("a rebuild is already running — %s will be picked up by it",
                         ", ".join(sorted(jobs)))
                return
            self._thread = threading.Thread(target=self._run, name="reindex", daemon=True)
            self.state = _IndexState(running=True, started=time.monotonic(), jobs=set(jobs))
            self._thread.start()

    def _take(self) -> tuple[set[str], set[str]]:
        with self._lock:
            jobs, sources = self._pending, self._sources
            self._pending, self._sources = set(), set()
            return jobs, sources

    def _run(self) -> None:
        notes: list[str] = []
        ok = True
        try:
            while True:
                jobs, sources = self._take()
                if not jobs:
                    break
                with self._lock:
                    self.state.jobs |= jobs
                if "vectors" in jobs:
                    good, note = self._rebuild_vectors()
                    ok &= good
                    notes.append(note)
                if "syllabus" in jobs:
                    good, note = self._convert_syllabi(sources)
                    ok &= good
                    notes.append(note)
                if "quiz" in jobs:
                    good, note = self._import_quizzes(sources)
                    ok &= good
                    notes.append(note)
        except BaseException as exc:                                   # noqa: BLE001
            # BaseException, not Exception: this thread is the only place these run, and a
            # MemoryError from embedding a 400-page datasheet on a Pi must still clear
            # `running` or `index_status` reports a rebuild that stopped an hour ago.
            LOG.exception("the rebuild thread died")
            ok = False
            notes.append(f"{type(exc).__name__}: {exc}")
        finally:
            with self._lock:
                self.state.running = False
                self.state.finished = time.monotonic()
                self.state.ok = ok
                self.state.detail = " ".join(n for n in notes if n)
            LOG.info("rebuild finished (ok=%s): %s", ok, self.state.detail)

    @staticmethod
    def _capture(fn, *args, **kwargs) -> str:
        """Run a build function, returning what it printed instead of letting it print.

        Both build scripts are `print()`-based CLIs. Left alone, their output interleaves with
        the per-turn timing lines in `oddball.log`, which is a measurement file — and the useful
        half of what they say ("3 page(s) carried NO extractable text") is worth keeping where
        `index_status` can hand it back rather than scrolling past in a journal.
        """
        import contextlib                                             # noqa: PLC0415

        buffer = StringIO()
        with contextlib.redirect_stdout(buffer):
            fn(*args, **kwargs)
        text = buffer.getvalue().strip()
        for line in text.splitlines():
            LOG.info("  %s", line)
        return text

    def _rebuild_vectors(self) -> tuple[bool, str]:
        try:
            from tools.vector_db import build_vector_database         # noqa: PLC0415

            t0 = time.monotonic()
            self._capture(build_vector_database)
            return True, f"Vector store rebuilt in {time.monotonic() - t0:.0f}s."
        except Exception as exc:                                      # noqa: BLE001
            LOG.exception("rebuilding the vector store failed")
            return False, f"The vector store rebuild failed: {type(exc).__name__}: {exc}"

    def _convert_syllabi(self, sources: set[str]) -> tuple[bool, str]:
        """Turn newly filed syllabi into vault notes. One API call per document.

        On the background thread for the same reason the embedding is: it costs a network round
        trip and several seconds, and this is reached from inside an agent turn.

        Named files only — never `convert_all()`. That would re-read every syllabus already on
        disk at one request each against a 20-a-day tier (D3), to learn nothing new.
        """
        try:
            from tools.syllabus_to_vault import SYLLABUS_DIR, convert  # noqa: PLC0415

            t0 = time.monotonic()
            done, failed = [], []
            for name in sorted(sources):
                ok, message = convert(SYLLABUS_DIR / Path(name).name)
                LOG.info("  syllabus: %s", message)
                (done if ok else failed).append(message)

            took = f" in {time.monotonic() - t0:.0f}s"
            if failed and not done:
                # Reported as a FAILURE, not a quiet skip. The most likely cause is an
                # image-only scan, and "nothing happened" is indistinguishable from "it worked"
                # unless somebody says which.
                return False, "Syllabus conversion failed: " + " ".join(failed)
            if failed:
                return True, f"Converted {len(done)} syllabus note(s){took}. " + " ".join(failed)
            return True, f"Converted {len(done)} syllabus note(s) into the vault{took}."
        except Exception as exc:                                      # noqa: BLE001
            LOG.exception("syllabus conversion failed")
            return False, f"The syllabus conversion failed: {type(exc).__name__}: {exc}"

    def _import_quizzes(self, sources: set[str]) -> tuple[bool, str]:
        """Parse newly filed practice papers into the question bank.

        On the background thread for one reason only, and it is not the network: a scanned
        paper goes through `tools/pdf_ocr.py`, which is 2-6 seconds a page with the OCR model
        to load first. That is the same freeze the vector rebuild was moved off the turn path
        to avoid, and this is reached from inside an agent turn in exactly the same way.

        ## The parser runs first, always, and usually that is the end of it

        `tools/quiz_import.py` is regex over extracted text: free, offline, deterministic, and
        auditable against the paper it came from. A practice exam has its questions written
        down, so reading them is the right and the cheap thing, and nothing below changes that.

        ## And when the parser finds NOTHING, one call writes questions instead

        Added 2026-09-09. Reference material — LB's resistor colour-code chart is the case that
        forced it — is excellent revision material containing not one question, so there is
        nothing for a parser to extract and the old behaviour was to file the document and
        report a failure. Twice, silently, into a background job nobody was reading.

        `tools/quiz_generate.py` spends ONE request per document, at filing time, and writes
        what it produces to disk marked `origin="model"`. Asking and marking stay local and free
        forever after — `tools/quiz_grade.py` never needed a model and still does not — so the
        cost is one request per upload rather than one per revision session.

        **Only on an empty parse.** A paper the parser read is a paper whose questions are the
        professor's, and spending a request to second-guess it would be strictly worse: it costs
        quota to replace audited questions with generated ones.
        """
        try:
            from tools.quiz_import import import_pdf                  # noqa: PLC0415

            t0 = time.monotonic()
            # Three outcomes, three lists, and they do not overlap: questions READ off the page,
            # questions WRITTEN because the page had none, and documents that yielded neither.
            # LB is owed a different sentence for each.
            parsed, written, failed = [], [], []
            for name in sorted(sources):
                report = import_pdf(QUIZ_PDF_DIR / Path(name).name)
                LOG.info("  quiz: %s", report.sentence())
                if len(report):
                    parsed.append(report)
                    continue
                # Nothing was written down to read. Write some.
                made = self._generate_quizzes(QUIZ_PDF_DIR / Path(name).name)
                (written if len(made) else failed).append(made)

            took = f" in {time.monotonic() - t0:.0f}s"
            read_count = sum(len(r) for r in parsed)
            if not parsed and not written:
                # A paper that yields nothing is reported as a FAILURE, not a quiet skip. The
                # likely cause is a layout this parser does not read, and "nothing happened" is
                # indistinguishable from "it worked" unless somebody says which — the same
                # reasoning as the image-only syllabus case above.
                return False, ("No questions could be read out of "
                               + ", ".join(r.source for r in failed) + ". "
                               + " ".join(r.sentence() for r in failed[:2]))

            parts = []
            if parsed:
                parts.append(f"Read {read_count} question(s) into the bank{took}.")
            # Named separately from the parsed count, deliberately. "12 questions" and "12
            # questions I wrote myself" are different claims, and the second one is the one that
            # tells LB to go and check them.
            parts.extend(r.sentence() for r in written[:2])
            if failed:
                parts.append("Nothing came out of "
                             + ", ".join(r.source for r in failed) + ".")
            return True, " ".join(parts)
        except Exception as exc:                                      # noqa: BLE001
            LOG.exception("the quiz import failed")
            return False, f"The quiz import failed: {type(exc).__name__}: {exc}"

    def _generate_quizzes(self, path: Path):
        """One document the parser could not read, handed to the generator. Never raises.

        Returns a `GenerateReport` whatever happens, so the caller can sort it into "written" or
        "failed" on its length alone and never has to catch anything itself.
        """
        from tools.quiz_generate import GenerateReport, generate_from_pdf   # noqa: PLC0415

        if path.suffix.lower() != ".pdf":
            return GenerateReport(source=path.name,
                                  note="I only write questions from PDFs.")
        try:
            report = generate_from_pdf(path)
        except Exception as exc:                                      # noqa: BLE001
            LOG.exception("could not generate questions from %s", path.name)
            return GenerateReport(source=path.name,
                                  note=f"Writing questions failed: {type(exc).__name__}.")
        LOG.info("  quiz: %s", report.sentence())
        return report

    def status(self) -> _IndexState:
        with self._lock:
            return _IndexState(running=self.state.running, started=self.state.started,
                               finished=self.state.finished, ok=self.state.ok,
                               detail=self.state.detail, jobs=set(self.state.jobs))


_INDEXER = _Indexer()


# ---------------------------------------------------------------------------------------
# Finding the file the model named
# ---------------------------------------------------------------------------------------

def inbox_files() -> list[Path]:
    """Every file waiting in the inbox, oldest first. Empty when there is nothing there.

    Delegates to `engine.server.pending_uploads`, which owns the definition — including the
    dotfile rule that the first live upload and then the first Pi deploy each caught half of.
    `INBOX_DIR` is passed rather than defaulted so a harness pointing this module at a temporary
    tree still works.
    """
    return pending_uploads(INBOX_DIR)


def _find_in_inbox(filename: str) -> tuple[Path | None, str]:
    """Resolve whatever the model called the file. Returns (path, error-message).

    An exact name wins. Failing that the name is slugged and compared, because the model is
    working from a sentence LB spoke or a filename it half-remembers — and because the exact
    string it was given may have been `data/inbox/foo.pdf` rather than `foo.pdf`.

    Two matches are reported as two matches and never guessed between, for the same reason
    `tools/kicad_parser._search_by_name` refuses to: filing the wrong document is a mistake that
    surfaces days later as an answer about the wrong course.
    """
    waiting = inbox_files()
    if not waiting:
        return None, ("There is nothing in the inbox. Nothing has been uploaded, or it has "
                      "already been filed.")

    raw = (filename or "").strip().strip("'\"").rstrip(".,;:")
    name = raw.replace("\\", "/").split("/")[-1]
    if not name:
        return None, "I need the name of a file in the inbox, and I was given nothing."

    for path in waiting:
        if path.name == name:
            return path, ""

    wanted = _slug(name)
    if not wanted:
        return None, f"{filename!r} is not a filename I can look up."

    hits = [p for p in waiting if wanted == _slug(p.name) or wanted == _slug(p.stem)]
    if not hits:
        hits = [p for p in waiting if wanted in _slug(p.name) or _slug(p.stem) in wanted]

    if len(hits) == 1:
        return hits[0], ""
    if not hits:
        return None, (f"There is no file called {name!r} in the inbox. What is waiting: "
                      + ", ".join(p.name for p in waiting))
    return None, ("That name matches more than one file in the inbox and I will not guess "
                  "between them: " + ", ".join(p.name for p in hits))


def guess_category(path: Path) -> str:
    """The category a filename suggests, or "" when it suggests nothing.

    A hint for the model and for `list_inbox`, never a decision. Filenames are the weakest
    evidence in this repo — `data/sensors/academic_press_sensor.pdf` is the case
    `tools/vector_db.load_pdfs` already had to be fixed for — so this suggests and the model
    (or LB) chooses.
    """
    if path.suffix.lower() in _PROJECT_SUFFIXES:
        return "schematic"
    flat = _slug(path.stem)
    if any(word in flat for word in ("syllabus", "syllabi", "coursesyllabus", "coursepolicy",
                                     "courseoutline", "gradingpolicy")):
        return "academic"
    # ABOVE the course-code rule, and that ordering is load-bearing. "MATH251_practice_final"
    # matches both, and it is a practice paper that happens to name a course — not a course
    # document. Filed as `academic` it would be stored unread; filed as `quiz` its questions
    # are parsed out, which is the whole reason he uploaded it.
    if any(word in flat for word in ("quiz", "practice", "practiceexam", "practicetest",
                                     "exam", "midterm", "finalexam", "reviewquestions",
                                     "reviewsheet", "revision", "questionbank", "flashcard",
                                     "studyguide", "problemset", "worksheet", "testbank",
                                     "sampleexam", "pastpaper", "pastexam", "mockexam")):
        return "quiz"
    if re.search(r"(?<![a-z])(ece|eee|phys|math|cs|ee)\d{2,4}(?![a-z])", flat):
        return "academic"
    if any(word in flat for word in ("datasheet", "reference manual", "referencemanual",
                                     "usermanual", "appnote", "applicationnote")):
        return "datasheet"
    if any(word in flat for word in ("schematic", "gerber", "pcb", "layout", "bom")):
        return "schematic"
    return ""


# ---------------------------------------------------------------------------------------
# Moving it
# ---------------------------------------------------------------------------------------

def _where(directory: Path) -> str:
    """A directory as a short repo-relative posix path, for saying out loud.

    `relative_to` RAISES when the path is not under the repo, and these tools are called from
    inside an agent turn where a raised exception becomes a spoken traceback. That is not
    hypothetical — `tools/verify_upload.py` points the module at a temp tree, and the first
    version of this line took the whole harness down with a `ValueError` from `pathlib`.
    """
    try:
        return directory.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(directory)


def _move(source: Path, destination_dir: Path) -> Path:
    """Move one file, returning where it landed.

    `shutil.move`, not `Path.rename`: on the Pi `data/` and `/tmp` can be different filesystems,
    and `rename` across one raises `OSError: [Errno 18] Invalid cross-device link` — which would
    surface to LB as "I could not file that" for a reason that has nothing to do with him.
    """
    destination_dir.mkdir(parents=True, exist_ok=True)
    target = _unique(destination_dir, source.name)
    shutil.move(str(source), str(target))
    LOG.info("filed %s -> %s", source.name, target)
    return target


def _extract_zip(archive: Path, destination_dir: Path) -> tuple[list[Path], str]:
    """Unpack a zip into `destination_dir`, refusing anything that tries to leave it.

    A gerber bundle or a zipped KiCad project is useless to `tools/kicad_parser.py` while it is
    still a zip, so this is what makes "upload the board as a zip" work at all.

    `ZipFile.extractall` is not used, and that is the whole reason this function exists. It will
    happily write a member called `../../.ssh/authorized_keys`, and the archive here came off
    the network from a browser. Every member is checked before a byte is written:

    - the name is normalised, and anything absolute or containing `..` is skipped
    - symlink members are skipped, because a symlink is a traversal that passes a name check
    - the member count and the total UNCOMPRESSED size are capped, so a 40 KB zip cannot
      become a full disk

    Returns:
        (written_paths, note) — the note names anything skipped, and is empty when nothing was.
    """
    written: list[Path] = []
    skipped: list[str] = []
    total = 0

    with zipfile.ZipFile(archive) as zf:
        members = zf.infolist()
        if len(members) > _MAX_ZIP_MEMBERS:
            return [], (f"{archive.name} holds {len(members)} entries, and I unpack at most "
                        f"{_MAX_ZIP_MEMBERS}. I have left it as a zip.")

        for member in members:
            if member.is_dir():
                continue
            # The high 16 bits of external_attr are the Unix mode; 0xA000 is S_IFLNK.
            if (member.external_attr >> 16) & 0xF000 == 0xA000:
                skipped.append(f"{member.filename} (a symlink)")
                continue

            parts = [p for p in member.filename.replace("\\", "/").split("/")
                     if p not in ("", ".")]
            if not parts or any(p == ".." for p in parts) or member.filename.startswith("/"):
                skipped.append(f"{member.filename} (points outside the folder)")
                continue

            total += member.file_size
            if total > _MAX_ZIP_BYTES:
                skipped.append(f"everything after {member.filename} (over "
                               f"{_MAX_ZIP_BYTES // (1024 * 1024)} MB unpacked)")
                break

            safe = [_safe_segment(p, "part") for p in parts]
            target = destination_dir.joinpath(*safe)
            # Third check, after normalising and after sanitising each segment. Two guards that
            # both have to fail is the standard this repo already holds itself to in
            # `knowledge_vault._resolve` and `engine/server.save_upload`.
            if destination_dir.resolve() not in target.resolve().parents:
                skipped.append(f"{member.filename} (resolved outside the folder)")
                continue

            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            written.append(target)

    note = ""
    if skipped:
        note = " Skipped " + "; ".join(skipped[:5]) + ("." if len(skipped) <= 5
                                                       else f" and {len(skipped) - 5} more.")
    return written, note


# ---------------------------------------------------------------------------------------
# The tools
# ---------------------------------------------------------------------------------------

@tool
def list_inbox() -> str:
    """
    Lists the files LB has uploaded that have NOT been filed yet (`data/inbox/`).
    Call this when he mentions uploading, attaching or adding a file and you do not know its
    exact name, or when he asks what you have not dealt with yet.
    Takes no arguments.
    """
    waiting = inbox_files()
    if not waiting:
        return "The inbox is empty — nothing is waiting to be filed."

    lines = [f"{len(waiting)} file(s) waiting in data/inbox/:"]
    for path in waiting:
        size_kb = max(1, path.stat().st_size // 1024)
        hint = guess_category(path)
        lines.append(f"  {path.name}  ({size_kb} KB)"
                     + (f"  — looks like a {hint}" if hint else "  — category unclear"))
    return "\n".join(lines)


@tool
def process_inbox_file(filename: str, category: str, project: str = "",
                       folder: str = "") -> str:
    """
    Files ONE uploaded document out of `data/inbox/` and rebuilds whatever index it feeds.
    Use this whenever LB says he has uploaded, attached or added a file.

    `filename`: the file's name as shown by `list_inbox`, e.g. 'ECE350_syllabus.pdf'.
    `category`: one of
        'academic'  — a course syllabus or policy document. It is STORED in data/academic/ for
                      him to open and is NOT read, indexed or searchable. Say so plainly; do not
                      imply you will be able to answer questions about it. His dates come from
                      Canvas instead.
        'datasheet' — a component datasheet, reference manual or application note. Goes to a
                      folder under data/ and becomes searchable by the firmware agent.
        'schematic' — a KiCad file (.kicad_sch, .kicad_pcb, .kicad_pro), a gerber or project
                      zip, or a PDF of a board. Goes to data/projects/, where the hardware and
                      firmware agents can read it.
        'quiz'      — a practice quiz, practice exam, past paper, review-question sheet,
                      problem set, flashcard list or study guide: anything that is QUESTIONS
                      with their ANSWERS. Its questions are parsed out and added to the
                      question bank, so LB can then say "quiz me on calculus". Works for ANY
                      subject he takes, not just engineering — calculus, philosophy, history,
                      chemistry, whatever. Prefer this over 'academic' whenever a file contains
                      questions to be answered rather than course policy to be read.
    `project`: for 'schematic' only — the project folder to put it in, e.g. 'amp_board'.
               Name the BOARD or the build, never the file: two exports of one board belong in
               one folder. Call `list_project_files` first and REUSE an existing folder name
               when the file belongs to a board that is already there. Leave it empty and the
               board is worked out from the filename, which is right more often than a made-up
               name is.
    `folder`: for 'datasheet' only — which folder under data/ to use. The ones that already
              exist are 'arduino', 'espressif', 'raspberry_pi' and 'sensors'. Leave empty for
              'datasheets'. For 'quiz' this is the SUBJECT instead, e.g. 'Calculus II' or
              'Philosophy' — leave it empty unless LB names one, because the subject is worked
              out from the paper itself and that is right more often than a guess.

    If you are not sure which category a file is, ASK LB rather than guessing. Filing a
    document in the wrong place gives him a wrong answer days later.
    """
    source, error = _find_in_inbox(filename)
    if source is None:
        return error

    key = _CATEGORIES.get(_slug(category), "")
    if not key:
        return (f"I do not have a category called {category!r}. It has to be 'academic', "
                f"'datasheet', 'schematic' or 'quiz'. {source.name} is still in the inbox.")

    suffix = source.suffix.lower()
    try:
        if key == "academic":
            return _file_academic(source, suffix)
        if key == "datasheet":
            return _file_datasheet(source, suffix, folder)
        if key == "quiz":
            return _file_quiz(source, suffix, folder)
        return _file_schematic(source, suffix, project)
    except OSError as exc:
        LOG.exception("could not file %s", source)
        return (f"I could not move {source.name}: {type(exc).__name__}: {exc}. It is still in "
                f"the inbox.")


def _file_academic(source: Path, suffix: str) -> str:
    """File a syllabus. It is STORED, not read — nothing indexes or parses it any more.

    No rebuild is requested, and that is not an omission. `data/academic/` is excluded from the
    datasheet walk (`vector_db.EXCLUDED_FROM_DATASHEETS`), so a rebuild would spend the 11.4s
    fixed cost re-embedding the datasheets and do nothing whatever for this file. And the
    exclusion has to stay: without it a course outline lands in the pool the FIRMWARE agent
    retrieves from, and there is no second collection left to catch it.

    The honest sentence is therefore "I have put it somewhere, and I cannot read it." Saying
    anything warmer would be the failure this module's whole prompt block is written against.
    """
    target = _move(source, ACADEMIC_DIR)

    if suffix != ".pdf":
        # Only a PDF can be read. Filed anyway rather than refused — it has nowhere better to
        # go, and the alternative is that it gets categorised as a `datasheet` and lands in the
        # firmware agent's pool.
        return (f"Filed {target.name} to data/academic/ for LB to open. I can only pull course "
                f"policies out of a PDF, so this one is stored and not read.")

    # ONE API call, on the background thread, once per document. Not the RAG that was removed
    # (D23): no collection, no embeddings, no retrieval at question time — the model reads the
    # PDF once and leaves a plain Markdown note in `vault/courses/`, which `read_from_vault`
    # already greps for free. D24.
    _INDEXER.request({"syllabus"}, sources={target.name})
    return (f"Filed {target.name} to data/academic/, and I am reading it now to pull out the "
            f"grading breakdown, the late policy and the office hours into my notes. That is "
            f"running in the background and is not finished yet — use index_status to check. "
            f"Its DUE DATES are not read from it: ask me to sync Canvas for those.")


def _file_quiz(source: Path, suffix: str, subject: str) -> str:
    """File a practice paper and read its questions into the bank.

    The one destination that is neither stored-and-unread (`academic`) nor embedded
    (`datasheet`). Its questions are EXTRACTED — parsed into `data/quiz/<subject>.json` by
    `tools/quiz_import.py` — and the parse is regex over the PDF's own text, so unlike every
    other background job here it costs nothing but wall clock. No model, no quota, no key.

    `folder` is reused as the SUBJECT, so the model can say which class a paper is for. Empty
    is the normal case and the right one: `quiz_import.guess_subject` reads the filename and
    the first pages, and it is right more often than a subject the model invents from a
    filename it half-heard.
    """
    target = _move(source, QUIZ_PDF_DIR)
    where = _where(QUIZ_PDF_DIR)

    if suffix not in (".pdf", ".txt", ".md"):
        # Kept rather than refused, and told plainly. A .docx of questions is a real thing to
        # upload and there is nowhere better for it — but claiming to have read it would be the
        # exact failure `_file_academic` is written against.
        return (f"Filed {target.name} to {where}/. I read questions out of PDFs, .txt and .md "
                f"files, so a {suffix} file sits there for LB to open rather than becoming "
                f"questions I can ask him. Export it as a PDF and upload it again if he wants "
                f"it in the bank.")

    _INDEXER.request({"quiz"}, sources={target.name})
    return (f"Filed {target.name} to {where}/ and I am reading the questions out of it now — "
            f"that is running in the background and is not finished yet. Use index_status to "
            f"check, and then ask to be quizzed on it. Nothing is sent anywhere to do this: "
            f"the questions and answers are parsed on this machine and stored on disk.")


def _file_datasheet(source: Path, suffix: str, folder: str) -> str:
    destination = DATA_DIR / _safe_segment(folder, DEFAULT_DATASHEET_FOLDER)
    target = _move(source, destination)
    where = _where(destination)

    if suffix != ".pdf":
        # Moved anyway rather than refused: a .txt pinout next to the datasheets is a
        # reasonable thing to keep, and saying so is better than putting it somewhere else.
        return (f"Filed {target.name} to {where}/. Only PDFs are indexed, so a {suffix} file "
                f"sits there as a reference for LB rather than something I can search.")

    _INDEXER.request({"vectors"})
    return (f"Filed {target.name} to {where}/. I am rebuilding the datasheet index in the "
            f"background, and it is NOT searchable until that finishes. Use index_status to "
            f"check.")


def _file_schematic(source: Path, suffix: str, project: str) -> str:
    # Named after the BOARD when the model does not name a project, and reusing a folder that
    # already holds that board. See `project_folder_for` for why the filename stopped being
    # the default.
    name = project_folder_for(project, source)
    destination = PROJECTS_DIR / name
    where = _where(destination)

    if suffix == ".zip":
        destination.mkdir(parents=True, exist_ok=True)
        try:
            written, note = _extract_zip(source, destination)
        except (zipfile.BadZipFile, OSError) as exc:
            target = _move(source, destination)
            return (f"{source.name} would not unpack ({type(exc).__name__}: {exc}), so I have "
                    f"put the zip itself in {where}/ as {target.name}.")

        if not written:
            target = _move(source, destination)
            return (f"Nothing in {source.name} could be unpacked safely.{note} I have left the "
                    f"zip in {where}/.")

        source.unlink(missing_ok=True)
        kicad = [p.name for p in written if p.suffix.lower() in (".kicad_sch", ".kicad_pcb")]
        pdfs = [p for p in written if p.suffix.lower() == ".pdf"]
        if pdfs:
            _INDEXER.request({"vectors"})

        headline = (f"Unpacked {source.name} into {where}/ — {len(written)} file(s).{note}")
        if kicad:
            return (f"{headline} It has {', '.join(kicad[:4])} in it, so I can read that board "
                    f"by name now — just call it {name}.")
        return (f"{headline} There is no KiCad schematic or board in it, so I can only tell LB "
                f"what files are there, not what is on them.")

    target = _move(source, destination)

    if suffix in (".kicad_sch", ".kicad_pcb"):
        kind = "schematic" if suffix == ".kicad_sch" else "board"
        return (f"Filed {target.name} to {where}/. I can read that {kind} now — ask me for its "
                f"bill of materials or its layers by calling it {name}.")

    if suffix == ".pdf":
        _INDEXER.request({"vectors"})
        return (f"Filed {target.name} to {where}/. It is a PDF, so I cannot pull a parts list "
                f"out of it the way I can from a .kicad_sch — I am indexing its text in the "
                f"background instead, and that is not finished yet.")

    return (f"Filed {target.name} to {where}/. It sits beside the project for LB to open; I "
            f"read .kicad_sch and .kicad_pcb, and index PDFs, but not {suffix} files.")


@tool
def list_project_files(project: str = "") -> str:
    """
    Lists the design files LB has uploaded to `data/projects/` — his schematics, boards,
    gerbers and board PDFs. Call this when he asks what projects or boards you have, or when
    you need a project's exact name before reading its schematic.
    `project`: one project's name to look inside it, or leave empty to list every project.
    """
    if not PROJECTS_DIR.exists():
        return ("There are no uploaded projects yet. data/projects/ is where a schematic goes "
                "when LB uploads one.")

    # Dotfiles skipped for the same reason as in `inbox_files`: `.gitkeep` is committed so the
    # directory survives a fresh clone, and listing it back to LB as an uploaded design file is
    # a lie about what he has.
    folders = sorted(p for p in PROJECTS_DIR.iterdir()
                     if p.is_dir() and not p.name.startswith("."))
    loose = sorted(p for p in PROJECTS_DIR.iterdir()
                   if p.is_file() and not p.name.startswith("."))
    if not folders and not loose:
        return ("There are no uploaded projects yet. data/projects/ is where a schematic goes "
                "when LB uploads one.")

    wanted = _slug(project)
    if wanted:
        matches = [f for f in folders if wanted in _slug(f.name) or _slug(f.name) in wanted]
        if not matches:
            return (f"I have no project called {project!r}. What I do have: "
                    + ", ".join(f.name for f in folders))
        folders, loose = matches, []

    lines: list[str] = []
    for folder in folders:
        files = sorted(p for p in folder.rglob("*") if p.is_file())
        lines.append(f"{folder.name}/  ({len(files)} file(s))")
        for path in files[:25]:
            lines.append(f"    {path.relative_to(folder).as_posix()}")
        if len(files) > 25:
            lines.append(f"    ... and {len(files) - 25} more")
    for path in loose:
        lines.append(f"{path.name}  (not in a project folder)")

    return "Uploaded design files, under data/projects/:\n" + "\n".join(lines)


@tool
def index_status() -> str:
    """
    Reports whether the background rebuild of the document index has finished.
    Call this when LB asks whether an uploaded file is ready, searchable or indexed yet.
    Takes no arguments.
    """
    state = _INDEXER.status()
    if state.running:
        elapsed = time.monotonic() - state.started
        jobs = " and ".join(sorted(state.jobs)) or "the index"
        return (f"Still rebuilding {jobs} — {elapsed:.0f} seconds so far. Anything uploaded "
                f"since the last rebuild is NOT searchable yet.")
    if not state.finished:
        return ("Nothing has been rebuilt this session. Whatever was indexed before he started "
                "me is still indexed.")

    ago = time.monotonic() - state.finished
    when = f"{ago:.0f} seconds ago" if ago < 120 else f"{ago / 60:.0f} minutes ago"
    verdict = "finished" if state.ok else "FAILED"
    return f"The rebuild {verdict} {when}. {state.detail}".strip()


# ---------------------------------------------------------------------------------------
# Binding these into an agent
#
# Same two names as `tools/knowledge_vault.py` — a tool list and a block of prompt text — so an
# agent picks up the whole capability in two lines and the three agents that have it cannot end
# up describing it three different ways.
# ---------------------------------------------------------------------------------------

FILE_TOOLS = [list_inbox, process_inbox_file, list_project_files, index_status]
_BY_NAME = {t.name: t for t in FILE_TOOLS}

FILE_INSTRUCTION = """

UPLOADED FILES (the paperclip):
LB can upload a file straight into the chat with the paperclip button. It lands in an inbox and
stays there until you file it, so an upload he never hears about is an upload that does nothing.
- When he says he has uploaded, attached or added a file, call `process_inbox_file` with its
  name and a category: 'academic' for a syllabus, 'datasheet' for a component document,
  'schematic' for a KiCad file, a gerber zip or a board PDF, 'quiz' for a practice quiz,
  practice exam, past paper, problem set or review-question sheet.
- Use `list_inbox` first if you do not have the exact filename.
- **A file full of QUESTIONS is a 'quiz', whatever subject it is for.** A calculus practice
  final, a philosophy review sheet, a chemistry problem set — all 'quiz'. Its questions get
  parsed out and he can then say "quiz me on calculus". 'academic' is for course POLICY (a
  syllabus, a grading breakdown) and is stored unread; do not send questions there, because
  nothing will ever read them. The distinction is questions-to-answer versus rules-to-follow.
- Choose the category from the filename when it is obvious. When it is NOT obvious, ask him
  which it is in one short question and file it on his next answer — a syllabus filed as a
  datasheet is a wrong answer about his coursework three weeks later.
- For a schematic, pass a `project` name when LB gives you one, and otherwise name the BOARD
  it is for ('ESP32', 'Arduino Uno') rather than repeating the filename. Check
  `list_project_files` first and reuse a folder that already exists for that board — he asked
  for one folder per board, not one per upload.
- `list_project_files` is how you find out which boards he has uploaded.
- Indexing runs in the BACKGROUND and is not instant. Never tell him a document is searchable,
  and do NOT promise him how long it will take — say it is being indexed, and use
  `index_status` when he asks whether it is ready.
- NEVER claim you have filed something unless the tool actually ran and said so.
"""


def run_file_calls(tool_calls: list[dict]) -> list[tuple[str, str]]:
    """Execute whichever file tools a model asked for.

    Args:
        tool_calls: LangChain's `response.tool_calls` — dicts with "name" and "args".

    Returns:
        One `(tool_name, result_text)` per call that named a file tool, in order. Calls naming
        anything else are skipped, so an agent with its own tools can pass the whole list
        through and handle the remainder itself — exactly as `run_vault_calls` does.
    """
    out: list[tuple[str, str]] = []
    for call in tool_calls or []:
        chosen = _BY_NAME.get(call.get("name", ""))
        if chosen is None:
            continue
        try:
            out.append((chosen.name, str(chosen.invoke(call.get("args", {})))))
        except Exception as exc:                                          # noqa: BLE001
            # The tools themselves never raise; binding the arguments does, when the model
            # invents a field or omits a required one. Logged WITH the arguments the model
            # chose, because "the tool did not trigger" is usually a tool called with a field
            # it does not have, and the sentence below never says which.
            LOG.exception("file tool %s failed to run with args=%r",
                          chosen.name, call.get("args", {}))
            out.append((chosen.name, f"That file tool could not be run: "
                                     f"{type(exc).__name__}: {exc}"))
    return out


def file_followup_prompt(base_prompt: str, results: list[tuple[str, str]]) -> str:
    """The second pass, after `run_file_calls` executed something.

    `knowledge_vault.followup_prompt` does the same job for the vault, and this is deliberately
    not that function with a flag: its closing paragraph is written entirely around notes being
    saved and read back, and pointing it at a filing operation would ask the model to "confirm
    where the note went" about a datasheet. Two short functions that each say the right thing,
    rather than one that says an approximate thing twice.

    The rule about indexing is repeated here because this is the prompt that produces the
    sentence LB actually hears, and "it's indexed" when it is not is the failure that matters.
    """
    block = "\n\n".join(f"`{name}` returned:\n{text}" for name, text in results)
    return (
        f"{base_prompt}\n\n"
        f"FILE TOOL RESULTS — these have ALREADY RUN. Do not call any tool again.\n{block}\n\n"
        "Answer LB now, using only what is above. Say plainly where the file went. If the "
        "result says indexing is running in the background, say it is being indexed and is not "
        "searchable yet — never that it is ready. If the result says the file is still in the "
        "inbox, say so and say what you need from him to file it."
    )


# ---------------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys

    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", action="store_true", help="what is waiting in the inbox")
    ap.add_argument("--projects", action="store_true", help="what is in data/projects/")
    ap.add_argument("--file", metavar="NAME", help="a file in the inbox to process")
    ap.add_argument("--as", dest="category", metavar="CATEGORY",
                    help="academic | datasheet | schematic")
    ap.add_argument("--project", default="", help="project folder, for a schematic")
    ap.add_argument("--folder", default="", help="folder under data/, for a datasheet")
    ap.add_argument("--regroup", action="store_true",
                    help="rename project folders onto their board (dry run)")
    ap.add_argument("--apply", action="store_true", help="with --regroup, actually move files")
    args = ap.parse_args(argv)

    if args.regroup:
        lines = regroup_projects(apply_changes=args.apply)
        print("\n".join(f"  {line}" for line in lines))
        if not args.apply:
            print("\n  Dry run. Add --apply to move them.")
        return 0

    sys.path.insert(0, str(REPO_ROOT))
    # Windows defaults stdout to cp1252, and every sentence this module returns has an em dash
    # in it. Without this the CLI prints mojibake on the box the repo is authored on — the same
    # reconfigure main.py does, and for the same reason.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass
    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    if args.projects:
        print(list_project_files.invoke({"project": ""}))
        return 0
    if not args.file:
        print(list_inbox.invoke({}))
        return 0
    if not args.category:
        print("--file needs --as academic|datasheet|schematic", file=sys.stderr)
        return 2

    print(process_inbox_file.invoke({
        "filename": args.file, "category": args.category,
        "project": args.project, "folder": args.folder}))

    # The CLI is synchronous even though the tool is not: a build kicked off on a daemon thread
    # would die with the interpreter the moment this function returned, and the operator would
    # be told a rebuild had started that never ran a single line.
    while _INDEXER.status().running:
        time.sleep(1.0)
    print(index_status.invoke({}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
