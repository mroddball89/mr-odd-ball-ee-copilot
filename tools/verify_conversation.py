#!/usr/bin/env python3
"""
Module:  verify_conversation.py
Purpose: Prove who owns the microphone: button presses, typed lines, and ending a conversation.
Author:  LB
Date:    2026-12-26

    python tools/verify_conversation.py

No microphone, no model, no key. This drives the real `engine/conversation.py` with a stub
bridge and a stub turn. `tools/verify_chat.py` section 5 checks the SHAPE of the same code; that
was the only option while it was a closure inside `run_voice.main()`.
"""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.harness_lib import bootstrap, check, counts, section        # noqa: E402

bootstrap()

from engine.conversation import Conversation                           # noqa: E402

REST = "sleeping"

logging.disable(logging.CRITICAL)      # section 3 makes an answer fail on purpose


class StubBridge:
    """Records what the face was told, and holds the inbound queue."""

    def __init__(self, size: int = 50) -> None:
        self.inbound: queue.Queue = queue.Queue(maxsize=size)
        self.states: list[str] = []
        self.gestures: list[str] = []
        self.lines: list[tuple[str, str]] = []

    def drain_inbound(self) -> list[dict]:
        got = []
        while not self.inbound.empty():
            got.append(self.inbound.get_nowait())
        return got

    def set_state(self, value: str) -> None:
        self.states.append(value)

    def play_gesture(self, name: str) -> None:
        self.gestures.append(name)

    def say_line(self, role: str, text: str) -> None:
        self.lines.append((role, text))


class StubLoop:
    """Records the timers that were asked for. Nothing fires."""

    def __init__(self) -> None:
        self.delays: list[float] = []
        self.cancelled = 0

    def call_later(self, delay: float, _fn):
        self.delays.append(delay)
        return SimpleNamespace(cancel=self._cancel)

    def _cancel(self) -> None:
        self.cancelled += 1

    def call_soon_threadsafe(self, fn) -> None:
        fn()


class StubTurn:
    """A turn whose typed answer is instant, or raises."""

    def __init__(self, fails: bool = False) -> None:
        self.typed: list[str] = []
        self.fails = fails

    def answer_typed(self, text: str) -> None:
        self.typed.append(text)
        if self.fails:
            raise RuntimeError("the agent fell over")


def build(conversation_s: float = 0.0, engine=None, size: int = 50):
    bridge, loop = StubBridge(size), StubLoop()
    convo = Conversation(bridge, engine or SimpleNamespace(mode="normal"), loop, REST,
                         listen_s=8.0, conversation_s=conversation_s)
    return convo, bridge, loop


def heard(text: str = "", intent: str = ""):
    return SimpleNamespace(heard=text, intent=intent)


def run_typed(convo: Conversation, turn, done, timeout: float = 5.0) -> threading.Thread:
    """Run the real typed channel until `done()` is true. Leaves it running."""
    convo._turn = turn
    worker = threading.Thread(target=convo._typed_thread, daemon=True)
    worker.start()
    wait_for(done, timeout)
    return worker


def wait_for(done, timeout: float = 5.0) -> bool:
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if done():
            return True
        time.sleep(0.01)
    return False


section("1. a press opens the microphone once")
convo, bridge, _ = build()
check(convo.start_listening("a press"), "the first press starts a turn")
check(convo.in_turn.is_set() and convo.turn_jobs.qsize() == 1, "it claims the turn and queues it")
check(bridge.gestures == ["startle"] and bridge.states == ["listening"],
      "and his face shows it", f"{bridge.gestures} {bridge.states}")
convo.turn_jobs.get_nowait()                 # the turn thread dequeues BEFORE it runs
check(not convo.start_listening("another press"), "a second press during the turn is refused")
check(convo.turn_jobs.empty(), "and queues nothing, though the queue has room")

convo, _, _ = build()
convo.turn_jobs.put_nowait(object())
check(not convo.start_listening("a press"), "a press with a job already queued is refused")
check(not convo.in_turn.is_set(), "and gives back the claim, or the microphone is stuck for good")


section("2. when a turn ends")
convo, bridge, _ = build(conversation_s=0.0)
convo.in_turn.set()
convo.frames_q.put_nowait("stale audio")
convo.turn_finished(heard("what is ohms law"))
check(not convo.in_turn.is_set() and bridge.states[-1] == REST,
      "with conversation_s = 0 an answered turn goes back to rest")
check(convo.turn_jobs.empty(), "and does not reopen the microphone by itself")
check(convo.frames_q.empty(), "and stale audio is thrown away")

convo, bridge, loop = build(conversation_s=25.0)
convo.in_turn.set()
convo.turn_finished(heard("what is ohms law"))
check(convo.in_turn.is_set() and convo.turn_jobs.qsize() == 1 and bridge.states[-1] == "listening",
      "with a conversation window he listens again without a press")
check(loop.delays and loop.delays[-1] > 20.0, "and his face stays awake as long as the window",
      f"{loop.delays}")
convo.turn_jobs.get_nowait()
convo.turn_finished(heard("goodnight", intent="sleep"))
check(not convo.in_turn.is_set() and bridge.states[-1] == REST and convo.conversation_until == 0.0,
      "a dismissal closes the window at once")

convo, bridge, _ = build(conversation_s=25.0)
convo.in_turn.set()
convo.turn_finished(heard(""))
check(not convo.in_turn.is_set(), "hearing nothing does not hold the microphone open")
convo.in_turn.set()
convo.turn_finished(None)
check(not convo.in_turn.is_set() and bridge.states[-1] == REST, "nor does a turn that raised")

quiz = SimpleNamespace(mode="quiz", quiz_heard_nothing=lambda: True)
convo, _, _ = build(conversation_s=25.0, engine=quiz)
convo.in_turn.set()
convo.turn_finished(heard(""))
check(convo.in_turn.is_set(), "but silence during a quiz question is thinking, so he waits")


section("3. the typed channel")
convo, bridge, _ = build()
turn = StubTurn()
bridge.inbound.put_nowait({"type": "text", "value": "what is ohms law"})
bridge.inbound.put_nowait({"type": "talk"})
worker = run_typed(convo, turn, lambda: bridge.states == [REST] and bridge.inbound.empty())
time.sleep(0.05)
check(turn.typed == ["what is ohms law"], "a typed question is answered", f"{turn.typed}")
check(not convo.in_turn.is_set(), "and the turn is released afterwards")
check(convo.turn_jobs.empty() and not bridge.gestures,
      "a press queued behind it in the same batch is dropped as stale")

bridge.inbound.put_nowait({"type": "talk"})
check(wait_for(lambda: convo.turn_jobs.qsize() == 1), "a fresh press starts a turn")

# A turn owns the microphone now. The gate reads `approve` from this queue; nobody reads `talk`.
bridge.inbound.put_nowait({"type": "talk"})
bridge.inbound.put_nowait({"type": "approve", "value": True})
time.sleep(0.5)
convo.closing.set()
worker.join(timeout=2.0)
left = bridge.drain_inbound()
check(left == [{"type": "approve", "value": True}],
      "mid-turn, an Approve click is handed back to the gate and a press is dropped", f"{left}")
check(not worker.is_alive(), "`closing` ends the channel")

convo, bridge, _ = build()
turn = StubTurn(fails=True)
bridge.inbound.put_nowait({"type": "text", "value": "first"})
worker = run_typed(convo, turn, lambda: bool(bridge.states))
convo.stop.set()                              # what losing the microphone does
bridge.inbound.put_nowait({"type": "text", "value": "second"})
check(wait_for(lambda: turn.typed == ["first", "second"]),
      "typing survives a failed answer AND a lost microphone", f"{turn.typed}")
convo.closing.set()
worker.join(timeout=2.0)

convo, bridge, _ = build(conversation_s=25.0)
turn = StubTurn()
convo.conversation_until = time.monotonic() + 25.0
bridge.inbound.put_nowait({"type": "text", "value": "goodnight"})
worker = run_typed(convo, turn, lambda: bool(bridge.states))
check(convo.conversation_until == 0.0 and bridge.states[-1] == REST and not turn.typed,
      "typing 'goodnight' dismisses him instead of asking a question")
bridge.inbound.put_nowait({"type": "text", "value": "hey mr odd ball"})
check(wait_for(lambda: convo.turn_jobs.qsize() == 1) and not turn.typed,
      "typing his name does what the button does")
convo.closing.set()
worker.join(timeout=2.0)

convo, bridge, _ = build(size=1)
bridge.inbound.put_nowait({"type": "approve", "value": True})
try:
    convo.hand_back([{"type": "text", "value": "no room"}])
    check(True, "handing back onto a full queue is logged, not raised")
except queue.Full:
    check(False, "handing back onto a full queue is logged, not raised", "queue.Full escaped")


section("4. frames")
convo, _, _ = build()
convo.frames_q.put_nowait("frame")
check(convo.next_frame() == "frame", "next_frame hands over what the microphone queued")
convo.stop.set()
check(convo.next_frame() is None, "and returns None once stopped, so a turn cannot hang")
convo, _, loop = build()
convo.rearm()
convo.rearm()
check(loop.delays == [8.0, 8.0] and loop.cancelled == 1,
      "re-arming replaces the rest timer instead of stacking another")


if counts.failed:
    print(f"\n  {counts.failed} RED\n")
    raise SystemExit(1)
print(f"\n  {counts.passed}/{counts.passed} checks passed — all green\n")
