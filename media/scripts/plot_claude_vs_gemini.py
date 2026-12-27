#!/usr/bin/env python3
"""
Module:  plot_claude_vs_gemini.py
Purpose: Draw claude-vs-gemini.svg from the newest CSV.
Author:  LB
Date:    2026-12-27

    python media/scripts/plot_claude_vs_gemini.py
"""

from __future__ import annotations

import csv
from html import escape
from pathlib import Path

MEDIA = Path(__file__).resolve().parents[1]
LABELS = ["Tell a joke", "Op-amp speed limit", "Why a base resistor", "RC filter cutoff",
          "PCB trace width", "Free disk space"]
COLOURS = {"claude": "#C15F3C", "gemini": "#4C7FE0"}
WIDTH, LEFT, RIGHT, TOP, BAND = 900, 190, 130, 100, 56


def main() -> int:
    source = sorted((MEDIA / "data").glob("*-claude-vs-gemini.csv"))[-1]
    with source.open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    runs = {name: [r for r in rows if r["service"] == name] for name in COLOURS}
    scale = (WIDTH - LEFT - RIGHT) / 60
    bottom = TOP + BAND * len(LABELS)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {bottom + 90}" '
           'font-family="Segoe UI, sans-serif" font-size="14" fill="#1B2430">',
           f'<rect width="{WIDTH}" height="{bottom + 90}" fill="#fff"/>',
           '<text x="24" y="34" font-size="20" font-weight="600">'
           'Time to an answer: Claude and the models before, same questions</text>']
    for i, (name, text) in enumerate((("claude", "Claude Opus 5.6"), ("gemini", "Before (mainly Gemini)"))):
        out.append(f'<rect x="{24 + i * 170}" y="54" width="12" height="12" rx="2" '
                   f'fill="{COLOURS[name]}"/><text x="{42 + i * 170}" y="65">{text}</text>')
    for tick in range(0, 61, 10):
        x = LEFT + tick * scale
        out.append(f'<path d="M{x} {TOP - 8}V{bottom}" stroke="#DCE3EC"/><text x="{x}" '
                   f'y="{bottom + 20}" text-anchor="middle" fill="#5C6B7F">{tick}</text>')
    out.append(f'<text x="{LEFT + 30 * scale}" y="{bottom + 42}" text-anchor="middle" '
               'fill="#5C6B7F">seconds (shorter is better)</text>')
    for i, label in enumerate(LABELS):
        y = TOP + i * BAND
        out.append(f'<text x="{LEFT - 12}" y="{y + 25}" text-anchor="end">{escape(label)}</text>')
        for j, name in enumerate(COLOURS):
            row = runs[name][i]
            wide = float(row["seconds"]) * scale
            note = "" if row["ok"] == "True" else ", failed"
            out.append(f'<rect x="{LEFT}" y="{y + j * 21}" width="{wide:.1f}" height="19" rx="3" '
                       f'fill="{COLOURS[name]}"/><text x="{LEFT + wide + 6:.1f}" '
                       f'y="{y + j * 21 + 14}">{float(row["seconds"]):.1f} s{note}</text>')
    out.append(f'<text x="24" y="{bottom + 72}" font-size="12" fill="#5C6B7F">Taken '
               f'{source.name[:10]}, one run each, both at once. Gemini was overloaded (503 errors) '
               'at the time. Includes his tools, not his voice.</text></svg>')
    (MEDIA / "charts" / "claude-vs-gemini.svg").write_text("\n".join(out), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
