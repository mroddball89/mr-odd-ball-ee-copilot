#!/usr/bin/env python3
"""
Module:  voice_threads.py
Purpose: The three blocking loops of the voice rig: microphone, turn, and speech.
Author:  LB
Date:    2026-12-26 (split out of run_voice.py; the code itself is older)
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque

import numpy as np

from audio.gate import MicGate
from audio.mic import mic_frames
from audio.say import Speaker
from orchestrator.hud_bridge import HudBridge

LOG = logging.getLogger("oddball.run")

# How much audio the microphone thread keeps in hand, so a turn starts slightly before the press
# and the first word is not clipped.
PREBUFFER_FRAMES = 5        # 5 x 80ms = 0.40s

# How often a wedged frame queue may say so. See the `queue.Full` branch in `_listen_thread`:
# the condition is worth one line a second, not one line per frame.
DROP_REPORT_EVERY_S = 1.0


def _listen_thread(
    device: str,
    stop: threading.Event,
    gate: MicGate | None = None,
    in_turn: threading.Event | None = None,
    frames_q: "queue.Queue[np.ndarray] | None" = None,
    on_mic_lost=None,
    capturing: threading.Event | None = None,
) -> None:
    """Pull frames from the mic and route them, until told to stop.

    Runs off the event loop because sounddevice's read() blocks. While no turn is capturing,
    every frame is read and dropped. **The frames are still pulled**: a stream nobody drains
    backs up inside PortAudio and comes back as input overflows. Opening the device per press
    instead would spend a few hundred milliseconds exactly where the first word lives.

    While the gate is shut, frames are still *pulled* and merely not passed on. Pausing the
    pull instead would back up PortAudio and produce input overflows, which present as a
    flaky microphone rather than as the deliberate mute they would be. It is
    what stops his own answer being captured as your next question.

    ## `in_turn` is not the same question as "is he listening right now" (2026-08-29)

    It was being used as though it were, and a turn has three states rather than two: it is
    capturing, or it is thinking, or it is speaking. Frames only mean anything in the first.

    Handing them over in all three had two costs, and the second is worse than the first:

    1. **The log.** A turn whose router leg took 286 seconds queued 200 frames, filled the
       queue, and then logged `utterance buffer full` for every frame after that at 12.5 a
       second. 8,530 lines in one morning.

    2. **Stale audio, presented as live.** `frames_q` holds 16 seconds. When the turn finally
       reached its next `_capture()` — the permission gate, asking whether to run a command —
       the recorder was handed a backlog recorded BEFORE the question was asked, and read it
       at memory speed, so `max_s` never fired. That is where "capture spoke: 18.08s audio,
       0.96s voiced" comes from, and that capture transcribed to "Yes. Yes." and approved an
       OS command. The voiced-ratio floor in `orchestrator/credible.py` now refuses it; this
       stops it being recorded in the first place.

    So `capturing` is the event that gates the handover, and `in_turn` says a turn
    is running.
    """
    recent: deque[np.ndarray] = deque(maxlen=PREBUFFER_FRAMES)
    handed_over = False
    # [frames dropped since the last report, when that report was]. The timestamp starts at
    # 0.0 rather than `now`, and that is not a detail: it means the FIRST drop of a wedge is
    # always reported at once, and only the repeats are throttled. Starting it at `now` made a
    # burst shorter than the interval log nothing whatsoever — a silence that reads exactly
    # like a working microphone, which is the failure this whole file exists to stop.
    dropped = [0, 0.0]
    try:
        for frame in mic_frames(device):
            if stop.is_set():
                return
            if gate is not None and not gate.is_open():
                continue
            if in_turn is not None and in_turn.is_set():
                # Thinking or speaking: the turn is not listening, so these frames are not
                # its next question and must not be queued as though they were. The prebuffer
                # keeps rolling, so the moment it DOES start capturing it still gets the run-up.
                if capturing is not None and not capturing.is_set():
                    handed_over = False
                    recent.append(frame)
                    continue

                if not handed_over:
                    # Hand the turn the moments just BEFORE the press, or it starts
                    # listening a beat after you already began the question.
                    for held in recent:
                        try:
                            frames_q.put_nowait(held)
                        except queue.Full:
                            break
                    recent.clear()
                    handed_over = True
                try:
                    frames_q.put_nowait(frame)
                    # The wedge cleared. Arm the immediate report again, so the NEXT burst is
                    # announced when it starts rather than up to a second into it.
                    dropped[1] = 0.0
                except queue.Full:
                    # 200 frames is 16s, well past listen.max_s. If it is full something is
                    # wedged, and dropping the newest is better than blocking the microphone.
                    #
                    # **Counted, not narrated.** One line per dropped frame is 12.5 a second
                    # for as long as the wedge lasts; the morning this was found it produced
                    # 8,530 of them and buried everything else in the log. One line a second,
                    # carrying the count, says the same thing and can still be read.
                    dropped[0] += 1
                    now = time.monotonic()
                    if dropped[1] == 0.0 or now - dropped[1] >= DROP_REPORT_EVERY_S:
                        LOG.warning("utterance buffer full — dropped %d frame(s)", dropped[0])
                        dropped[0], dropped[1] = 0, now
                continue
            handed_over = False
            recent.append(frame)
    except Exception:
        LOG.exception("microphone stopped")
        # `stop`, not `closing`: this ends the threads that read audio and nothing else. The
        # typed channel is the fallback for exactly this failure and has to outlive it.
        stop.set()
        if on_mic_lost is not None:
            try:
                on_mic_lost()
            except Exception:                                          # noqa: BLE001
                LOG.exception("could not report the microphone loss to the panel")


def _turn_thread(turn, jobs: "queue.Queue[object | None]", on_finished) -> None:
    """Run one full turn per job: capture, transcribe, route, answer.

    `None` is the shutdown signal. The queue holds one item — if a turn is already running,
    a second press has nothing sensible to start, and dropping it is honest where
    stacking would queue up answers to questions nobody asked.

    Off the event loop and off the microphone thread because every stage of it blocks:
    capture waits for you to stop talking, transcription is ~1.2s of CPU, and playback runs
    in real time.
    """
    while True:
        job = jobs.get()
        if job is None:
            return
        result = None
        try:
            result = turn.run()
        except Exception:
            LOG.exception("turn failed")
        finally:
            # The Timings are handed on, because whether the conversation stays open depends
            # on what happened in the turn: a dismissal closes it, an answered exchange
            # extends it, and hearing nothing does neither. `None` when the turn raised,
            # which is treated as "heard nothing" — the safe direction.
            on_finished(result)


def _speech_thread(
    speaker: Speaker,
    bridge: HudBridge,
    gate: MicGate,
    tail_s: float,
    jobs: "queue.Queue[str | None]",
    on_finished,
) -> None:
    """Speak whatever is queued, driving his mouth from the audio as it plays.

    Used by `--say` and by `--no-stt`; the full conversational path goes through
    `_turn_thread` instead.

    `None` on the queue is the shutdown signal. The queue holds one item: if he is already
    talking there is nothing sensible to do with a second line, and dropping it is honest
    where stacking would make him monologue.
    """
    while True:
        text = jobs.get()
        if text is None:
            return
        try:
            # `speaking` is entered from on_start, NOT here. Synthesis takes ~0.4s, and
            # announcing the state before it finishes put the rig into its synthetic
            # lip-sync for nearly half a second of silence — his mouth visibly moved before
            # any words came out. He stays in `listening` until sound actually begins, which
            # also reads better: a beat of thought, then the answer.
            #
            # The context manager, rather than paired close/open calls, so an exception
            # raised mid-sentence still reopens the microphone. That failure is total and
            # silent — he would simply never hear anything again.
            with gate.speaking(tail_s):
                secs = speaker.speak(text, on_envelope=bridge.set_mouth,
                                     on_start=lambda: bridge.set_state("speaking"))
            bridge.set_mouth(0.0)
            LOG.info("said %r (%.2fs)", text, secs)
        except Exception:
            LOG.exception("speech failed")
        finally:
            on_finished()
