#!/usr/bin/env python3
"""
Module:  keep_alive.py
Purpose: Start one of his two programs, and start it again if it crashes.
Author:  LB
Date:    2026-12-26

    python tools/keep_alive.py main.py --voice

`config/start_oddball.bat` runs one of these for the assistant and one for the face.

    he crashed           -> wait 5 seconds, start him again
    he closed normally   -> stay closed (Escape on the face, for example)
    3 crashes in 5 min   -> give up, and say so in the log. A program that cannot stay up has a
                            real fault, and restarting it forever would hide it.

It catches a program that EXITS. One that is still running but stuck is not noticed.
"""

from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

RESTART_DELAY_S = 5.0
MAX_CRASHES = 3
WINDOW_S = 300.0


def say(text: str) -> None:
    """One line in the log this program shares with the one it watches."""
    print(f"{datetime.now():%H:%M:%S} KEEPER  {text}", flush=True)


def run_once(command: list[str]) -> int:
    """Run the program to its end. Returns its exit code.

    The output handles are passed on explicitly: `pythonw.exe` has no console, and Windows does
    not hand them to a child by itself, so its errors would be lost.
    """
    return subprocess.Popen(command, stdin=subprocess.DEVNULL,
                            stdout=sys.stdout, stderr=sys.stderr).wait()


def keep_alive(command: list[str], name: str, run=run_once, sleep=time.sleep,
               clock=time.monotonic) -> int:
    """Run `command` until it closes normally or crashes too often.

    Args:
        command: the program and its arguments.
        name:    what to call it in the log.
        run, sleep, clock: replaced by `tools/verify_keep_alive.py`.

    Returns:
        The last exit code: 0 for a normal close.
    """
    crashes: list[float] = []
    while True:
        code = run(command)
        if code == 0:
            say(f"{name} closed normally — leaving it closed")
            return 0
        now = clock()
        crashes = [t for t in crashes if now - t < WINDOW_S] + [now]
        if len(crashes) >= MAX_CRASHES:
            say(f"{name} crashed {len(crashes)} times in {WINDOW_S / 60:.0f} minutes "
                f"(exit code {code}) — giving up. The reason is above.")
            return code
        say(f"{name} crashed (exit code {code}) — starting it again in {RESTART_DELAY_S:.0f}s")
        sleep(RESTART_DELAY_S)


def main(argv: list[str]) -> int:
    """`argv` is the script to keep alive, then its arguments."""
    if not argv:
        print("usage: keep_alive.py SCRIPT [ARGS...]", file=sys.stderr)
        return 0
    return keep_alive([sys.executable, *argv], Path(argv[0]).name)


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        raise SystemExit(0)
