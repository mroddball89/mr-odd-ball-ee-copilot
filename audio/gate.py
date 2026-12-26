#!/usr/bin/env python3
"""
Module:  gate.py
Purpose: Half-duplex mic gating — stop Mr Odd Ball recording the sound of his own voice.
Author:  LB
Date:    2026-08-11

He speaks through a speaker that his microphone can hear. Without a gate, his own answer is
captured as LB's next question.

This is the deliberate, guaranteed-working half of the echo problem (PLAN.md Phase 0, D11):
**mute capture while he talks, plus a short tail.** Acoustic echo cancellation — which would
allow interrupting him mid-sentence — is the better answer and is explicitly deferred; it needs
a stable clock domain (D25) and measurement that has not happened yet.

While gated, the caller must **keep pulling frames from the microphone and throw them away.**
Stopping the pull backs up PortAudio's buffer and produces input overflows, which look like a
broken microphone.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

LOG = logging.getLogger("oddball.gate")


class MicGate:
    """A one-way valve on the microphone, open by default.

    Args:
        clock: monotonic seconds source; injectable so the verifier can test the tail
               without sleeping through it.

    Thread-safe: `close()` is called from the speech thread and `is_open()` from the mic
    thread, which are the only two threads in the program that touch it.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._closed = False
        self._reopen_at: float | None = None
        self.blocked_frames = 0     # how much audio was discarded, for the logs

    def close(self) -> None:
        """Shut the mic now, with no scheduled reopening."""
        with self._lock:
            if not self._closed:
                LOG.debug("mic gate closed")
            self._closed = True
            self._reopen_at = None

    def open_after(self, tail_s: float) -> None:
        """Reopen `tail_s` from now.

        The tail covers the room's reverberation and the sound card's buffered-but-unplayed
        audio, both of which outlive the last sample written.
        """
        if tail_s < 0:
            raise ValueError(f"tail_s must be >= 0, got {tail_s}")
        with self._lock:
            if self._closed:
                self._reopen_at = self._clock() + tail_s

    def is_open(self) -> bool:
        """True if audio should be passed on.

        Evaluates the pending reopen, so the gate opens on the first call after the tail
        expires. Callers poll this once per frame.
        """
        with self._lock:
            if not self._closed:
                return True
            if self._reopen_at is not None and self._clock() >= self._reopen_at:
                self._closed = False
                self._reopen_at = None
                LOG.debug("mic gate open (%d frames discarded)", self.blocked_frames)
                return True
            self.blocked_frames += 1
            return False

    def speaking(self, tail_s: float) -> "_Speaking":
        """Context manager: closed for the duration of the block, reopening `tail_s` after.

        Used rather than paired close()/open_after() calls so that an exception raised
        mid-sentence still reopens the gate. The failure it prevents is total and silent —
        he would simply never hear anything again.
        """
        return _Speaking(self, tail_s)


class _Speaking:
    """The context manager returned by MicGate.speaking()."""

    def __init__(self, gate: MicGate, tail_s: float) -> None:
        self._gate = gate
        self._tail_s = tail_s

    def __enter__(self) -> MicGate:
        self._gate.close()
        return self._gate

    def __exit__(self, *exc) -> None:
        self._gate.open_after(self._tail_s)
