#!/usr/bin/env python3
"""
Module:  verify_keep_alive.py
Purpose: Prove a crash restarts him, a normal close does not, and a broken build is not retried forever.
Author:  LB
Date:    2026-12-26

    python tools/verify_keep_alive.py

Sections 1 and 2 use a fake clock. Section 3 crashes a real process.
"""

from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from tools import keep_alive                                           # noqa: E402
from tools.harness_lib import bootstrap, check, counts, section        # noqa: E402

bootstrap()


def simulate(runs: list[tuple[float, int]]) -> tuple[int, int, str]:
    """Play a list of (seconds it ran, exit code). Returns (starts, last code, log)."""
    now, starts, log = [0.0], [0], io.StringIO()

    def run(_command):
        ran_s, code = runs[starts[0]]
        starts[0] += 1
        now[0] += ran_s
        return code

    def sleep(seconds):
        now[0] += seconds

    with contextlib.redirect_stdout(log):
        code = keep_alive.keep_alive(["x"], "x", run=run, sleep=sleep, clock=lambda: now[0])
    return starts[0], code, log.getvalue()


section("1. when he is started again")
starts, code, log = simulate([(3600, 1), (3600, 0)])
check(starts == 2 and code == 0, "a crash starts him again", f"{starts} starts")
check("crashed (exit code 1)" in log, "and the log says so")
starts, _, _ = simulate([(60, 0)])
check(starts == 1, "a normal close is left closed")
starts, _, _ = simulate([(3600, 3221225477), (10, 0)])
check(starts == 2, "a hard Windows crash (access violation) counts as a crash too")

section("2. when to give up")
starts, code, log = simulate([(1, 1)] * 10)
check(starts == 3 and code == 1, "three crashes in a row and he stops", f"{starts} starts")
check("giving up" in log, "and the log says why he is not there")
starts, _, _ = simulate([(400, 1)] * 6 + [(1, 0)])
check(starts == 7, "one crash every few minutes never adds up to giving up", f"{starts} starts")

section("3. a real process, started the way the batch file does it")
keep_alive_py = REPO / "tools" / "keep_alive.py"
with tempfile.TemporaryDirectory() as tmp:
    script, count = Path(tmp) / "crashes_once.py", Path(tmp) / "count.txt"
    script.write_text(
        "import sys, pathlib\n"
        f"p = pathlib.Path({str(count)!r})\n"
        "n = int(p.read_text()) + 1 if p.exists() else 1\n"
        "p.write_text(str(n))\n"
        "print('run', n, sys.argv[1:], flush=True)\n"
        "assert n > 1, 'first run crashes'\n", encoding="utf-8")
    windowless = Path(sys.executable).with_name("pythonw.exe")
    python = windowless if windowless.exists() else Path(sys.executable)
    out = Path(tmp) / "out.log"
    with out.open("w", encoding="utf-8") as handle:
        done = subprocess.run([str(python), str(keep_alive_py), str(script), "--log", ""],
                              stdout=handle, stderr=subprocess.STDOUT, timeout=60)
    text = out.read_text(encoding="utf-8", errors="replace")
check(count is not None and "run 1" in text and "run 2" in text, "it crashed once and came back",
      text[-300:])
check("first run crashes" in text, "the crash itself reached the log, under pythonw")
check("run 2 ['--log', '']" in text, "arguments arrive unchanged, the empty one included")
check(done.returncode == 0, "and a clean second run ends it")

section("4. he is actually started through it")
batch = (REPO / "config" / "start_oddball.bat").read_text(encoding="utf-8")
launches = [line for line in batch.splitlines() if line.lstrip().lower().startswith("start ")]
check(len(launches) == 2 and all("keep_alive.py" in line for line in launches),
      "the batch file starts both programs through the keeper", f"{len(launches)} launch lines")

if counts.failed:
    print(f"\n  {counts.failed} RED\n")
    raise SystemExit(1)
print(f"\n  {counts.passed}/{counts.passed} checks passed — all green\n")
