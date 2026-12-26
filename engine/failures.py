#!/usr/bin/env python3
"""
Module:  failures.py
Purpose: What he says when a turn fails, and the note it leaves in the ledger.
Author:  LB
Date:    2026-12-26 (split out of core.py; the code itself is older)

Shared by the engine and by any agent that catches its own model error.
"""

from __future__ import annotations

import logging
import re

LOG = logging.getLogger("oddball.engine")


def _note_handled(exc: Exception, where: str) -> None:
    """Record a failure that was CAUGHT and turned into a sentence. **Never raises.**

    See `_failure_line` for why this exists at all. Kept as a separate function so the recording
    cannot get tangled up in the branching above it, and so it is one obvious place to look when
    an entry appears in the ledger that nobody can account for.
    """
    try:
        from tools import reflections

        slug = re.sub(r"[^a-z0-9]+", "-", str(where or "").lower()).strip("-")
        reflections.note(
            kind=f"handled/{slug}" if slug else "handled",
            what=f"{where or 'a model call'} — degraded to a fallback sentence",
            why=f"{type(exc).__name__}: {exc}",
            lesson="")
    except Exception:                                  # noqa: BLE001
        LOG.debug("could not record a handled failure", exc_info=True)


def _failure_line(exc: Exception, *, where: str = "", record: bool = True) -> str:
    """What he says when a turn fails. Names the layer, because "something went wrong" helps
    nobody and costs LB the debugging time of finding out which layer it was.

    The quota case is called out on its own because it is **not a fault** — it is the free
    tier doing exactly what it says, and reporting it as a crash sends LB looking for a bug
    that is not there. `brains/gemini.py` in the standalone assistant made the same
    distinction for the same reason.

    Args:
        exc:    what went wrong.
        where:  which call degraded, in words — "quiz explanation". Becomes the entry's kind.
        record: False when the caller has ALREADY written a better entry. `Engine.ask` has the
                route and the utterance, so `_reflect_on_failure` says more than this can; two
                entries for one failure would read as two problems.

    ## Why the ledger is written from here

    Recording only at the exception boundary misses every failure that is caught and answered
    gracefully, which is how most of this codebase handles them.

    `_failure_line` is the seam that does not have that problem, and it is already the
    convention: `agents/quiz_agent.py` imports it across a package boundary precisely so a
    graceful degradation says the right thing. Anything that degrades calls this, so anything
    that degrades is now recorded — including the next one, written by someone who never read
    this docstring. That is the same argument `tools/self_context.py` makes about
    `format_memory_for_llm`, and it is the reason both work.

    **So: if you catch an exception and answer anyway, say it with `_failure_line`.**
    """
    text = str(exc)
    if "RESOURCE_EXHAUSTED" in text or "429" in text:
        from engine import quota
        from engine.models import FREE_TIER_DAILY_LIMIT

        if quota.is_daily_exhaustion(text):
            # LB's words, first, because this is the sentence he asked to hear and the one
            # that stops him debugging a fault that is not there.
            #
            # Returned WITHOUT recording, and that is the same call `_reflect_on_failure` makes:
            # a dry free tier is a budget running out, it is true for every turn until midnight,
            # and writing it down would fill the ledger with identical entries and push out the
            # ones that mean something.
            return ("API quota exceeded for today. That's my "
                    f"{FREE_TIER_DAILY_LIMIT} free questions gone until it resets. "
                    "The utility stuff still works — ask me the time.")
        # A per-MINUTE 429 is a different animal: it clears in seconds, and telling him to
        # come back tomorrow over a burst would be wrong.
        said = "I'm being rate limited for a moment. Ask me again in a few seconds."
    # **The most common fault in the log had the vaguest sentence in this function.**
    #
    # Measured in the week to 2026-10-01: 15 turns of about 184 died on `503 UNAVAILABLE`,
    # roughly 8%, every one of them falling past every branch here into the `else` below —
    # "Something went wrong on my end." That is precisely what this docstring says not to do:
    # *names the layer, because "something went wrong" helps nobody and costs LB the debugging
    # time of finding out which layer it was.*
    #
    # It is Google's phrasing that makes this worth separating. The body reads "This MODEL is
    # currently experiencing high demand. Spikes in demand are usually temporary" — so it is
    # transient, it is not his key, it is not his quota, and the useful instruction is to wait a
    # moment rather than to go looking for a fault on this machine.
    #
    # Above NOT_FOUND only for readability; the branches are mutually exclusive in practice.
    elif "503" in text or "UNAVAILABLE" in text or "500" in text or "502" in text:
        said = ("Google's servers are busy right now, so that one did not get through. "
                "That's their end, not yours — ask me again in a moment.")
    elif "NOT_FOUND" in text or "404" in text:
        said = "That model name isn't valid any more. The details are on the screen."
    elif "PERMISSION_DENIED" in text or "API key" in text:
        said = "My API key isn't working. The details are on the screen."
    else:
        said = "Something went wrong on my end. It's on the screen."

    if record:
        _note_handled(exc, where)
    return said
