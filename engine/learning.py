#!/usr/bin/env python3
"""
Module:  learning.py
Purpose: Recording mistakes: failed turns, slow turns, and LB's corrections.
Author:  LB
Date:    2026-12-26 (split out of core.py; the code itself is older)

A mixin for `engine.core.Engine`; it holds no state of its own.
"""

from __future__ import annotations

import logging

from engine.response import Card, CardKind, Response
from engine.turn_state import Turnlog

LOG = logging.getLogger("oddball.engine")


class LearningMixin:
    """The parts of `Engine` that write down what went wrong."""

    # --- learning from what went wrong -------------------------------------------------

    def _reflect_on_failure(self, text: str, t: Turnlog, exc: Exception) -> None:
        """Record an exception in `vault/.system/reflections.md`. **Never raises.**

        This is the broadest of the reflection hooks and catches what the narrow ones miss: any
        agent, any tool, any model call that got as far as raising. It runs INSIDE the existing
        `except` rather than around it, so the sentence LB hears is unchanged and the ledger is
        a side effect of an answer that already worked.

        A quota exhaustion is deliberately NOT recorded. It is not a mistake — it is a budget
        running out, it will be true for every turn until midnight, and writing it down would
        fill the ledger with two hundred identical entries and push out the ones that mean
        something. `engine/quota.py` already latches it where it belongs.
        """
        try:
            from engine import quota
            if quota.is_daily_exhaustion(exc):
                return

            from tools import reflections
            reflections.note(
                kind=f"turn-failed/{t.route or 'unrouted'}",
                what=f"answer {text[:120]!r}" + (f" via the {t.route} agent" if t.route else ""),
                why=f"{type(exc).__name__}: {exc}",
                lesson="")
        except Exception:                              # noqa: BLE001
            LOG.debug("could not record a reflection for this failure", exc_info=True)

    def _reflect_on_slowness(self, text: str, t: Turnlog) -> None:
        """Record a turn that took far too long, even if it eventually answered.

        **A slow success is the failure nobody escalates**, and it is the one LB actually asked
        to be recorded — "a task takes longer than expected" was his third case. It is also the
        one with no error to catch: the turn worked, the log line scrolled past, and the only
        record that it took ninety seconds was a number nobody was reading.

        Not recorded when the turn already failed: `_reflect_on_failure` has written a better
        entry, and a timeout logged twice under two headings reads as two problems.
        """
        try:
            from tools import reflections

            if t.total_s < reflections.SLOW_TURN_S:
                return
            if any(e.startswith("error ") for e in t.extras):
                return

            reflections.note(
                kind="slow-turn",
                what=f"answer {text[:120]!r} via the {t.route or 'unrouted'} path",
                why=f"it took {t.total_s:.0f} seconds — {t.route_s:.0f}s to route and "
                    f"{t.agent_s:.0f}s in the agent",
                lesson="prefer the free path for this kind of question where one exists")
        except Exception:                              # noqa: BLE001
            LOG.debug("could not record a reflection for this slow turn", exc_info=True)

    # --- corrections -------------------------------------------------------------------

    def _correction(self, text: str):
        """Is LB correcting him? Returns a `Correction`, or None. **Never raises.**

        Wrapped rather than called directly so that a failure in the detector cannot take the
        answer path with it. `corrections.detect` already swallows its own exceptions; this
        catches the import, which is the part that can fail on a half-deployed box.
        """
        try:
            from tools.corrections import detect
            return detect(text)
        except Exception:                              # noqa: BLE001
            LOG.exception("correction detection unavailable; answering the turn normally")
            return None

    def _last_exchange(self) -> str:
        """What he had just done, for the correction's Context line. "" when there is nothing.

        Read from the conversation log rather than remembered on `self`, so a correction still
        lands with its context after a restart — LB coming back to the Pi and saying "that was
        wrong" about this morning's answer is a real thing, and an engine that only remembers
        the current process would file it against nothing.
        """
        try:
            from tools.memory_manager import load_history

            for message in reversed(load_history()):
                if message.get("role") == "assistant":
                    said = " ".join(str(message.get("content", "")).split())
                    return f'I had just said: "{said[:300]}"'
        except Exception:                              # noqa: BLE001
            LOG.debug("could not read the previous turn for context", exc_info=True)
        return ""

    def _record_correction(self, correction, text: str, t: Turnlog) -> Response:
        """Write the correction down and say so. **Costs no API call.**

        The whole point of this path is that it is free and immediate. LB correcting him is the
        moment a turn must not fail, must not wait on a network round trip, and must not be
        rate-limited — a rebuke that gets answered with "I'm being rate limited" is the worst
        possible reply to it. So nothing here touches a model: the rule is LB's own words,
        sliced out of what he said, and the acknowledgement is a fixed sentence.

        See `tools/corrections.py` for why no model is allowed to paraphrase the rule.
        """
        from tools import corrections
        from tools.memory_manager import add_message

        t.route = "correction"
        t.extras.append("correction")
        add_message("user", text)

        saved = corrections.record(correction, context=self._last_exchange())

        if saved is None:
            # NEVER claim the save happened. `knowledge_vault.VAULT_INSTRUCTION` forbids exactly
            # this lie for the vault, and it matters more here: LB believing a rule is recorded
            # when it is not means he stops repeating it and it never takes effect.
            t.extras.append("correction NOT saved")
            speech = "You're right, and I couldn't write it down. The reason's on the screen."
            cards = [Card(CardKind.ERROR, "Correction NOT saved",
                          f"Could not write to {corrections.LEDGER}. The rule is not in force. "
                          f"Check the log for the cause — most likely file permissions.")]
        elif saved.rule:
            speech = "Got it. I've written that down and I won't do that again."
            # The rule is echoed aloud only when it survives the speakability filter — a rule
            # containing a path reads as "slash home slash l b" and is worse than not repeating
            # it. The card always carries it verbatim, so nothing is lost either way.
            from engine.split import is_speakable
            echo = f"The rule is: {' '.join(saved.rule.split())}"
            if is_speakable(echo) is None:
                speech = f"Got it, I've written that down. {echo}"
            cards = [Card(CardKind.MARKDOWN, "Correction saved",
                          f"**Rule:** {saved.rule}\n\n"
                          f"In force from the next answer onward. "
                          f"{len(corrections.active_rules())} standing rule(s) in "
                          f"`{corrections.LEDGER.name}`.")]
        else:
            # A bare rebuke carries no rule, and a ledger entry that says only "that was wrong"
            # is close to useless as a standing instruction. Asking is not deflection — it is
            # the one question that turns this into something he can actually follow, and LB's
            # answer will itself be detected as a directive and filed as its own rule.
            t.extras.append("rebuke — no rule yet")
            speech = ("You're right, and I've noted it. What should I have done instead?")
            cards = [Card(CardKind.MARKDOWN, "Correction saved",
                          f"**Noted:** {saved.said}\n\nNo rule yet — tell him what to do "
                          f"instead and that becomes the standing rule.")]

        add_message("assistant", speech)
        return Response(speech=speech, cards=cards, route="correction",
                        raw=f"Correction recorded: {correction.rule or correction.said}")
