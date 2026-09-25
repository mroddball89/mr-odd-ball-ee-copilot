#!/usr/bin/env python3
"""
Module: plot_wake_vs_button.py
Purpose: Chart why the wake word was replaced by a button — the share of real calls each answers.
Author: LB
Date:   2026-09-23

    python media/scripts/plot_wake_vs_button.py

Reads   media/data/2026-09-09-wake-retrain-compare.csv   old_peak and new_peak, per clip
        media/data/2026-09-07-wake-fixtures.csv          the label that says what each clip IS
Writes  media/data/2026-09-23-wake-vs-button.csv         the numbers on the chart
        media/charts/2026-09-23-wake-vs-button.svg

## What this shows

Four ways of getting Mr Odd Ball's attention, and for each one, **what share of 53 recorded
real calls it actually answers.** Three of them are wake-word settings this project has shipped;
the fourth is the microphone button that replaced them on 2026-09-23.

No wake-word setting has ever cleared 53%. Not the one that ran longest (0.76 on the original
model, 41.5%), not the loosest one that was still safe (0.05 on the retrained model, 52.8%),
and not the one in the config today (0.20, 47.2%). A button is 53 of 53.

**Why that is not a threshold problem.** The retrained model's loudest not-a-call scores 0.0342,
and **24 of the 53 real calls score at or below it** — the model does not hear the phrase in them
at all. There is no number you can put in `config/oddball.toml` that reaches them, because any
threshold low enough would also fire on the noise. That is the bar drawn in grey on the chart,
and it is the argument: the remaining half is not waiting on tuning.

## Where these numbers come from, and what they are not

**No new measurement was taken for this chart.** It is an arithmetic re-reading of
`2026-09-09-wake-retrain-compare.csv`, which `media/scripts/compare_wake_models.py` produced by
scoring 77 fixture clips through both models. The classes and the one judgement call in them —
"Mister Odd Ball" without the "Hey" counts as a real call — are `plot_wake_retrain.classify`,
imported rather than restated, because two of LB's own charts disagreeing about how many calls
there are would be worse than either being wrong.

**The button's 100% is a property of a mouse click, not a measurement.** It is drawn at 53/53
because a button that is pressed fires; there is no distribution to sample. The honest caveat is
the one on the chart: a button answers every call it is *given*, and it can only be given one by
someone at the keyboard. This chart says nothing about hands-free use, which the button loses
outright — see the note on its face and D57.

**Three bars are three different configurations, not three thresholds on one model.** The first
is the 2026-08-11 model, the last two are the 2026-09-09 retrain. Comparing models at a shared
threshold is the wrong comparison — `plot_wake_retrain.py` explains why — so this chart compares
what LB actually LIVED WITH, and names the model on every bar so no reader has to guess.

## Colour

From `references/palette.md`, the same validated light-surface set the other twelve charts in
`media/` use, and the same three roles: the old model warm, the retrained model blue, the chosen
answer green. `scripts/validate_palette.js` was not re-run for this figure — there is no Node on
this workstation (2026-09-23) — and no new colour was introduced, which is the reason that is
acceptable rather than an excuse.
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from plot_wake_retrain import (COMPARE, FIXTURES, INK, INK_SOFT,        # noqa: E402
                              SURFACE, classify, esc, read_rows, wrap_text)

OUT_SVG = REPO / "media" / "charts" / "2026-09-23-wake-vs-button.svg"
OUT_CSV = REPO / "media" / "data" / "2026-09-23-wake-vs-button.csv"

# The same three roles as the sibling chart, so a reader moving between them is not relearning
# the colours: the 2026-08-11 model warm, the 2026-09-09 retrain blue, the answer that shipped
# green. The fourth is the muted ink, because "unreachable at any threshold" is not an option
# anybody chose — it is the ceiling the other bars are pressed against.
OLD = "#b8563e"
NEW = "#2a78d6"
CHOSEN = "#1f7a4d"
CEILING = "#9a9895"
GRID = "#e3e2df"

# 612 and not 560: the closing caveat is four wrapped lines and it overran the source
# credit at the old height. SVG has no flow layout — nothing errors, the text simply
# prints over whatever is already there, which is the same failure `wrap_text` exists
# for one level up. Rendered and looked at, which is the only way to see either.
W, H = 960, 612
BAR_X = 322                       # where the bars start; left of it is the category label
BAR_W = 500                       # 100% of the scale
BAR_H = 34
BAR_GAP = 22                      # 2px surface gap is the minimum; this reads as a list
TOP = 176


def bar_row(i: int) -> float:
    return TOP + i * (BAR_H + BAR_GAP)


def main() -> int:
    for path in (COMPARE, FIXTURES):
        if not path.exists():
            print(f"missing {path.relative_to(REPO).as_posix()} — run "
                  f"media/scripts/compare_wake_models.py first")
            return 1

    rows = read_rows(COMPARE)
    labels = {r["clip"]: r.get("label", "") for r in read_rows(FIXTURES)}
    calls, not_calls = classify(rows, labels)
    n = len(calls)

    def fires(subset: list[dict], column: str, threshold: float) -> int:
        return sum(1 for r in subset if float(r[column]) >= threshold)

    # The loudest thing that is NOT a call, under the model that ships. Any threshold at or below
    # it fires on noise, so it is the floor on tuning — and therefore the ceiling on recall.
    floor = max(float(r["new_peak"]) for r in not_calls)
    unreachable = sum(1 for r in calls if float(r["new_peak"]) <= floor)

    bars = [
        ("Wake word, 2026-08-11 model @ 0.76", "the threshold that ran longest",
         fires(calls, "old_peak", 0.76), OLD, fires(not_calls, "old_peak", 0.76)),
        ("Wake word, 2026-09-09 retrain @ 0.20", "what config/oddball.toml shipped",
         fires(calls, "new_peak", 0.20), NEW, fires(not_calls, "new_peak", 0.20)),
        ("Wake word, 2026-09-09 retrain @ 0.05", "the loosest setting still safe",
         fires(calls, "new_peak", 0.05), NEW, fires(not_calls, "new_peak", 0.05)),
        ("Button in the chat panel", "pressed on 2026-09-23, replacing all three",
         n, CHOSEN, 0),
    ]

    with OUT_CSV.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["how_he_is_called", "note", "real_calls_answered", "real_calls_total",
                         "share_pct", "false_fires_from_fixtures"])
        for label, note, hit, _colour, false in bars:
            writer.writerow([label, note, hit, n, f"{hit / n * 100:.1f}", false])
        writer.writerow(["— unreachable at ANY safe threshold —",
                         f"score at or under the loudest not-a-call ({floor:.4f})",
                         unreachable, n, f"{unreachable / n * 100:.1f}", ""])

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
        f'viewBox="0 0 {W} {H}" font-family="system-ui, -apple-system, Segoe UI, sans-serif">',
        f'<rect width="{W}" height="{H}" fill="{SURFACE}"/>',
        f'<text x="24" y="34" font-size="17" font-weight="600" fill="{INK}">'
        f'No wake-word setting ever answered half of LB&#8217;s calls. A button answers all '
        f'of them.</text>',
        f'<text x="24" y="56" font-size="12.5" fill="{INK_SOFT}">'
        f'Share of {n} recorded real calls that each method acts on &#8212; '
        f'percent. Fixtures scored 2026-09-09; chart 2026-09-23.</text>',
    ]

    intro, y = wrap_text(
        f"Every bar but the last is a wake-word configuration this project has actually run. "
        f"The grey bar is the reason none of them can be tuned up: {unreachable} of the {n} "
        f"calls score at or below {floor:.4f}, which is the loudest thing in the fixture set "
        f"that is NOT a call &#8212; so no threshold reaches them without also firing on noise.",
        24, 86, 12.5, INK_SOFT, 128)
    parts += intro

    # The scale. Gridlines every 25%, recessive, behind every bar INCLUDING the ceiling row —
    # a gridline that stops short of a bar makes that bar look like it is on a different scale,
    # which is exactly the thing this figure must not say about its own limit.
    options_bottom = bar_row(len(bars) - 1) + BAR_H
    ceiling_y = options_bottom + 44
    axis_bottom = ceiling_y + BAR_H + 8
    for pct in (0, 25, 50, 75, 100):
        x = BAR_X + BAR_W * pct / 100
        parts.append(f'<line x1="{x:.1f}" y1="{TOP - 14:.1f}" x2="{x:.1f}" '
                     f'y2="{axis_bottom:.1f}" stroke="{GRID}" stroke-width="1"/>')
        parts.append(f'<text x="{x:.1f}" y="{axis_bottom + 16:.1f}" font-size="11" '
                     f'fill="{INK_SOFT}" text-anchor="middle">{pct}%</text>')
    # A rule between the four things LB could choose and the one thing he could not.
    parts.append(f'<line x1="24" y1="{options_bottom + 22:.1f}" x2="{W - 24}" '
                 f'y2="{options_bottom + 22:.1f}" stroke="{GRID}" stroke-width="1"/>')

    for i, (label, note, hit, colour, false) in enumerate(bars):
        y0 = bar_row(i)
        width = BAR_W * hit / n
        parts.append(f'<text x="{BAR_X - 14:.1f}" y="{y0 + 15:.1f}" font-size="12.5" '
                     f'fill="{INK}" text-anchor="end">{esc(label)}</text>')
        parts.append(f'<text x="{BAR_X - 14:.1f}" y="{y0 + 30:.1f}" font-size="11" '
                     f'fill="{INK_SOFT}" text-anchor="end">{esc(note)}</text>')
        # 4px rounded end, anchored to the baseline at 0%. `rx` on a <rect> rounds BOTH ends;
        # the overlay square re-squares the one sitting on the axis.
        parts.append(f'<rect x="{BAR_X:.1f}" y="{y0:.1f}" width="{max(width, 4):.1f}" '
                     f'height="{BAR_H}" rx="4" fill="{colour}"/>')
        parts.append(f'<rect x="{BAR_X:.1f}" y="{y0:.1f}" width="4" height="{BAR_H}" '
                     f'fill="{colour}"/>')
        # Direct-labelled, every bar. Four of them, and the whole point of the figure is the
        # gap between two numbers — putting either in a legend would hide the comparison.
        inside = width > 120
        parts.append(
            f'<text x="{BAR_X + width + (-12 if inside else 10):.1f}" y="{y0 + 22:.1f}" '
            f'font-size="13" font-weight="600" '
            f'fill="{SURFACE if inside else INK}" '
            f'text-anchor="{"end" if inside else "start"}">'
            f'{hit}/{n} &#183; {hit / n * 100:.0f}%</text>')
        if false:
            # Beside its own bar, not out at the 100% mark: an annotation that far from the
            # thing it describes reads as a footnote about the chart rather than about the row.
            parts.append(f'<text x="{BAR_X + width + 12:.1f}" y="{y0 + 22:.1f}" font-size="11" '
                         f'fill="{OLD}">{false} false fire{"s" if false > 1 else ""} '
                         f'from the fixtures</text>')

    # The ceiling, drawn as what it is: not an option, a limit.
    y0 = ceiling_y
    width = BAR_W * (n - unreachable) / n
    parts.append(f'<text x="{BAR_X - 14:.1f}" y="{y0 + 15:.1f}" font-size="12.5" '
                 f'fill="{INK}" text-anchor="end">Best any threshold could ever do</text>')
    parts.append(f'<text x="{BAR_X - 14:.1f}" y="{y0 + 30:.1f}" font-size="11" '
                 f'fill="{INK_SOFT}" text-anchor="end">'
                 f'on the model that ships, at {floor:.4f}</text>')
    parts.append(f'<rect x="{BAR_X:.1f}" y="{y0:.1f}" width="{width:.1f}" height="{BAR_H}" '
                 f'rx="4" fill="{CEILING}"/>')
    parts.append(f'<rect x="{BAR_X:.1f}" y="{y0:.1f}" width="4" height="{BAR_H}" '
                 f'fill="{CEILING}"/>')
    parts.append(f'<text x="{BAR_X + width - 12:.1f}" y="{y0 + 22:.1f}" font-size="13" '
                 f'font-weight="600" fill="{SURFACE}" text-anchor="end">'
                 f'{n - unreachable}/{n} &#183; {(n - unreachable) / n * 100:.0f}%</text>')

    caveat, _ = wrap_text(
        "What the button loses, said here rather than in a footnote: hands-free use. A wake "
        "word can be called from across the room with solder in both hands; a button cannot be "
        "pressed from there at all. Its 53/53 is a property of a mouse click and not a "
        "measurement &#8212; it answers every call it is GIVEN. LB made that trade on "
        "2026-09-23 because the wake word was missing calls made from two feet away.",
        24, axis_bottom + 44, 11.5, INK_SOFT, 148)
    parts += caveat

    parts.append(f'<text x="24" y="{H - 12}" font-size="10.5" fill="{INK_SOFT}">'
                 f'Source: media/data/2026-09-09-wake-retrain-compare.csv &#183; '
                 f'redrawn by media/scripts/plot_wake_vs_button.py &#183; '
                 f'classes from plot_wake_retrain.classify</text>')
    parts.append("</svg>")

    OUT_SVG.write_text("\n".join(parts), encoding="utf-8")
    print(f"wrote {OUT_SVG.relative_to(REPO).as_posix()}")
    print(f"wrote {OUT_CSV.relative_to(REPO).as_posix()}")
    for label, _note, hit, _colour, false in bars:
        print(f"  {label:42s} {hit:2d}/{n}  {hit / n * 100:5.1f}%   {false} false")
    print(f"  {'unreachable at any safe threshold':42s} {unreachable:2d}/{n}  "
          f"{unreachable / n * 100:5.1f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
