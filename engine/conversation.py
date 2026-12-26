#!/usr/bin/env python3
"""
Module:  conversation.py
Purpose: Who owns the microphone: button presses, typed lines, and when a conversation ends.
Author:  LB
Date:    2026-12-26 (split out of run_voice.py; the code itself is older)

`engine/run_voice.py` builds one `Conversation` and starts it. Nothing here opens an audio
device or loads a model, so `tools/verify_conversation.py` can drive it directly.
"""

from __future__ import annotations

import logging
import queue
import threading
import time

import numpy as np

from engine.voice_threads import _turn_thread

LOG = logging.getLogger("oddball.run")


class Conversation:
    """The state shared by the button, the typed channel and the turn that is running.

    Args:
        bridge:         orchestrator.hud_bridge.HudBridge
        engine:         engine.core.Engine
        loop:           the event loop, for the timer that puts him back to rest
        rest:           the resting state, `mic.resting_state`
        listen_s:       how long his face stays awake with nothing happening
        conversation_s: how long the microphone stays open after an answer. 0 = one press,
                        one question.
    """

    def __init__(self, bridge, engine, loop, rest: str, listen_s: float,
                 conversation_s: float) -> None:
        self._bridge = bridge
        self._engine = engine
        self._loop = loop
        self._rest = rest
        self._listen_s = listen_s
        self._conversation_s = conversation_s
        self._idle_handle = None
        self._turn = None
        self.turn_thread: threading.Thread | None = None

        # Monotonic deadline; 0 means no conversation is open. Written by the turn thread and
        # read by the event loop, which is safe for a plain float: every write is a whole
        # assignment and neither side needs a consistent pair of values.
        self.conversation_until = 0.0

        self.stop = threading.Event()
        # `stop` means "stop pulling frames", and the microphone thread sets it ITSELF when the
        # device goes away — which is right for everything that reads audio and wrong for the one
        # thread that does not.
        #
        # Measured on the Pi 2026-08-24: the C270's microphone stopped enumerating, `mic_frames`
        # raised `no such input device 'C270'` 0.08s after start, and `_listen_thread` set `stop`.
        # The typed channel looped on `while not stop.is_set()` and therefore exited before it had
        # drained a single message. **The one channel built to survive a dead microphone was being
        # killed by the dead microphone** — silently, with the WebSocket still up and the panel
        # still accepting text, which is exactly "typing doesn't always trigger a response".
        #
        # So the two meanings are now two events. This one is only ever set by the shutdown path.
        self.closing = threading.Event()

        # `in_turn` switches the microphone thread from dropping frames to handing them to the
        # turn. `capturing` is set only while `Turn._capture` is actually reading: `in_turn`
        # says a turn is running, this says he is listening, and they are different for most of
        # a turn's wall clock. `frames_q` holds 200 frames, 16s, well past listen.max_s.
        self.in_turn = threading.Event()
        self.capturing = threading.Event()
        self.frames_q: queue.Queue[np.ndarray] = queue.Queue(maxsize=200)
        self.turn_jobs: queue.Queue[object | None] = queue.Queue(maxsize=1)

    def start(self, turn) -> None:
        """Start the turn thread and the typed channel.

        Separate from the constructor because a `Turn` is built from this object's own
        `next_frame` and `drain_frames`.
        """
        self._turn = turn
        self.turn_thread = threading.Thread(
            target=_turn_thread, args=(turn, self.turn_jobs, self.turn_finished),
            name="turn", daemon=True)
        self.turn_thread.start()
        threading.Thread(target=self._typed_thread, name="typed", daemon=True).start()

    def rearm(self) -> None:
        """Start (or restart) the drift back to rest. Event-loop thread only."""
        if self._idle_handle is not None:
            self._idle_handle.cancel()    # a second press extends the window, not stacks it
        delay = self._listen_s
        # While a conversation is open his FACE has to stay awake too, or the visible state
        # and the actual state disagree — he would look asleep while still recording, which is
        # the single most misleading thing this rig can do. D41's argument is that his face
        # *is* the interface, so it has to be telling the truth about the microphone.
        remaining = self.conversation_until - time.monotonic()
        if remaining > delay:
            delay = remaining
        self._idle_handle = self._loop.call_later(delay, lambda: self._bridge.set_state(self._rest))

    def next_frame(self):
        """Block until the microphone thread hands over the next frame, or we stop."""
        while not self.stop.is_set():
            try:
                return self.frames_q.get(timeout=0.2)
            except queue.Empty:
                continue          # the gate is shut while he talks; that is not an end
        return None

    def drain_frames(self) -> None:
        """Throw away anything queued while he was not listening.

        Belt and braces over the `capturing` gate in `_listen_thread`: that gate stops the
        queue filling, and this empties whatever was in flight when it closed. Cheap, and
        the failure it guards against — a gate reading audio from before its own question —
        is the one that approved a command on 2026-08-29.
        """
        while True:
            try:
                self.frames_q.get_nowait()
            except queue.Empty:
                return

    def turn_finished(self, result=None) -> None:
        """Close the turn, and decide whether the conversation stays open.

        Args:
            result: the turn's `Timings`, or None if it raised.

        Three outcomes, and the ordering between them is the whole feature:

        **Dismissed** — `intent == "sleep"`. He goes to rest immediately, whatever the
        window says. LB asked for a way to end it; a way that has to wait 25 seconds is
        not one.

        **Answered something** — the window is pushed out, so a conversation lasts as long
        as it lasts rather than expiring mid-thought.

        **Heard nothing** — the window is NOT extended, or a silent room would hold the
        microphone open indefinitely.
        """
        dismissed = result is not None and result.intent == "sleep"
        answered = result is not None and bool(result.heard.strip())
        now = time.monotonic()

        # **A quiz question being worked on is not a conversation that has run out.**
        #
        # Working out an answer is silent too, so a quiz gets its own bounded exception.
        # `Engine.quiz_heard_nothing` owns the exception and its own bound; when it has
        # counted enough silent turns it closes the session and returns False, and this
        # falls straight back to the ordinary behaviour.
        quizzing = False
        if not answered and not dismissed:
            try:
                quizzing = (self._engine is not None and getattr(self._engine, "mode", "") == "quiz"
                            and self._engine.quiz_heard_nothing())
            except Exception:                                     # noqa: BLE001
                LOG.exception("quiz_heard_nothing raised — closing the window")
                quizzing = False

        if (answered or quizzing) and not dismissed and self._conversation_s > 0:
            self.conversation_until = now + self._conversation_s

        # Stale audio must never open the next exchange, whether that exchange comes from
        # a press or from the conversation staying open.
        while True:
            try:
                self.frames_q.get_nowait()
            except queue.Empty:
                break

        if not dismissed and self.conversation_until > now:
            # Straight into the next exchange, no press. `in_turn` stays SET throughout.
            LOG.info("conversation open for %.1fs more — listening without a press",
                     self.conversation_until - now)
            self._bridge.set_state("listening")
            self._loop.call_soon_threadsafe(self.rearm)
            try:
                self.turn_jobs.put_nowait(object())
                return
            except queue.Full:
                LOG.debug("a turn is already queued; closing the conversation instead")

        if dismissed:
            LOG.info("dismissed — going back to sleep")
        self.conversation_until = 0.0
        self.in_turn.clear()
        self._bridge.set_state(self._rest)

    def start_listening(self, why: str) -> bool:
        """Open the microphone for one turn. Returns whether a turn actually started.

        Called from the typed channel's thread, which is why every rig call here is one of
        the threadsafe wrappers. `startle` comes before `listening` so the face reacts on
        the same beat as the click.

        **`in_turn` is the mutex; `turn_jobs` is only the handoff.** `_turn_thread` dequeues
        BEFORE it runs a turn, so the queue is empty for the whole of one and cannot say
        whether a turn is running. `in_turn` can, so it is claimed first.
        """
        if self.in_turn.is_set():
            LOG.info("a turn already owns the microphone — ignoring %s", why)
            return False
        self.in_turn.set()
        try:
            self.turn_jobs.put_nowait(object())
        except queue.Full:
            # Nothing is going to run, so the claim has to come back off. Safe to clear:
            # the test above proved it was clear a moment ago, and this thread is the only
            # one that ever sets it without a job already behind it.
            self.in_turn.clear()
            LOG.info("a turn is already queued — ignoring %s", why)
            return False
        LOG.info("opening the microphone: %s", why)
        self._bridge.play_gesture("startle")
        self._bridge.set_state("listening")
        return True

    def hand_back(self, batch: list[dict]) -> None:
        """Return a drained batch to the queue for whoever actually owns it.

        Never raises, and that is the point. `put_nowait` straight onto a full queue was
        doing exactly that: `queue.Full` had nothing around it to catch it, so it
        escaped the message loop AND the while loop and ended this thread. After which
        typing did nothing at all — not intermittently, permanently, for the rest of the
        session — with nothing in the log to say the channel had gone.
        """
        for held in batch:
            if held.get("type") == "talk":
                # **A press is DROPPED here, never returned.** Everything else in a
                # batch this loop does not own belongs to a permission gate that is
                # draining the same queue, and handing it back is how the gate gets its
                # Approve click. A press belongs to nobody: no gate reads `talk`, so it
                # would go round this loop until the turn ended and then open the
                # microphone — seconds after LB pressed it, on a question he had by
                # then given up on. `start_listening` already refuses a second turn; a
                # press that arrives during one is simply too late, and saying so in
                # the log is the whole of what it earns.
                LOG.info("a turn owns the microphone — dropping a talk press")
                continue
            try:
                self._bridge.inbound.put_nowait(held)
            except queue.Full:
                LOG.warning("inbound full while handing a message back — dropped %r",
                            str(held.get("value"))[:40])

    def _typed_thread(self) -> None:
        """Drain what the chat panel sends: typed lines and presses of the button.

        Typing works when the microphone does not, so it has to be able to do everything the
        voice can, including opening the microphone and sending him to bed.
        """
        from orchestrator.instant import is_sleep, is_wake      # noqa: PLC0415

        # `closing`, NOT `stop` — see where `closing` is defined. A microphone that has
        # gone away is the reason to keep this loop running, not a reason to end it.
        while not self.closing.is_set():
            try:
                messages = self._bridge.drain_inbound()
                if not messages:
                    time.sleep(0.2)
                    continue

                # A turn already running owns this queue — `_wait_for_typed_answer` is
                # draining it for a permission gate, and BOTH an `approve` click and a typed
                # yes/no belong to that gate rather than to this loop. So the whole batch
                # goes back untouched.
                #
                # This test used to sit below the `type != "text"` filter, which dropped
                # `approve` on the floor before it could ever be handed back. The gate and
                # this loop both drain every ~0.2s, so whenever this loop won the race the
                # click vanished and the gate ran to its timeout — and a timed-out gate
                # declines. That is an Approve button that silently does nothing, some of
                # the time, on the path that runs shell commands.
                if self.in_turn.is_set():
                    self.hand_back(messages)
                    # A typed line must not have to wait out the conversation window.
                    # `in_turn` stays SET for the whole of it — `turn_finished` re-arms a
                    # listening pass every `listen.wait_s` of silence rather than clearing
                    # it — so without this, a question typed just after a spoken one bounced
                    # between here and the queue for up to `conversation_s` (25s) before it
                    # was looked at. Closing the window makes the pass in flight the last
                    # one, which bounds the wait to a single capture.
                    #
                    # Typing IS the decision to stop talking, so ending the voice window on
                    # it is the honest reading and not just an expedient one. It does mean a
                    # gate answered by typing leaves him at rest rather than in conversation.
                    if any(m.get("type") == "text" for m in messages):
                        self.conversation_until = 0.0
                    time.sleep(0.2)
                    continue

                # **Has this pass already run a whole turn?** `hand_back` drops a stale
                # press, but it only ever sees one that arrived in a LATER drain. A press
                # sitting behind a typed question in the SAME batch is reached only after
                # `turn.answer_typed()` returns — a router leg plus Piper playback, tens of
                # seconds — and `in_turn` has been cleared again by then, so the test below
                # waves it through. The microphone would open for a press LB made half a
                # minute ago and has stopped waiting on, and that capture can transcribe
                # room tone and spend a metered call on it.
                ran_a_turn = False
                for i, msg in enumerate(messages):
                    # Re-checked per message, not only per batch: a turn can start
                    # between two messages of one drain, and the rest of the batch then
                    # belongs to that turn.
                    if self.in_turn.is_set():
                        self.hand_back(messages[i:])
                        break
                    kind = msg.get("type")
                    if kind == "talk":
                        # The microphone button. Checked BEFORE the `text` filter for the
                        # same reason the `in_turn` test sits above it: a message this
                        # branch owns must not be skipped off the queue by a filter written
                        # for a different one.
                        if ran_a_turn:
                            LOG.info("dropping a talk press queued behind a typed "
                                     "question — it is seconds stale by now")
                            continue
                        self.start_listening("the talk button was pressed")
                        continue
                    if kind != "text":
                        continue              # an `approve` with no gate open is nothing
                    text = str(msg.get("value", "")).strip()
                    if not text:
                        continue

                    if is_wake(text):
                        # **Typing "hey mr odd ball" now does what the button does.**
                        # If a turn is already running, `start_listening` says so and
                        # nothing changes.
                        LOG.info("typed wake: %r", text)
                        self._bridge.say_line("you", text)
                        self.start_listening(f"a typed wake phrase, {text!r}")
                        continue

                    if is_sleep(text):
                        LOG.info("typed dismissal: %r", text)
                        self._bridge.say_line("you", text)
                        self.conversation_until = 0.0
                        self._bridge.set_state(self._rest)
                        continue

                    # Anything else is a question, and it is answered whether or not he is
                    # awake. Typing is already deliberate — making it require a wake phrase
                    # first would be ceremony, not safety.
                    LOG.info("typed question: %r", text)
                    try:
                        self.in_turn.set()         # claim the gate drain for this turn
                        self._turn.answer_typed(text)
                    except Exception:         # noqa: BLE001
                        LOG.exception("typed turn failed")
                    finally:
                        self.in_turn.clear()
                        ran_a_turn = True
                        at_rest = self.conversation_until <= time.monotonic()
                        self._bridge.set_state(self._rest if at_rest else "listening")
            except Exception:                 # noqa: BLE001
                # This loop is the channel that works when the microphone does not, so it
                # does not get to die of one bad message. Log what happened and take the
                # next one — a thread that exits here takes typing with it and says nothing.
                LOG.exception("typed channel raised — carrying on")
                time.sleep(0.2)
