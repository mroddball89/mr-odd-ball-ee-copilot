#!/usr/bin/env python3
"""
Module:  turn_state.py
Purpose: The two small records a turn carries: its timings, and a half-dictated note.
Author:  LB
Date:    2026-12-26 (split out of core.py; the code itself is older)

Plain dataclasses, in their own file so every part of the engine can import them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Turnlog:
    """Where one question's time went. Stage 8 plots these."""

    route: str = ""
    route_s: float = 0.0
    agent_s: float = 0.0
    mode: str = "normal"
    extras: list[str] = field(default_factory=list)

    @property
    def total_s(self) -> float:
        return self.route_s + self.agent_s

    def line(self) -> str:
        return (f"turn: route {self.route_s * 1000:.0f}ms -> {self.route or '-'} | "
                f"agent {self.agent_s:.2f}s | total {self.total_s:.2f}s"
                + (f" | {', '.join(self.extras)}" if self.extras else ""))


@dataclass
class NoteDraft:
    """A note being dictated, waiting on one more thing before it can be written.

    LB asked for two behaviours that both need a turn to be held open: a bare "take a note"
    should ask what to write down, and every new note should ask what to call it. So a note can
    take up to three turns, and this is what carries the first two into the third.

    **It is not a `Pending`.** A `Pending` is an approval — a yes/no about an action already
    fully described, resolved by `orchestrator/classify_yes.py`. This is the opposite shape: the
    action is not yet described, and the answer is content rather than consent. Reusing
    `Pending` would mean `is_yes("the TL072 has output on pin 1")` deciding whether to save it.

    Args:
        op:       "new" or "append" — which operation is waiting.
        awaiting: "content" or "name" — what the next utterance will be read as.
        content:  what he has been given so far, verbatim.
        folder:   the vault folder LB named, "" for the default.
        name:     what to call it, once he has said.
        path:     for "append", the note already resolved by `knowledge_vault.find_notes`.
                  Held as a path rather than as a name so the note that gets added to is the
                  one that was found, not one re-resolved a turn later against a vault that
                  may have changed underneath.
    """

    op: str = "new"
    awaiting: str = "content"
    content: str = ""
    folder: str = ""
    name: str = ""
    path: "Path | None" = None
    # Set when the recording that produced `content` hit the cap, so `content` is the front of
    # a sentence. The next utterance CONTINUES it rather than replacing it — without this, LB
    # finishing his own sentence would overwrite the half he had already dictated, which is a
    # worse outcome than the truncation it is trying to repair.
    truncated: bool = False
