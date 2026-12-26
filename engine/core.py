#!/usr/bin/env python3
"""
Module:  core.py
Purpose: The switchboard. One question in, one Response out.
Author:  LB
Date:    2026-08-19

This is `main.py`'s loop with the terminal taken out of it. That is the whole refactor, and
the constraint that makes it worth doing is negative:

    **No print(). No input().**

`main.py` interleaved four jobs — routing, mode state, asking permission, and formatting for a
terminal — and the last of those made the other three unreachable from anywhere else. A voice
turn cannot answer `input("Allow execution? (y/n): ")`, and a chat panel cannot read a
`print()`. Pulling the terminal out is what lets the voice loop and the typed panel be two
callers of the same `ask()` rather than two copies of the same logic that drift.

## What Engine holds

State that outlives a single question, and nothing else:

    mode        "normal" or "quiz" — the quiz lock, which bypasses the router entirely
    quiz_item   the question currently being answered
    pending     an action waiting on approval; the next ask() is read as the answer

It deliberately does NOT hold the conversation history. That already lives in
`tools/memory_manager.py`, on the local disk, and having two of them is how they disagree.

## Where the rest of him is

This file decides; the work of each mode is in a file of its own, mixed into `Engine`:

    free_routes.py   answers that need no paid model call
    note_mode.py     the notebook
    file_mode.py     filing uploads
    quiz_mode.py     the quiz, with its phrases and state in quiz_session.py
    learning.py      recording failures, slow turns and corrections
    failures.py      what he says when a turn fails

## Ordering inside ask()

1. A pending gate short-circuits everything. If he asked "should I run this?", the next thing
   said is the answer to that and must never be routed as a fresh question.
2. Quiz mode short-circuits the router. Same reason `main.py` did it: while locked, everything
   is an answer to the question on the table.
3. Otherwise route, dispatch, split, log, and run the two reminders — the backup clock and
   the coursework deadline check. Both are appended to the SHOWN half of any routed or free
   turn, and neither reaches quiz mode or a permission answer, which are conversations already
   in progress rather than fresh questions.
"""

from __future__ import annotations

import logging
import os
import threading
import time

from engine.failures import _failure_line
from engine.file_mode import FileModeMixin
from engine.free_routes import FreeRoutesMixin
from engine.learning import LearningMixin
from engine.note_mode import NoteModeMixin
from engine.quiz_mode import QuizModeMixin
from engine.quiz_session import QuizSession
from engine.response import Card, CardKind, Pending, Response
from engine.split import split
from engine.turn_state import NoteDraft, Turnlog
from router import AgentRoute, router_agent

# How long the router leg may take before the turn gives up on it and goes to GENERAL.
#
# 20 seconds is deliberately generous: the routes that WORK land in 0.77-0.88s, so this is
# more than twenty times the normal cost and cannot be hit by an ordinary slow day. It exists
# for the pathology measured on 2026-08-29, where four routes took 91s, 127s, 162s and 286s
# and every one of them returned 200 OK. See `Engine._route_within_deadline`.
#
# Overridable, because the right number on a worse connection is not this one.
ROUTER_DEADLINE_S = float(os.environ.get("ODDBALL_ROUTER_DEADLINE_S", "20"))

LOG = logging.getLogger("oddball.engine")


class Engine(FreeRoutesMixin, NoteModeMixin, FileModeMixin, QuizModeMixin, LearningMixin):
    """The copilot, with no terminal attached.

    Args:
        confirm_gates: when False, OS and WEB run without asking. **Only for harnesses.**
                       The default is the safe one, and it is not configurable from the UI —
                       a permission gate with an off switch on the surface is not a gate.
        quiz_commit:   require a commit phrase ("my answer is...", "ready") before anything is
                       marked. See `[quiz] commit_required`.
        quiz_idle_turns:     consecutive silent turns before a quiz session gives up. 0 = never.
        quiz_nudge_after:    thinking-aloud utterances before he reminds LB of the phrase.
                             0 = never remind.
    """

    def __init__(self, confirm_gates: bool = True, quiz_commit: bool = False,
                 quiz_idle_turns: int = 0, quiz_nudge_after: int = 0) -> None:
        self.mode = "normal"
        self.quiz: QuizSession | None = None
        self.pending: Pending | None = None
        self.note_draft: NoteDraft | None = None
        self._confirm_gates = confirm_gates
        # **Defaults are OFF, and `engine/run_voice.py` is the only caller that turns them on.**
        #
        # That is not timidity about a new feature, it is where the problem lives. The commit
        # phrase exists because a spoken answer has no end marker — the recorder has to guess
        # from silence, and it guessed at 1.5 seconds. **Typing has no such problem**: Enter is
        # the end marker, it is unambiguous, and it is already there. Requiring "my answer is"
        # from a man at a keyboard would be pure friction bought for nothing.
        #
        # So `main.py --text` and all three harnesses keep the behaviour they have always had,
        # and the voice rig gets the pacing LB asked for.
        self._quiz_commit = bool(quiz_commit)
        self._quiz_idle_turns = int(quiz_idle_turns)
        self._quiz_nudge_after = int(quiz_nudge_after)
        self.last: Turnlog = Turnlog()

    # `quiz_item` was the whole of the quiz's state before `QuizSession` existed, and it is
    # named in `tools/verify_engine.py` and in `README.md`. Kept as a view onto the session
    # rather than deleted: a harness that sets `eng.quiz_item` to put a question on the table
    # is doing a reasonable thing, and breaking it would mean editing the test that protects
    # this code in the same change that rewrites it — which is how a rewrite goes out untested.
    @property
    def quiz_item(self):
        """The question on the table, or None. A view onto `self.quiz`."""
        return self.quiz.item if self.quiz else None

    @quiz_item.setter
    def quiz_item(self, value) -> None:
        if self.quiz is None:
            self.quiz = QuizSession()
        self.quiz.item = value

    # --- the one entry point -----------------------------------------------------------

    def ask(self, text: str, truncated: bool = False) -> Response:
        """Answer one question. Never raises; a failure comes back as a spoken sentence.

        Args:
            text:      what LB said or typed. Already transcribed.
            truncated: the recording hit `max_s`, so this transcript is the FRONT of a sentence
                       and the rest was never captured. Only the spoken path can know this;
                       `answer_typed` never sets it, because typing has no cap.

        Keyword-defaulted rather than required, so the three harnesses and the chat panel that
        call `ask(text)` are untouched — and so that a caller which does not know about audio
        cannot accidentally claim a transcript is complete when it has no way to tell.
        """
        t = Turnlog(mode=self.mode)
        self.last = t
        text = (text or "").strip()

        # Tell the self-context block what is being asked, so `tools/reflections.py` can put the
        # failures that bear on THIS question in front of the agent rather than the six most
        # recent ones. Set here because this is the one entry point both channels come through;
        # see `tools/self_context.py` for why it is module state rather than an argument.
        try:
            from tools import self_context
            self_context.set_question(text)
        except Exception:                              # noqa: BLE001
            LOG.debug("could not set the self-context question", exc_info=True)

        # Nothing said WHILE a gate is open is an answer to the gate, and the answer is no.
        # This ordering is load-bearing and was got wrong first time: the empty check used to
        # come first and returned "I didn't catch that" while leaving `pending` set — so the
        # gate stayed open, and the next thing LB said, about anything at all, was consumed as
        # its answer. tools/verify_engine.py --probe is what surfaced it, by showing that the
        # silence checks were passing without ever reaching the gate.
        if not text:
            if self.pending is not None:
                self.pending = None
                t.extras.append("gate: no answer -> declined")
                return Response(speech="No problem, I'll leave it.", route="",
                                raw="Action aborted: no answer to the permission question.")
            # A held note question is closed by silence for the same reason, and it is the same
            # bug if it is not: a draft left open consumes whatever LB says next, about
            # anything at all, and files it as the note.
            if self.note_draft is not None:
                self.note_draft = None
                t.route = "note"
                t.extras.append("note: no answer -> cancelled")
                return Response(speech="No problem, nothing written down.", route="note",
                                raw="Note abandoned: no answer to the note question.")
            return Response(speech="I didn't catch that.", route="", raw="")

        try:
            if self.pending is not None:
                return self._resolve_pending(text, t)

            # A note question that is open owns the next utterance, exactly as the gate above
            # does — "What should I call it?" is answered by the next thing said, and routing
            # that answer would send "op amp pinouts" to the persona agent as a fresh question.
            #
            # BELOW the gate, because a gate and a draft are never open at once and the gate is
            # the one that guards an action. ABOVE quiz mode and the correction check, because
            # both of those read an ordinary utterance, and while a draft is open there is no
            # such thing: "that was wrong" is a perfectly good thing to write in a note.
            if self.note_draft is not None:
                return self._resolve_note(text, t, truncated=truncated)

            if self.mode == "quiz":
                return self._quiz_turn(text, t)

            # A correction outranks the router, and the ORDER here is load-bearing.
            #
            # Below the gate, because "no, don't" while a permission question is open is a
            # decline and must stay one — `_resolve_pending` already reads anything that is not
            # a clear yes as no, and stealing that line would leave the gate open.
            #
            # Below quiz mode, because "wrong" is a plausible thing to say to a quiz question
            # and `_quiz_turn` owns every utterance while the mode is on.
            #
            # Above `_routed_turn`, because a correction is not a question: routing it would
            # spend a Gemini call to send "that was wrong" to the persona agent, which would
            # apologise charmingly and forget it.
            correction = self._correction(text)
            if correction is not None:
                return self._record_correction(correction, text, t)

            return self._routed_turn(text, t)
        except Exception as exc:                       # noqa: BLE001 — the answer path never dies
            LOG.exception("turn failed")
            t.extras.append(f"error {type(exc).__name__}")

            # Remember a daily exhaustion so the NEXT turn does not pay to rediscover it.
            # Latched per model, because D3 split the jobs across three model names precisely
            # so that one running dry does not silence the others.
            from engine import quota
            from engine.models import AGENT_MODEL, PERSONA_MODEL, ROUTER_MODEL

            if quota.is_daily_exhaustion(exc):
                # Matched with `names_model`, NOT `in`: AGENT_MODEL is a strict prefix of
                # ROUTER_MODEL, so a substring test latches both off one exhaustion.
                named = [m for m in (ROUTER_MODEL, AGENT_MODEL, PERSONA_MODEL)
                         if m and quota.names_model(str(exc), m)]
                # Nothing named means we cannot tell which bucket ran dry. Latch NOTHING
                # rather than guess: a wrong latch costs a day of silence, and rediscovering an
                # exhausted bucket is cheap. Guessing was only ever worth it when the retry was
                # expensive.
                for model in named:
                    quota.note(model, exc)
                t.extras.append(f"quota latched: {','.join(named) if named else 'none (unnamed model)'}")

            self._reflect_on_failure(text, t, exc)
            return Response(
                # `record=False`: the line above has already written a richer entry, with the
                # route and the utterance in it. Recorded twice, one failure reads as two.
                speech=_failure_line(exc, record=False),
                cards=[Card(CardKind.ERROR, type(exc).__name__, str(exc))],
                route=t.route,
            )
        finally:
            self._reflect_on_slowness(text, t)
            LOG.info("%s", t.line())

    # --- the three paths ---------------------------------------------------------------

    def _routed_turn(self, text: str, t: Turnlog) -> Response:
        from tools.memory_manager import add_message

        add_message("user", text)

        # The free tier, BEFORE the router. See `_free_turn`.
        response = self._free_turn(text, t)
        if response is None:
            # Second free pass: the turn needs an agent, but not a model to say WHICH agent.
            # Above the quota latch on purpose — the same reasoning the latch states about the
            # free tier, so "sync Canvas" and "CPU temp" keep working after the router is dry.
            destination = self._hinted_route(text, t)

            # Third free pass: let LB's OWN DOCUMENTS claim the turn. Searching the vector
            # store is local and costs nothing (`all-MiniLM-L6-v2`, no network), so a question
            # that lands close to a datasheet he has actually filed is a FIRMWARE question and
            # needs no model to say so. The chunks come back with the hint and are handed to
            # the agent, so the search happens once rather than twice.
            #
            # Below `route_hint` deliberately: "sync my schedule" and "cpu temp" have already
            # been claimed by then, and this must only ever see what would otherwise have been
            # paid for.
            corpus = None
            if destination is None:
                corpus = self._corpus_route(text, t)
                if corpus is not None:
                    destination = AgentRoute.FIRMWARE

            if destination is None:
                # The router's model may already be known out of quota. Asking again costs a
                # round trip to be told the same thing, and before LLM_MAX_RETRIES went to 0 it
                # cost up to 217 seconds of it. The free paths above still ran, so the time,
                # the date, a conversion and a launch all keep working — the point of the latch.
                from engine import quota
                from engine.models import ROUTER_MODEL
                from router import router_provider

                # **A local router has no quota, so the latch must not silence it.** Added
                # 2026-09-10 with `orchestrator/local_router.py`. Without this line, exhausting
                # `flash-lite`'s twenty a day would skip a router that costs nothing and never
                # sends a request — taking the rig off the air for the rest of the day over a
                # budget it is no longer spending. Escaping that budget is the entire reason
                # the local router exists, so this is not an edge case, it is the feature.
                if quota.exhausted(ROUTER_MODEL) and router_provider() == "google":
                    t.extras.append("router quota latched — not calling")
                    LOG.info("skipping the router: %s is out of quota until %s",
                             ROUTER_MODEL, quota.status().get(ROUTER_MODEL, "?"))
                    raise RuntimeError(
                        "RESOURCE_EXHAUSTED: quotaId GenerateRequestsPerDayPerProjectPerModel-"
                        f"FreeTier for {ROUTER_MODEL} (known locally, no request was sent)")

                t0 = time.monotonic()
                decision = self._route_within_deadline(text)
                t.route_s = time.monotonic() - t0
                if decision is None:
                    # The router never came back. GENERAL is the documented catch-all and the
                    # only route that can still file an upload, so it is the least wrong place
                    # to land — but say so in the log and the Turnlog, because a silent
                    # fallthrough would look exactly like a router that chose GENERAL.
                    destination = AgentRoute.GENERAL
                    t.route = destination.value
                    t.extras.append(f"router deadline {ROUTER_DEADLINE_S:g}s -> general")
                    LOG.warning("router did not answer within %gs; sending %r to GENERAL",
                                ROUTER_DEADLINE_S, text)
                else:
                    t.route = decision.destination.value
                    # **The line has to say who decided, and this is not cosmetic.**
                    # `tools/router_gym_corpus.py` harvests this exact format as its ground
                    # truth — the routes Gemini chose, to score a local candidate against. An
                    # unmarked local decision would be harvested as Gemini's, and the gym would
                    # then be scoring qwen2.5:1.5b against qwen2.5:1.5b's own past answers and
                    # reporting the 100% that follows. A green that means nothing is worse than
                    # a red, and this is the one-word difference between them.
                    #
                    # "no api call" is the marker every free branch in this file already ends
                    # with (`:1076`, `:1108`), so the gym filters all three with one rule and
                    # `tools/verify_local_router.py` asserts the contract on all four lines.
                    from router import router_provider
                    if router_provider() == "local":
                        LOG.info("route %r -> %s (%s — local, no api call)",
                                 text, t.route, decision.reasoning)
                    else:
                        LOG.info("route %r -> %s (%s)", text, t.route, decision.reasoning)
                    destination = decision.destination

            t0 = time.monotonic()
            if corpus is not None:
                # The corpus band dispatches its OWN turn, exactly as `_free_turn` dispatches
                # its own launch. Threading the chunks through `_dispatch` was tried and
                # reverted: that signature is stubbed by `tools/verify_router.py` to record
                # which agent ran, so adding a parameter to it turned four of its checks into
                # a swallowed `TypeError` — a real interface, with test doubles standing on it.
                from agents.firmware_agent import run_firmware_agent_response
                response = run_firmware_agent_response(text, (corpus.context, corpus.sources))
            else:
                response = self._dispatch(destination, text, t)
            t.agent_s = time.monotonic() - t0

        response = self._snapshot_memory_if_due(response, t)
        response = self._with_deadline_reminder(response, t)
        add_message("assistant", response.raw or response.speech)
        return response

    def _route_within_deadline(self, text: str):
        """`router_agent(text)`, but never for longer than `ROUTER_DEADLINE_S`.

        Returns:
            The `RouteDecision`, or **None when the deadline passed** — the caller sends that
            to GENERAL. Exceptions from the router are re-raised unchanged, because the quota
            latch and the 429 handling above both read them.

        ## Why a wall clock and not a retry setting

        Measured 2026-08-29, from `oddball.log`. Four routes on `gemini-3.5-flash-lite`, every
        one of them eventually returning **HTTP 200**:

            "organize the STL files"       90,984 ms
            "add to my note"             126,844 ms
            "read me back the notes"     162,453 ms
            "tell me what notes"         285,985 ms

        Two other routes the same morning took 766 ms and 875 ms. Same model, same key, some
        of them in the same minute. Nothing failed, nothing retried, and `LLM_MAX_RETRIES = 0`
        was already in force — so none of the existing protections applied. A single request
        simply took four and three quarter minutes, and the whole assistant waited for it.

        **The thread is abandoned, not killed**, because there is no way to cancel a blocking
        call inside the google-genai stack. It is a daemon, so it cannot hold up shutdown, and
        its answer is discarded if it ever arrives. The request was already sent, so its quota
        is already spent either way; what this reclaims is LB's time, not his budget.

        The one thing lost by abandoning it: if that late answer would have been a 429, the
        quota latch does not learn from it. That costs one wasted call on some later turn,
        against 286 seconds of silence now.
        """
        result: dict = {}

        def work() -> None:
            try:
                # Resolved from module globals at call time, NOT captured. `verify_router.py`
                # monkeypatches `core.router_agent` to prove which turns reach the router, and
                # binding it at import would route that harness straight past its own stub.
                result["decision"] = router_agent(text)
            except BaseException as exc:                               # noqa: BLE001
                result["error"] = exc

        worker = threading.Thread(target=work, name="router-deadline", daemon=True)
        worker.start()
        worker.join(ROUTER_DEADLINE_S)

        if worker.is_alive():
            return None
        if "error" in result:
            raise result["error"]
        return result.get("decision")

    def _snapshot_memory_if_due(self, response: Response, t: Turnlog) -> Response:
        """Archive the conversation log into the vault when the 15-day clock comes due.

        **Silent, and no longer a card.** This used to append an ERROR card asking LB to copy
        `conversation_memory.json` somewhere and then type `--backed-up`. It asked because
        nothing in the system could watch him do it, and so the card needed an off switch, and
        the off switch needed explaining on the card itself.

        The vault is inside the system. `snapshot_if_due` writes the file and knows it landed, so
        there is nothing left to ask him for and no card worth showing. A reminder that fires on
        every turn with a chore attached is one he learns to ignore, and then he ignores the next
        one too.

        The response is returned untouched. The turn log still records the archive, so the day it
        happens is visible in `data/oddball.log` without anything interrupting an answer.

        Never raises: `snapshot_if_due` swallows its own failures and returns None. A failed
        archive must not cost him the answer he actually asked for.
        """
        from tools.memory_manager import snapshot_if_due

        target = snapshot_if_due()
        if target is not None:
            t.extras.append(f"memory snapshotted to vault ({target.name})")
        return response

    # How far ahead a deadline has to be before it stops being LB's problem today. His number.
    DEADLINE_WARNING_DAYS = 3

    def _with_deadline_reminder(self, response: Response, t: Turnlog) -> Response:
        """Coursework due within three days, on the card stack — **on every turn**.

        Global on purpose, and LB's explicit call. The alternative was to show it only on
        ACADEMIC-routed turns, which sounds tidier and is exactly wrong: he sees the warning
        only when he was already thinking about his coursework. A deadline reminder that fires
        when you are debugging firmware at 2am is the one that earns its place.

        Shown, never spoken, and unlike the memory snapshot above this one is LB's to act
        on, so it stays a card: an alarm read
        aloud in the middle of an unrelated answer is startling, and this is a reminder rather
        than an emergency. It costs a JSON read and no API call, which is the property that
        lets it sit on the turn path at all — see `tools/academic_calendar.py`.
        """
        from tools.academic_calendar import format_deadlines, get_upcoming_deadlines

        try:
            upcoming = get_upcoming_deadlines(days=self.DEADLINE_WARNING_DAYS)
        except Exception:                              # noqa: BLE001
            # A reminder is not worth a failed turn. `load_calendar` already swallows a
            # malformed file; this catches anything past it.
            LOG.exception("deadline check failed; answering without it")
            return response

        if not upcoming:
            return response

        t.extras.append(f"deadline reminder ({len(upcoming)})")
        title = ("Due today" if any(e["days_away"] == 0 for e in upcoming)
                 else f"Due within {self.DEADLINE_WARNING_DAYS} days")
        return Response(
            speech=response.speech,
            cards=list(response.cards) + [
                Card(CardKind.ERROR, title, format_deadlines(upcoming))],
            route=response.route, pending=response.pending, raw=response.raw)

    def _dispatch(self, route: AgentRoute, text: str, t: Turnlog) -> Response:
        """Hand the question to the one agent that should answer it."""
        if route is AgentRoute.QUIZ:
            # `text` is passed now, where it was not before: "quiz me on calculus" names the
            # deck, and the route alone throws that away. The subject is the difference between
            # a quiz he asked for and a quiz he has to sit through.
            return self._enter_quiz(text, t)

        if route is AgentRoute.UTILITY:
            return self._utility(text, t)

        if route is AgentRoute.OS:
            from agents.os_agent import propose_os_action
            return self._gate(propose_os_action(text), route.value, t)

        if route is AgentRoute.WEB:
            from agents.web_agent import propose_web_search
            return self._gate(propose_web_search(text), route.value, t)

        if route is AgentRoute.SCREEN:
            # Gated like OS and WEB, and it needed no new machinery to be: a screenshot is an
            # action that leaves the machine, which is what `Pending` is for. `screen_agent`
            # returns an ungated Response when ODDBALL_SCREEN_CONFIRM=0, and `_gate` passes
            # that straight through — the off switch lives in one place.
            from agents.screen_agent import propose_screen_look
            return self._gate(propose_screen_look(text), route.value, t)

        if route is AgentRoute.FIRMWARE:
            # The Response form, not the string form: it carries the Sources card naming which
            # datasheet and page grounded the answer, and an ungrounded answer that looks
            # identical to a grounded one is what the retrieval was added to prevent.
            from agents.firmware_agent import run_firmware_agent_response
            return run_firmware_agent_response(text)

        if route is AgentRoute.ACADEMIC:
            # Same shape as FIRMWARE and for the same reason — the Sources card names which
            # syllabus and page the answer came from. It matters more here: there is no public
            # record of LB's course to check an ungrounded answer against.
            from agents.academic_agent import run_academic_agent_response
            return run_academic_agent_response(text)

        if route is AgentRoute.HARDWARE:
            from agents.hardware_agent import run_hardware_agent
            return split(run_hardware_agent(text), route=route.value)

        if route is AgentRoute.MATH:
            from agents.math_agent import run_math_agent
            return split(run_math_agent(text), route=route.value)

        # PERSONA and GENERAL both go to the character. GENERAL used to return a canned
        # "I am a specialized Engineering Copilot" line, which is the one answer that makes
        # him sound like a kiosk — and he is not a kiosk, he is the interface.
        from agents.persona_agent import run_persona_agent
        return split(run_persona_agent(text), route=route.value)

    def _utility(self, text: str, t: Turnlog) -> Response:
        """The free route. Lookup tables, no model, microseconds.

        Falls through to the persona when the tables have nothing — `instant.Router` reports
        that honestly with `handled=False`, and answering "I don't know how to do that yet"
        when the router thought this was a utility question would strand the turn.
        """
        from orchestrator.instant import Router as InstantRouter

        reply = InstantRouter().route(text)
        if reply.handled:
            t.extras.append(f"instant:{reply.intent}")
            return Response(speech=reply.text, route=AgentRoute.UTILITY.value, raw=reply.text)

        t.extras.append(f"instant miss ({reply.intent}) -> persona")
        from agents.persona_agent import run_persona_agent
        return split(run_persona_agent(text), route=AgentRoute.PERSONA.value)

    # --- gates -------------------------------------------------------------------------

    def _gate(self, proposed: Response, route: str, t: Turnlog) -> Response:
        """Hold an action that wants approval, or pass through one that does not."""
        if proposed.pending is None:
            return proposed
        if not self._confirm_gates:
            t.extras.append(f"gate {route} auto-approved (harness)")
            return self._run_pending(proposed.pending, t)

        self.pending = proposed.pending
        t.extras.append(f"gate {route} waiting")
        return proposed

    def _resolve_pending(self, text: str, t: Turnlog) -> Response:
        """Read the answer to a permission question.

        Silence never reaches here — the voice loop turns that into a decline itself. What
        reaches here is a transcript, and anything that is not a clear yes is a no.
        """
        from orchestrator.classify_yes import is_yes

        pending, self.pending = self.pending, None
        t.route = pending.kind
        t.extras.append("gate answer")

        answer = is_yes(text)
        if answer is not True:
            t.extras.append("declined" if answer is False else f"unclear {text!r}")
            return Response(speech="No problem, I'll leave it.", route=pending.kind,
                            raw="Action aborted by the user.")

        t0 = time.monotonic()
        out = self._run_pending(pending, t)
        t.agent_s = time.monotonic() - t0
        return out

    def _run_pending(self, pending: Pending, t: Turnlog) -> Response:
        if pending.kind == "os":
            from agents.os_agent import resume_os_action
            return resume_os_action(pending)
        if pending.kind == "note":
            # The only gated action with no agent behind it. `kind` selects the AGENT for the
            # other three; here it selects a function, because deleting a Markdown file needs
            # no model and inventing an agent to hold one function would be the tail wagging.
            return self._trash_approved(pending)
        if pending.kind == "screen":
            from agents.screen_agent import resume_screen_look
            return resume_screen_look(pending)
        from agents.web_agent import resume_web_search
        return resume_web_search(pending)
