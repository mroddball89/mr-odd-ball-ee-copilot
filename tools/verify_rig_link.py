#!/usr/bin/env python3
"""
Module:  verify_rig_link.py
Purpose: Prove the config validates, and that the bridge and the face agree with each other.
Author:  LB
Date:    2026-08-10 (as verify_wake.py; the wake-word checks were removed 2026-12-26)

    python tools/verify_rig_link.py

No microphone and no model. Exit 0 = all passed.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from orchestrator.hud_bridge import HudBridge  # noqa: E402
from orchestrator.settings import load_config  # noqa: E402

RESULTS: list[tuple[bool, str, str, str]] = []
_section = ""


def section(name: str) -> None:
    global _section
    _section = name


def check(ok: bool, msg: str, detail: str = "") -> bool:
    RESULTS.append((bool(ok), _section, msg, detail))
    return bool(ok)


# ============================================================ 1. configuration

section("config")

try:
    cfg = load_config()
    check(True, "config/oddball.toml loads and validates",
          f"mic={cfg['mic']['device']!r} port={cfg['hud']['port']}")
except Exception as exc:  # noqa: BLE001
    check(False, "config/oddball.toml loads and validates", f"{type(exc).__name__}: {exc}")
    cfg = None

if cfg:
    # Take the REAL config and break exactly one value. A hand-written stub would be missing
    # every other key and fail on the first of those instead.
    bad = REPO_ROOT / "config" / "_bad.toml"
    try:
        original = (REPO_ROOT / "config" / "oddball.toml").read_text(encoding="utf-8")
        # Derived from the CURRENT value, so tuning it cannot turn this check into a no-op.
        anchor = f"listen_s = {cfg['mic']['listen_s']}"
        assert anchor in original, f"cannot find {anchor!r} in the config to break"
        bad.write_text(original.replace(anchor, "listen_s = -1.0"), encoding="utf-8")
        try:
            load_config(bad)
            check(False, "an out-of-range value is rejected at load", "it was accepted")
        except ValueError as exc:
            ok = "listen_s" in str(exc)
            check(ok, "an out-of-range value is rejected at load",
                  str(exc).split(": ", 1)[-1] if ok else f"rejected, but for another reason: {exc}")
        except KeyError as exc:
            check(False, "an out-of-range value is rejected at load",
                  f"failed on a missing key instead, so the range rule went untested: {exc}")
    except AssertionError as exc:
        check(False, "an out-of-range value is rejected at load", str(exc))
    finally:
        bad.unlink(missing_ok=True)

# ============================================================ 2. the bridge

section("bridge")


async def bridge_roundtrip() -> tuple[bool, str]:
    """Start the real server, connect a real client, and confirm what arrives."""
    from websockets.asyncio.client import connect

    bridge = HudBridge("127.0.0.1", 8799, "sleeping")
    server = await bridge.start()
    try:
        async with connect("ws://127.0.0.1:8799") as ws:
            # A rig opened mid-session must be told the current state, not left on its default.
            # Before anything has happened that state is the RESTING one — he must not be
            # described as awake to a client that connects before the first real event.
            first = json.loads(await asyncio.wait_for(ws.recv(), timeout=2))
            if first != {"type": "state", "value": "sleeping"}:
                return False, f"new client got {first}, expected the resting state"

            await bridge.broadcast({"type": "state", "value": "listening"})
            await bridge.broadcast({"type": "gesture", "value": "startle"})
            got = [
                json.loads(await asyncio.wait_for(ws.recv(), timeout=2)),
                json.loads(await asyncio.wait_for(ws.recv(), timeout=2)),
            ]
            want = [
                {"type": "state", "value": "listening"},
                {"type": "gesture", "value": "startle"},
            ]
            if got != want:
                return False, f"got {got}, expected {want}"

            # And a client connecting later must see the updated state, not the stale default.
            async with connect("ws://127.0.0.1:8799") as ws2:
                late = json.loads(await asyncio.wait_for(ws2.recv(), timeout=2))
                if late != {"type": "state", "value": "listening"}:
                    return False, f"late client got {late}, expected the updated state"

        return True, "state replay, broadcast order, and late-join all correct"
    finally:
        server.close()


try:
    ok, detail = asyncio.run(bridge_roundtrip())
    check(ok, "the rig bridge serves, broadcasts, and replays current state", detail)
except Exception as exc:  # noqa: BLE001
    check(False, "the rig bridge serves, broadcasts, and replays current state",
          f"{type(exc).__name__}: {exc}")


def rig_understands() -> tuple[bool, str]:
    """The names broadcast must exist in the rig, or the wire is talking to nobody."""
    rig = (REPO_ROOT / "hud" / "face-preview.html").read_text(encoding="utf-8")
    states = set(__import__("re").findall(r'data-s="(\w+)"', rig))
    gestures = set(__import__("re").findall(r'data-g="(\w+)"', rig))
    sent_states = {"idle", "listening", "sleeping"}
    sent_gestures = {"startle"}
    missing = (sent_states - states) | (sent_gestures - gestures)
    if missing:
        return False, f"the rig has no {sorted(missing)}"
    return True, f"states {sorted(sent_states)} and gesture 'startle' all exist in the rig"


def rig_boots_asleep() -> tuple[bool, str]:
    """He must be ASLEEP the moment the rig is on screen, before any server speaks to it.

    Checked statically because the failure is invisible in review and obvious only on the
    couch: a rig that boots awake has already spent the change a press is supposed to cause. Three things have to agree, and they live in three different places, which is
    exactly why this is a check rather than a comment:

      - the boot constant itself is `sleeping`
      - `state`, `T` and the eased current values are all seeded from it, not from a second
        hardcoded set of numbers that used to describe `idle`
      - the pressed button in the static markup is the sleeping one, so the panel is not
        wrong for the frames before the script runs
    """
    import re

    rig = (REPO_ROOT / "hud" / "face-preview.html").read_text(encoding="utf-8")

    m = re.search(r'const\s+BOOT\s*=\s*"(\w+)"', rig)
    if not m:
        return False, "no `const BOOT` in the rig — the boot state is hardcoded somewhere"
    if m.group(1) != "sleeping":
        return False, f"the rig boots into {m.group(1)!r}, not 'sleeping'"

    for decl in (r'let\s+state\s*=\s*BOOT', r'let\s+T\s*=\s*STATES\[BOOT\]',
                 r'snapTo\(T\)', r'setState\(BOOT\)'):
        if not re.search(decl, rig):
            return False, f"the rig never does `{decl}` — boot state and drawn state can drift"

    # The one that would silently undo all of the above: seeding the eased values with the old
    # awake literals would make him animate from awake into sleep on every page load.
    if re.search(r'const\s+C\s*=\s*\{[^}]*eye\s*:\s*1\b', rig):
        return False, "the eased values are still hardcoded awake — he slumps into sleep on load"

    pressed = re.findall(r'data-s="(\w+)"[^>]*aria-pressed="true"', rig)
    if pressed != ["sleeping"]:
        return False, f"the markup marks {pressed or 'nothing'} as pressed, expected ['sleeping']"

    return True, "boots asleep: BOOT='sleeping', state/T/C all seeded from it, markup agrees"


try:
    ok, detail = rig_boots_asleep()
    check(ok, "he boots asleep, so a press has something to change", detail)
except Exception as exc:  # noqa: BLE001
    check(False, "he boots asleep, so a press has something to change",
          f"{type(exc).__name__}: {exc}")


try:
    ok, detail = rig_understands()
    check(ok, "every name this pipeline sends exists in the rig", detail)
except Exception as exc:  # noqa: BLE001
    check(False, "every name this pipeline sends exists in the rig", f"{type(exc).__name__}: {exc}")

if __name__ == "__main__":
    # ------------------------------------------------------------------ report
    failed = [r for r in RESULTS if not r[0]]
    last = ""
    print()
    for ok, sec, msg, detail in RESULTS:
        if sec != last:
            print(f"  {sec}")
            last = sec
        print(f"   {'PASS' if ok else 'FAIL'}  {msg}")
        if detail:
            print(f"           {detail}")
    print(f"\n  {len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed\n")
    sys.exit(1 if failed else 0)
