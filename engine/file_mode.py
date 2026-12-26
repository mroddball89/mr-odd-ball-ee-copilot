#!/usr/bin/env python3
"""
Module:  file_mode.py
Purpose: Filing the documents LB uploads.
Author:  LB
Date:    2026-12-26 (split out of core.py; the code itself is older)

A mixin for `engine.core.Engine`. Reached from `_free_turn`, so it costs no model call.
"""

from __future__ import annotations

import logging

from engine.response import Card, CardKind, Response
from engine.turn_state import Turnlog

LOG = logging.getLogger("oddball.engine")


class FileModeMixin:
    """The part of `Engine` that files uploads."""

    # --- filing what he uploaded -------------------------------------------------------

    FILE_ROUTE = "file"

    # (singular, plural) for the spoken line. A table rather than a suffix rule, because "quiz"
    # pluralises to "quizzes" and "coursework" does not pluralise at all — and because he SAYS
    # this sentence, where "filed two file(s) as quiz" is the kind of thing that makes a machine
    # sound like a form.
    _CATEGORY_NOUN = {
        "quiz": ("a quiz", "quizzes"),
        "academic": ("coursework", "coursework"),
        "datasheet": ("a datasheet", "datasheets"),
        "schematic": ("a schematic", "schematics"),
    }

    @staticmethod
    def _and_list(names) -> str:
        """"a", "a and b", "a, b and c" — a spoken list, not a printed one.

        A comma before "and" is a typographic argument nobody can hear, and `piper` reads a bare
        comma-separated list as a stall. Two files is the common case here and it wants "and".
        """
        names = list(names)
        if len(names) <= 1:
            return names[0] if names else "nothing"
        return ", ".join(names[:-1]) + f" and {names[-1]}"

    def _file_turn(self, request, t: Turnlog) -> Response:
        """File the documents `orchestrator/file_intent.py` recognised. Costs zero API calls.

        **Every word spoken here is generated from the RESULT of a move that already happened.**
        That is the entire point of the route existing, and it is worth stating as a rule rather
        than leaving as a property of the code, because the bug it replaces was not a crash.

        A reply built from `process_inbox_file`'s return value cannot do that: the sentence does
        not exist unless the move did. When the move fails, what LB hears is the failure.

        The parse and any question generation still run on the indexer's background thread — a
        scanned paper is seconds of OCR — so this says what was filed and where the rest of the
        story will appear, and never guesses at the outcome of a job that has not finished.
        """
        from tools.file_manager import inbox_files, process_inbox_file

        t.route = self.FILE_ROUTE
        t.extras.append(f"free file ({request.category}: {len(request.filenames)})")

        before = {p.name for p in inbox_files()}
        detail = []
        for name in request.filenames:
            try:
                detail.append(str(process_inbox_file.invoke(
                    {"filename": name, "category": request.category})))
            except Exception as exc:                                  # noqa: BLE001
                # One unfilable document must not cost the others. `process_inbox_file` already
                # returns its own errors as text; this catches the ones that escape it, and says
                # which file rather than abandoning the turn.
                LOG.exception("could not file %s", name)
                detail.append(f"I could not file {name}: {type(exc).__name__}.")

        # **The spoken line is built from the INBOX, not from what the tool said about itself.**
        #
        # Every sentence `process_inbox_file` returns opens with "Filed X to ..." — including,
        # necessarily, the ones where something later went wrong. Reading success out of that
        # text would make this route trust exactly the kind of fluent claim it exists to stop
        # trusting. A file that left `data/inbox/` was moved and a file still sitting in it was
        # not, and that is a fact about the disk rather than a sentence anybody composed.
        moved = [n for n in request.filenames if n not in {p.name for p in inbox_files()}
                 and n in before]
        stuck = [n for n in request.filenames if n not in moved]

        if not moved:
            speech = ("I could not file " + self._and_list(stuck) + ". "
                      + ("They are" if len(stuck) != 1 else "It is") + " still in the inbox.")
        else:
            one, many = self._CATEGORY_NOUN.get(request.category,
                                                (f"a {request.category}", request.category))
            plural = len(moved) != 1
            speech = f"Filed {self._and_list(moved)} as {many if plural else one}."
            if request.category == "quiz":
                speech += (f" I am reading the questions out of {'them' if plural else 'it'} "
                           f"now — ask me for the index status in a minute.")
            if stuck:
                speech += f" I could not move {self._and_list(stuck)}."

        cards = [Card(kind=CardKind.MARKDOWN, title="Filed", body="\n\n".join(detail))] \
            if detail else []
        return Response(speech=speech, cards=cards, route=self.FILE_ROUTE,
                        raw="\n\n".join(detail) or speech)
