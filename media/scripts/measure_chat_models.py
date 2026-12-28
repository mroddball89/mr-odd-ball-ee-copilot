#!/usr/bin/env python3
"""
Module:  measure_chat_models.py
Purpose: Time the chat agent on Sonnet and on Opus, with the same casual questions.
Author:  LB
Date:    2026-12-28
Refs:    docs/DECISIONS.md D63

    python media/scripts/measure_chat_models.py > result.csv

Makes eight real Claude calls. Notes and memory go to a temporary folder.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
QUESTIONS = ("How is your day going?", "Tell me a joke.", "What should I have for breakfast?",
             "Any advice for staying calm?")


def main() -> None:
    """Print one CSV row per question and model."""
    scratch = tempfile.mkdtemp()
    os.environ.update(ODDBALL_BRAIN="claude", ODDBALL_VAULT_DIR=scratch,
                      ODDBALL_MEMORY_FILE=str(Path(scratch) / "memory.json"))
    sys.path.insert(0, str(ROOT))
    from agents.persona_agent import run_persona_agent
    from engine import claude_brain

    print("model,effort,question,seconds")
    for model in ("claude-sonnet-5-6", "claude-opus-5-6"):
        claude_brain.CHAT_MODEL = model
        for question in QUESTIONS:
            started = time.monotonic()
            run_persona_agent(question)
            print(f"{model},{claude_brain.CLAUDE_EFFORT},{question},"
                  f"{time.monotonic() - started:.2f}", flush=True)


if __name__ == "__main__":
    main()
