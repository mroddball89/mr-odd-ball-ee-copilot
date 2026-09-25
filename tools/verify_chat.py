#!/usr/bin/env python3
"""
Module:  verify_chat.py
Purpose: Prove the chat channel — both directions, and that the rig speaks the same protocol.
Author:  LB
Date:    2026-08-19

    python tools/verify_chat.py

No model, no audio, no key. A real WebSocket on a real ephemeral port, because the thing being
tested IS the transport and a mocked socket would test the mock.

## The check that has caught this before

`verify_speech.py` has a check that reads: *"the rig actually handles the message type the
bridge sends"*. It exists because the two halves are a Python file and an HTML file with a
JSON contract between them and no compiler in the middle — the bridge can broadcast
`{"type": "card"}` forever while the rig quietly ignores it, and everything looks fine from
both sides in isolation.

Section 3 does that for every new message type at once, in both directions: every type the
bridge can send must appear in the rig's dispatch, and every type the rig can send must be one
the turn loop knows how to drain.
"""

from __future__ import annotations

import ast
import asyncio
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.harness_lib import bootstrap, check, counts as _tally, section  # noqa: E402

bootstrap()


import websockets                                                    # noqa: E402

from engine.response import Card, CardKind, Pending                  # noqa: E402
from orchestrator.hud_bridge import HISTORY, HudBridge, _REPLAYABLE   # noqa: E402

RIG = Path(__file__).resolve().parents[1] / "hud" / "face-preview.html"


async def collect(ws, n: int, timeout: float = 2.0) -> list[dict]:
    """Read up to n messages, giving up rather than hanging a harness."""
    out = []
    for _ in range(n):
        try:
            out.append(json.loads(await asyncio.wait_for(ws.recv(), timeout)))
        except (asyncio.TimeoutError, websockets.ConnectionClosed):
            break
    return out


async def run() -> None:
    bridge = HudBridge(host="127.0.0.1", port=0)
    server = await bridge.start()
    port = next(iter(server.sockets)).getsockname()[1]
    url = f"ws://127.0.0.1:{port}"

    # =====================================================================================
    section("1. outbound — the panel is told what happened")
    # =====================================================================================

    async with websockets.connect(url) as ws:
        first = json.loads(await asyncio.wait_for(ws.recv(), 2.0))
        check(first.get("type") == "state",
              "a new client is told his state before anything else", f"{first}")

        bridge.say_line("you", "how wide for 3 amps")
        bridge.say_line("oddball", "You need about ninety three mils.")
        bridge.set_route("hardware")
        bridge.show_card(Card(CardKind.CODE, "Wants to run", "ls -la", "bash"))
        bridge.set_mode("quiz")
        bridge.ask_approval(Pending("os", {"command": "ls"}, "Should I list them?", "ls -la"))

        got = await collect(ws, 6)
        kinds = [m["type"] for m in got]
        check(kinds == ["transcript", "transcript", "route", "card", "mode", "pending"],
              "every chat message reaches the panel, in order", f"{kinds}")

        you = [m for m in got if m["type"] == "transcript" and m["role"] == "you"]
        check(you and you[0]["value"] == "how wide for 3 amps",
              "a transcript line carries its role and text")

        card = [m for m in got if m["type"] == "card"][0]["value"]
        check(card["kind"] == "code" and card["lang"] == "bash" and card["body"] == "ls -la",
              "a Card serialises with kind, lang and body intact", f"{card}")

        pending = [m for m in got if m["type"] == "pending"][0]["value"]
        check(pending["shown"] == "ls -la" and pending["spoken"] == "Should I list them?",
              "a Pending crosses with BOTH strings — the paraphrase and the exact command",
              f"{pending}")
        check(pending["spoken"] != pending["shown"],
              "and they are different, which is the whole point of asking by voice (D4)")

        bridge.clear_pending()
        cleared = await collect(ws, 1)
        check(cleared and cleared[0]["value"] is None,
              "clear_pending takes the buttons away", f"{cleared}")

        # An empty line is not a line. Piper says nothing for it and a blank bubble is noise.
        bridge.say_line("oddball", "   ")
        bridge.set_route("math")
        after = await collect(ws, 2)
        check([m["type"] for m in after] == ["route"],
              "a blank transcript line is dropped rather than shown",
              f"{[m['type'] for m in after]}")

    # =====================================================================================
    section("2. inbound — the panel talks back")
    # =====================================================================================

    async with websockets.connect(url) as ws:
        await collect(ws, HISTORY + 1, timeout=0.4)          # drain the replay
        await ws.send(json.dumps({"type": "text", "value": "what is ohms law"}))
        await ws.send(json.dumps({"type": "approve", "value": True}))
        await ws.send("not json at all")
        await ws.send(json.dumps({"no_type": 1}))
        await ws.send(json.dumps(["a list, not an object"]))
        await asyncio.sleep(0.35)

        drained = bridge.drain_inbound()
        kinds = [m["type"] for m in drained]
        check(kinds == ["text", "approve"],
              "typed text and an approve click arrive; malformed input is discarded",
              f"{kinds}")
        check(drained[0]["value"] == "what is ohms law", "the typed question survives intact")
        check(drained[1]["value"] is True, "the approve click carries its boolean")
        check(bridge.drain_inbound() == [],
              "draining twice does not replay — the queue is consumed")

    # =====================================================================================
    section("3. the rig speaks the same protocol")
    # =====================================================================================

    rig = RIG.read_text(encoding="utf-8")

    # Every type the bridge can broadcast must be dispatched by the rig. This is the check
    # that catches the two halves drifting, because nothing else can: it is a Python file and
    # an HTML file with a JSON contract and no compiler between them.
    for kind in ("state", "gesture", "mouth", "transcript", "card", "route", "mode", "pending"):
        check(f'"{kind}"' in rig, f"the rig handles {kind!r} messages")

    for element in ("chatLog", "chatRoute", "chatMode", "chatPending", "pendingQ",
                    "pendingCmd", "btnApprove", "btnDeny", "chatForm", "chatInput", "chatTalk"):
        check(f'id="{element}"' in rig, f"the rig has the {element!r} element the script writes")

    # Quiz mode's escape hatch, and it has to be a BUTTON. `Engine.leave_quiz` has two callers,
    # and Stage 26 removed the reach of both: `quiz_heard_nothing`'s silent-turn counter needs a
    # turn to re-arm itself (`conversation_s` is now 0) and `on_detect` needs the wake word (now
    # off). A chip that only NAMES the exit phrase leaves quiz mode with one exit, and that exit
    # a phrase `base.en` has to transcribe correctly — which is what `leave_quiz`'s own docstring
    # calls the trap it exists to prevent.
    check('<button id="chatMode"' in rig,
          "the QUIZ MODE chip is a button, so quiz mode can be left without a microphone",
          "engine/core.leave_quiz: 'the way out that does not depend on being heard correctly'")

    # ...and every type the rig can SEND must be one the turn loop knows what to do with.
    check('"type": "text"' in rig or '{ type: "text"' in rig or 'type: "text"' in rig,
          "the rig sends typed questions as 'text'")
    check('type: "approve"' in rig or '"type": "approve"' in rig,
          "the rig sends gate decisions as 'approve'")

    check('type: "talk"' in rig or '"type": "talk"' in rig,
          "the rig sends a press of the microphone button as 'talk'",
          "this replaced the wake word on 2026-09-23 — if the rig stops sending it there is no "
          "way left to open the microphone at all")

    turn_src = (Path(__file__).resolve().parents[1] / "engine" / "turn.py").read_text(encoding="utf-8")
    check('"approve"' in turn_src,
          "the turn loop reads 'approve' off the inbound queue — a button IS a spoken yes")

    # The other end of `talk`, checked by PARSING rather than grepping, because the string
    # "talk" appears in this repo's prose more often than in its code — and a check that goes
    # green on a comment is the failure section 3 already records twice.
    #
    # Both halves are asserted. `_typed_thread` has to RECOGNISE the message, and `hand_back`
    # has to DROP it: a press returned to the queue while a turn owns the microphone goes round
    # the loop until the turn ends and then opens the microphone seconds too late.
    rv_tree = ast.parse((Path(__file__).resolve().parents[1] / "engine" / "run_voice.py")
                        .read_text(encoding="utf-8"))
    typed_fn = next((n for n in ast.walk(rv_tree) if isinstance(n, ast.FunctionDef)
                     and n.name == "_typed_thread"), None)
    if typed_fn is not None:
        hand_back_fn = next((n for n in ast.walk(typed_fn) if isinstance(n, ast.FunctionDef)
                             and n.name == "hand_back"), None)
        talk_in_drain = [n for n in ast.walk(typed_fn)
                         if isinstance(n, ast.Constant) and n.value == "talk"
                         and not (hand_back_fn is not None
                                  and hand_back_fn.lineno <= n.lineno <= hand_back_fn.end_lineno)]
        check(bool(talk_in_drain),
              "and the typed channel's drain loop recognises 'talk'",
              "nothing else reads the inbound queue when no turn is running, so a `talk` the "
              "drain loop does not know about is a button wired to nothing")
        check(hand_back_fn is not None and any(
                  isinstance(n, ast.Constant) and n.value == "talk"
                  for n in ast.walk(hand_back_fn)),
              "and hand_back drops a press instead of returning it to the queue",
              "a returned press opens the microphone after the turn it was too late for")

        # `hand_back` only ever sees a press that arrived in a LATER drain. One sitting behind a
        # typed question in the SAME batch is reached after `answer_typed` has returned — tens
        # of seconds — with `in_turn` cleared again, so it would open a real capture for a press
        # LB has stopped waiting on. The guard is a flag set on the typed branch and tested on
        # the talk branch.
        check(any(isinstance(nd, ast.Name) and nd.id == "ran_a_turn"
                  for nd in ast.walk(typed_fn)),
              "and a press queued behind a typed question in ONE batch is dropped as stale",
              "without this, a press made at the same moment as hitting Enter opens the "
              "microphone when the typed answer finishes, half a minute later")

    # `in_turn`, not `turn_jobs`, is what says a turn is running. `_turn_thread` dequeues BEFORE
    # it runs, so the queue is empty for the whole of a turn and its maxsize cannot serialise
    # anything. With `--wake-word` there are two producers, and queueing before claiming let
    # both succeed — the second turn then ran with `in_turn` clear, blocked forever on a frame
    # that would never come, and left the rig stuck on `listening` for the session.
    start_fn = next((n for n in ast.walk(rv_tree) if isinstance(n, ast.FunctionDef)
                     and n.name == "start_listening"), None)
    check(start_fn is not None, "run_voice.py has a start_listening to reason about")
    if start_fn is not None:
        sets = [n.lineno for n in ast.walk(start_fn) if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute) and n.func.attr == "set"
                and isinstance(n.func.value, ast.Name) and n.func.value.id == "in_turn"]
        puts = [n.lineno for n in ast.walk(start_fn) if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute) and n.func.attr == "put_nowait"]
        check(bool(sets) and bool(puts) and min(sets) < min(puts),
              "start_listening claims in_turn BEFORE it queues the job",
              f"in_turn.set() at {sets}, put_nowait at {puts} — queueing first leaves a window "
              f"in which the wake detector is still being fed and can queue a second turn")
        check(any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                  and n.func.attr == "clear" and isinstance(n.func.value, ast.Name)
                  and n.func.value.id == "in_turn" for n in ast.walk(start_fn)),
              "and gives it back if the job could not be queued",
              "a claim with no turn behind it is a microphone nothing will ever release")

    # Scanned with COMMENTS STRIPPED, and that is not fussiness — the first version of this
    # check went red on the comment that promises never to use innerHTML. That is the third
    # time this project has hit the same shape (STATE.md's grep-vs-AST on `shell=True`, and
    # the script-tag literal in this same file), so the rule is worth stating once: a check
    # that punishes documenting the rule is a check that gets deleted. Scan the code.
    code = re.sub(r"//[^\n]*", "", rig)
    check("textContent" in code and "innerHTML" not in code,
          "cards render through textContent, never innerHTML",
          "this panel shows model output and shell output verbatim, so markup in a datasheet "
          "must render AS TEXT")

    check('data-chat="on"' in rig, "the rig has a ?chat=1 mode distinct from ?solo=1")

    # =====================================================================================
    section("4. a late joiner sees the conversation, not an empty column")
    # =====================================================================================

    async with websockets.connect(url) as ws:
        replayed = await collect(ws, 20, timeout=0.5)
        kinds = {m["type"] for m in replayed}
        check("transcript" in kinds and "card" in kinds,
              "a client connecting mid-session is replayed the chat so far", f"{sorted(kinds)}")
        check("mouth" not in kinds and "gesture" not in kinds,
              "but NOT momentary face messages — a replayed mouth position freezes his jaw",
              f"{sorted(kinds)}")
        check(_REPLAYABLE == {"transcript", "card", "route", "mode"},
              "and the replayable set is exactly the chat types", f"{_REPLAYABLE}")

    # The cap is what stops a long session turning the bridge into a memory leak.
    #
    # The sleep is required, not cosmetic: say_line goes through broadcast_threadsafe, which
    # SCHEDULES the coroutine on the loop rather than running it. Without yielding, only the
    # handful that happened to get scheduled are counted — the first version of this check
    # asserted 40 and measured 6, and the bug was entirely in the test.
    for i in range(HISTORY + 25):
        bridge.say_line("you", f"line {i}")
    await asyncio.sleep(0.4)
    check(len(bridge._history) == HISTORY,
          f"the replay buffer is capped at {HISTORY}", f"{len(bridge._history)}")

    # =====================================================================================
    section("5. who owns the inbound queue — STRUCTURAL checks on run_voice.py")
    # =====================================================================================
    #
    # Read this section knowing what it is: assertions about the SHAPE of `_typed_thread`, not
    # about its behaviour. It is a nested closure inside `main()`, built from a bridge, a turn,
    # a detector and three events, so there is no seam to drive it through from here — and
    # inventing one would mean testing the seam.
    #
    # Shape is still worth pinning, because both bugs it guards were shape:
    #
    #   * The `in_turn` test sat BELOW the `type != "text"` filter, so an `approve` was dropped
    #     before it could be handed back. The gate and this loop both drain every ~0.2s, so
    #     whenever this loop won the race the click vanished and the gate ran to its timeout —
    #     and a timed-out gate declines. An Approve button that sometimes does nothing, on the
    #     path that runs shell commands.
    #   * `put_nowait` sat bare in the drain loop, so `queue.Full` escaped both loops and ENDED
    #     the thread. After that, typing did nothing at all for the rest of the session.
    #
    # Parsed, not grepped. This file already learned that lesson once — see the note in
    # section 3 about the check that went red on a comment describing the rule.

    run_voice_src = (Path(__file__).resolve().parents[1] / "engine" / "run_voice.py")
    tree = ast.parse(run_voice_src.read_text(encoding="utf-8"))
    typed = next((n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "_typed_thread"), None)
    check(typed is not None, "run_voice.py still has a _typed_thread to reason about")

    if typed is not None:
        def mentions(node, name: str) -> bool:
            return any(isinstance(x, ast.Name) and x.id == name for x in ast.walk(node))

        loop = next((n for n in ast.walk(typed) if isinstance(n, ast.While)), None)
        check(loop is not None, "and it still drains in a while loop")

        owner_ifs = [n for n in ast.walk(loop) if isinstance(n, ast.If) and mentions(n.test, "in_turn")]
        text_ifs = [n.lineno for n in ast.walk(loop) if isinstance(n, ast.If)
                    and any(isinstance(c, ast.Constant) and c.value == "text"
                            for c in ast.walk(n.test))]
        check(bool(owner_ifs) and bool(text_ifs), "both the ownership test and the type filter exist")
        if owner_ifs and text_ifs:
            # THE check. Ownership is decided before the batch is filtered by type, so a message
            # this loop does not want is still handed back rather than consumed.
            check(min(n.lineno for n in owner_ifs) < min(text_ifs),
                  "the in_turn ownership test comes BEFORE the type filter",
                  f"in_turn at line {min(n.lineno for n in owner_ifs)}, "
                  f"'text' filter at line {min(text_ifs)} — an approve drained while a gate is "
                  f"open must go back on the queue, not be skipped off it")

            owner = min(owner_ifs, key=lambda n: n.lineno)
            check(any(isinstance(s, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == "conversation_until"
                              for t in s.targets)
                      for s in ast.walk(owner)),
                  "and a typed line closes the conversation window instead of waiting it out",
                  "in_turn stays SET for the whole of an open conversation, so without this a "
                  "question typed just after a spoken one waits up to conversation_s")

        def handles_full(node: ast.Try) -> bool:
            for handler in node.handlers:
                if handler.type is None:
                    return True
                for x in ast.walk(handler.type):
                    if isinstance(x, ast.Attribute) and x.attr == "Full":
                        return True
                    if isinstance(x, ast.Name) and x.id in ("Exception", "BaseException"):
                        return True
            return False

        guarded = [(t.lineno, t.end_lineno) for t in ast.walk(typed)
                   if isinstance(t, ast.Try) and handles_full(t)]
        puts = [c.lineno for c in ast.walk(typed) if isinstance(c, ast.Call)
                and isinstance(c.func, ast.Attribute) and c.func.attr == "put_nowait"]
        check(bool(puts) and all(any(lo <= p <= hi for lo, hi in guarded) for p in puts),
              "every put_nowait is inside a try that catches a full queue",
              f"put_nowait at {puts}, guarded ranges {guarded} — a bare one here kills the "
              f"thread, and typing stays dead for the rest of the session")

        check(loop is not None and any(isinstance(s, ast.Try) for s in loop.body),
              "the drain loop body is wrapped, so one bad message cannot end the channel",
              "this is the channel that works when the microphone does not")

        # The one that was actually killing it on the Pi, 2026-08-24. `_listen_thread` calls
        # `stop.set()` when the audio device goes away — correct for everything that reads
        # audio. The typed channel looped on that same event, so a microphone that stopped
        # enumerating ended the channel built to survive a microphone that stops enumerating.
        # It exited 0.08s after start, having drained nothing, with the socket still up.
        check(loop is not None and not mentions(loop.test, "stop"),
              "the typed channel does NOT end when the microphone thread sets `stop`",
              f"loop condition is {ast.unparse(loop.test) if loop is not None else '?'} — the "
              f"channel that exists BECAUSE the microphone is unreliable cannot be shut down "
              f"by the microphone being unreliable")
        check(loop is not None and mentions(loop.test, "closing"),
              "it ends on `closing`, which only the shutdown path sets")

    listen = next((n for n in ast.walk(tree)
                   if isinstance(n, ast.FunctionDef) and n.name == "_listen_thread"), None)
    if listen is not None:
        # And the other half of that contract: losing the microphone must not set `closing`.
        for handler in (h for n in ast.walk(listen) if isinstance(n, ast.Try) for h in n.handlers):
            names = {x.value.id for x in ast.walk(handler)
                     if isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name)}
            if "stop" in names:
                check("closing" not in names,
                      "a lost microphone sets `stop` and never `closing`",
                      "the audio threads end; the typed channel carries on")

    server.close()
    await server.wait_closed()


if __name__ == "__main__":
    asyncio.run(run())

    print("\n" + "=" * 78)
    print(f"  {_tally.passed + _tally.failed} checks, {_tally.passed} passed, {_tally.failed} failed")
    print("=" * 78)
    if _tally.failed:
        print(f"\n  {_tally.failed} RED\n")
        raise SystemExit(1)
    print(f"\n  {_tally.passed}/{_tally.passed} checks passed — all green\n")
    raise SystemExit(0)
