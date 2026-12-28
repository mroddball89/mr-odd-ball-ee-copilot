#!/usr/bin/env python3
"""
Module:  study_topic.py
Purpose: Is this question about schoolwork or electronics, or is it just chat?
Author:  LB
Date:    2026-12-28
Refs:    docs/DECISIONS.md D63

The chat agent uses it to pick a Claude model: Opus for study, Sonnet for chat. Questions the
router sends to the other agents never come here; they always get Opus.

A wrong guess is cheap in both directions, because either model can answer. So this is a word
list and not another model call.
"""

from __future__ import annotations

import re

from orchestrator.ee_terms import EE_ROWS

__all__ = ["is_study"]

# The glossary has "decoupling capacitor" but not plain "capacitor", and no school words.
_EXTRA = (
    "capacitor", "resistor", "inductor", "diode", "transistor", "circuit", "amplifier", "ohm",
    "breadboard", "multimeter", "oscilloscope", "solder", "soldering", "schematic", "datasheet",
    "arduino", "esp32", "raspberry pi", "microprocessor", "electronics", "engineering",
    "homework", "assignment", "exam", "midterm", "lecture", "professor", "syllabus", "essay",
    "research", "thesis", "citation", "textbook", "study", "studying", "course", "class",
    "math", "calculus", "algebra", "trig", "trigonometry", "derivative", "integral", "equation",
    "matrix", "matrices", "theorem", "physics", "chemistry", "statistics",
)
# In the glossary, but everyday words on their own: "the current score", "a load of washing".
_EVERYDAY = {"current", "load", "pole", "latch", "wafer"}

_TERMS = {s for row in EE_ROWS for s in row[2]} - _EVERYDAY | set(_EXTRA)
_STUDY = re.compile(r"\b(?:" + "|".join(sorted(map(re.escape, _TERMS), key=len, reverse=True))
                    + r")(?:s|es)?\b")


def is_study(text: str) -> bool:
    """True when `text` names something from electronics or school."""
    return bool(_STUDY.search(re.sub(r"[-_\s]+", " ", text.lower())))
