#!/usr/bin/env python3
"""
Module:  measure_claude_windows.py
Purpose: Count the terminal windows that open while Claude answers two questions.
Author:  LB
Date:    2026-12-27
Refs:    docs/DECISIONS.md D62

    pythonw media/scripts/measure_claude_windows.py result.txt

Use `pythonw`, as he does: under `python` the sessions share the open console and none appear.
Makes two real Claude calls.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONSOLES = ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS")
POLL_S = 0.03
user32 = ctypes.windll.user32


def consoles() -> "set[int]":
    """Handles of the terminal windows visible now."""
    found = set()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(handle, _):
        name = ctypes.create_unicode_buffer(99)
        user32.GetClassNameW(handle, name, 99)
        if user32.IsWindowVisible(handle) and name.value in CONSOLES:
            found.add(handle)
        return True

    user32.EnumWindows(visit, 0)
    return found


def main() -> None:
    """Ask two questions while watching, and write the count to the file named."""
    result = Path(sys.argv[1]).resolve()
    sys.path.insert(0, str(ROOT))
    os.environ["ODDBALL_BRAIN"] = "claude"
    from engine.claude_brain import ClaudeLLM

    before, seen, finished = consoles(), set(), threading.Event()

    def watch() -> None:
        while not finished.is_set():
            seen.update(consoles() - before)
            time.sleep(POLL_S)

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        llm = ClaudeLLM(timeout=30)
        answers = [llm.invoke(q).content for q in ("Say one.", "Say two.")]
        time.sleep(4)                       # the next session starts after the answer
    finally:
        finished.set()
        watcher.join()
    result.write_text(f"questions answered: {len(answers)}\nnew windows: {len(seen)}\n",
                      encoding="utf-8")


if __name__ == "__main__":
    main()
