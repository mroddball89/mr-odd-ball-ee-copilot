#!/usr/bin/env python3
"""
Module:  free_routes.py
Purpose: Everything that can answer or route a question without a paid model call.
Author:  LB
Date:    2026-12-26 (split out of core.py; the code itself is older)

A mixin for `engine.core.Engine`. `_routed_turn` tries these before the router.
"""

from __future__ import annotations

import logging

from engine.response import Response
from engine.turn_state import Turnlog
from router import AgentRoute

LOG = logging.getLogger("oddball.engine")


class FreeRoutesMixin:
    """The free tier: instant answers, keyword hints and the corpus check."""

    # Intents allowed to answer WITHOUT consulting the router. Every one is a lookup with a
    # single right answer that no model improves on.
    #
    # `formula` is deliberately ABSENT even though it is free and often correct. Measured
    # 2026-08-21 against a 15-question corpus: it is the only intent that claims questions
    # belonging to an agent — "design a low pass filter with a cutoff of one kilohertz" is a
    # MATH problem and `formula` answers it with a formula. It stays behind the router, where
    # it has always been, until its matcher earns promotion. D38, for the sixth time: the
    # danger is never the intent that fails to match, it is the one that matches too much.
    # The social three, promoted 2026-08-23. `instant.py` already held canned answers for
    # them ("Hey LB.", "Any time.", "I'm Mr Odd Ball...") and still charged a router call to
    # reach a PERSONA agent that would improvise a different one. D3's first listed remedy is
    # "widen UTILITY — every question it absorbs is a free question", and a greeting is the
    # purest case of that.
    #
    # They could not be promoted as written. `hello` fired on a bare "hey", so "hey what's the
    # trace width for 5 amps" was answered "Hey LB." — behind the router that wasted a
    # classification; in front of it, it removes HARDWARE from the answer path entirely. All
    # three now take the end-anchor rule (`instant._is_bare`): the greeting has to BE the
    # utterance. `tools/verify_router.py` mutation-tests that by putting the bare matchers back.
    # What `engine/turn.py` puts in `Timings.intent` and `Conversation.turn_finished` reads to
    # decide the conversation is over. One definition, because a typo here is a dismissal that
    # does not dismiss and there is no error to see.
    SLEEP_ROUTE = "sleep"

    SOCIAL_INTENTS = frozenset({"hello", "thanks", "identity"})

    # Promoted 2026-09-03 off `data/oddball.log`, for the same reason the social three were
    # promoted on 2026-08-23: `instant.py` already had the right answer and the router was
    # being paid to find out. The difference is scale — a greeting cost one wasted call, and
    # an acknowledgement cost **16.2 minutes across thirty turns** because the persona model it
    # reached had no timeout on it. See `_ACK_PHRASES`.
    ACK_INTENT = "ack"

    FREE_INTENTS = frozenset({
        "time", "date", "convert", "constant", "define", "calc",
        ACK_INTENT}) | SOCIAL_INTENTS

    def _free_turn(self, text: str, t: Turnlog) -> Response | None:
        """Answer without spending a Gemini call, or return None to let the router decide.

        **Why this is in front of the router rather than behind it.** `router_agent()` is an
        API call, and it used to run unconditionally — so "what time is it" cost one request to
        be told to use a lookup table, and "open Firefox" cost three (route, write the command,
        paraphrase it aloud). D3 measured the free tier at 20 requests per model per day, which
        made six launches a whole day's quota.

        `orchestrator.instant` already answered all of this for free; the merge simply wired it
        in as the UTILITY *destination* instead of as a pass in front. So the free path existed
        and could only be reached by paying for it.

        A miss costs one `normalise()` and a few table lookups — microseconds — and then the
        turn proceeds exactly as it did before. Nothing here can answer *wrongly* in a new way:
        an intent either matches, in which case it answered before too, or it does not.

        Returns:
            A `Response`, or None when nothing free applies.
        """
        from orchestrator import file_intent, launch_intent, note_intent
        from orchestrator.instant import Router as InstantRouter

        try:
            # `planners` is checked before INTENTS and was built for exactly this. Injected
            # rather than imported, per that class's docstring: a dependency handed in is one a
            # harness can withhold, which is what lets `verify_engine.py` prove nothing runs.
            #
            # **Note before launch, and the order matters.** "start a new note" opens with
            # "start", which is a `launch_intent.LAUNCH_VERB`, so the launch planner would be
            # offered "a new note" as an application name. It resolves to nothing today and the
            # turn would fall through — but the day LB installs something called Notes, asking
            # to start a note would start a program instead. Ordering settles it structurally.
            #
            # **File comes after note, and that ordering is load-bearing too.** "add to my note
            # about the resistor chart quiz" carries a filing verb, a category word and a
            # document name that resolves against the inbox, so the file planner would take it
            # and MOVE A FILE in answer to a request to write two lines in a notebook. The note
            # planner demands the word "note"; letting it look first settles the overlap
            # structurally rather than by making either matcher warier.
            reply = InstantRouter(planners={"note": note_intent.look_up,
                                            "file": file_intent.look_up,
                                            "launch": launch_intent.look_up}).route(text)
        except Exception:                                              # noqa: BLE001
            LOG.exception("free tier failed; falling back to the router")
            return None

        request = reply.action
        if isinstance(request, note_intent.NoteRequest):
            return self._note_turn(request, t)

        if isinstance(request, file_intent.FileRequest):
            return self._file_turn(request, t)

        if isinstance(request, launch_intent.LaunchRequest):
            from agents.os_agent import propose_launch
            t.route = AgentRoute.OS.value
            t.extras.append(f"free launch ({request.app})")
            # Still gated. The free path decides WHAT was asked for, never whether to do it.
            return self._gate(propose_launch(request.app, request.spoken),
                              AgentRoute.OS.value, t)

        # **A dismissal is free, and it is also the thing that ENDS the conversation.**
        #
        # `orchestrator/instant.py` has matched these since it was written, and its own
        # docstring says "the caller watches for `intent == "sleep"` and closes the
        # conversation". Nothing watched. `FREE_INTENTS` did not list "sleep", so every
        # dismissal fell through to the paid router, came back labelled PERSONA, and
        # `Turn` set `t.intent = "persona"` — which `Conversation.turn_finished` reads as NOT
        # dismissed, so the window stayed open and he carried on talking.
        #
        # The route is the literal "sleep" rather than an `AgentRoute`: no agent answers a
        # dismissal, the reply is canned, and this string is the signal the voice loop is
        # already looking for.
        if reply.handled and reply.intent == self.SLEEP_ROUTE:
            t.route = self.SLEEP_ROUTE
            t.extras.append("free:sleep")
            return Response(speech=reply.text, route=self.SLEEP_ROUTE, raw=reply.text)

        if reply.handled and reply.intent in self.FREE_INTENTS:
            # The answer is canned either way; what differs is the label on the HUD's route
            # chip and in the Turnlog. "utility" is the wrong word for a greeting — LB was
            # talking TO him, which is what PERSONA means.
            route = (AgentRoute.PERSONA if reply.intent in self.SOCIAL_INTENTS
                     else AgentRoute.UTILITY).value
            t.route = route
            t.extras.append(f"free:{reply.intent}")
            return Response(speech=reply.text, route=route, raw=reply.text)

        return None

    def _hinted_route(self, text: str, t: Turnlog) -> "AgentRoute | None":
        """The destination, when naming it needs no model. See `orchestrator/route_hint.py`.

        The band between `_free_turn` (needs no agent at all) and `router_agent` (needs
        judgement): "sync Canvas" is ACADEMIC and "CPU temp" is OS whatever model you have.

        **Saves the router leg only** — 750 ms on Windows, 9.8 s measured on the Pi. The agent
        behind it still costs what it costs, so this is one call of two or three rather than a
        free turn, and saying otherwise would overstate it.

        `t.route_s` is deliberately left at 0.0, exactly as on a free turn, so the Turnlog
        reads `route 0ms -> academic` and the saving is legible in the log rather than inferred.

        Returns:
            An `AgentRoute`, or None to let the paid router decide — which is the answer for
            anything ambiguous, and for every keyword this repo refuses to match on.
        """
        from orchestrator import route_hint

        try:
            hint = route_hint.look_up(text)
            route = AgentRoute(hint) if hint else None
        except Exception:                                              # noqa: BLE001
            # D10's lesson, stated where it was learned: a silent fall-through to the paid
            # path is how the free tier died for a day without anyone noticing. Logged loudly.
            LOG.exception("route hint failed; falling back to the router")
            return None

        if route is None:
            return None
        t.route = route.value
        t.extras.append(f"free route:{route.value}")
        LOG.info("route %r -> %s (local, no api call)", text, route.value)
        return route

    def _corpus_route(self, text: str, t: Turnlog):
        """FIRMWARE, when LB's own datasheets recognise the question. See corpus_hint.py.

        The third and last free band, below `_free_turn` (needs no agent) and `_hinted_route`
        (the destination is idiomatic). This one asks the CORPUS, and it is the only router in
        the repo whose rule is derived from LB's files rather than written down: add a
        datasheet and its questions start landing here, delete it and they stop.

        **Saves the routing leg only** — one of the two calls a firmware turn costs, and it is
        the `flash-lite` one that `PERSONA_MODEL` shares a 20-a-day bucket with. `t.route_s`
        stays 0.0, as on every other free path, so the log reads `route 0ms -> firmware`.

        Returns:
            A `CorpusHit` carrying the chunks, or None — which is the answer for everything
            that is not about a document he has filed, and for every question at all when no
            store has been built.
        """
        from orchestrator import corpus_hint

        try:
            hit = corpus_hint.look_up(text)
        except Exception:                                              # noqa: BLE001
            LOG.exception("corpus hint failed; falling back to the router")
            return None

        if hit is None:
            return None
        t.route = AgentRoute.FIRMWARE.value
        t.extras.append(f"free route:firmware (corpus d={hit.distance:.2f})")
        LOG.info("route %r -> firmware (corpus, no api call)", text)
        return hit
