#!/usr/bin/env python3
"""
Module:  measure_claude_vs_gemini.py
Purpose: Time the same questions, through the real agents, on Claude and on Gemini.
Author:  LB
Date:    2026-12-27

    python media/scripts/measure_claude_vs_gemini.py            # writes media/data/*.csv

Uses the real models: about 10 calls on the Claude plan, and about 10 Gemini calls out of 20 a
day per model. The questions are made up, and the conversation log and vault are temporary.
The two services run at the same time, so both see the same network.
"""

from __future__ import annotations

import csv
import json
import os
import platform
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

QUESTIONS = [
    ("persona", "Tell me a joke about capacitors."),
    ("persona", "What limits how fast an op-amp output can change?"),
    ("persona", "Why does a transistor need a base resistor?"),
    ("math", "What is the cutoff frequency of an RC filter with 4.7k and 22 nanofarads?"),
    ("hardware", "What trace width do I need for 3 amps on 1oz external copper with a 10C rise?"),
    ("os", "How much free space is on my C drive?"),
]


def one_service(brain: str) -> None:
    """Ask every question on one service, printing a JSON row for each."""
    os.environ["ODDBALL_BRAIN"] = brain
    from tools.harness_env import isolate
    isolate()
    from agents.hardware_agent import run_hardware_agent
    from agents.math_agent import run_math_agent
    from agents.os_agent import propose_os_action
    from agents.persona_agent import run_persona_agent
    ask = {"persona": run_persona_agent, "math": run_math_agent, "hardware": run_hardware_agent,
           "os": lambda q: propose_os_action(q).raw}          # proposes a command, runs nothing
    for route, question in QUESTIONS:
        started = time.monotonic()
        try:
            answer, ok = ask[route](question), True
        except Exception as exc:                                          # noqa: BLE001
            answer, ok = f"{type(exc).__name__}: {str(exc)[:120]}", False
        print("ROW" + json.dumps({"service": brain, "route": route, "question": question,
                                  "seconds": round(time.monotonic() - started, 2), "ok": ok,
                                  "answer": " ".join(str(answer).split())[:300]}), flush=True)


def main() -> int:
    if len(sys.argv) > 1:
        one_service(sys.argv[1])
        return 0
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    runs = [subprocess.Popen([sys.executable, __file__, brain], env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, encoding="utf-8")
            for brain in ("claude", "gemini")]
    rows, notes = [], []
    for run in runs:
        out, err = run.communicate(timeout=180)
        rows += [json.loads(line[3:]) for line in out.splitlines() if line.startswith("ROW")]
        notes += [line for line in err.splitlines() if "fall" in line or "Error" in line]
    now = datetime.now()
    target = ROOT / "media" / "data" / f"{now:%Y-%m-%d}-claude-vs-gemini.csv"
    with target.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    from engine.claude_brain import CLAUDE_EFFORT, CLAUDE_MODEL
    from engine.models import AGENT_MODEL, PERSONA_FALLBACK_MODEL
    target.with_suffix(".meta.json").write_text(json.dumps({
        "taken": now.isoformat(timespec="minutes"), "claude": f"{CLAUDE_MODEL}, {CLAUDE_EFFORT}",
        "gemini_agents": AGENT_MODEL, "gemini_persona_backup": PERSONA_FALLBACK_MODEL,
        "python": platform.python_version(), "fallback_notes": notes}, indent=2), encoding="utf-8")
    for row in rows:
        print(row["service"], row["route"], row["seconds"], row["ok"], row["answer"][:170])
    print("\n".join(n[:220] for n in notes))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
