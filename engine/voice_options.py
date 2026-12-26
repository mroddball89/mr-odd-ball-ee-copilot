#!/usr/bin/env python3
"""
Module:  voice_options.py
Purpose: The voice rig's command line, and where its log goes.
Author:  LB
Date:    2026-12-26 (split out of run_voice.py; the code itself is older)
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

LOG = logging.getLogger("oddball.run")


def parse_options(argv: list[str] | None = None) -> argparse.Namespace:
    """Read the command line. `argv` is None for the real one."""
    ap = argparse.ArgumentParser(description="microphone button -> Mr Odd Ball's voice and face")
    ap.add_argument("--config", default=None, help="path to oddball.toml")
    ap.add_argument("--host", default=None,
                    help="override hud.host. Use 0.0.0.0 to let another machine on the LAN "
                         "watch the face while this box listens — then open the rig with "
                         "?ws=<this-machine-ip>:8765")
    ap.add_argument("--no-mic", action="store_true",
                    help="serve the rig without opening the microphone (bridge smoke test)")
    ap.add_argument("--no-upload", action="store_true",
                    help="do not bind the file-upload endpoint. The paperclip in the chat "
                         "panel stops working; everything else is unaffected.")
    ap.add_argument("--device", default=None,
                    help="input device index or name substring, overriding mic.device. "
                         "Indices come from `python audio/mic.py` and are NOT "
                         "stable across reboots, so prefer a name substring for anything lasting.")
    ap.add_argument("--simulate", type=float, metavar="SECONDS", default=None,
                    help="play the start-of-turn animation every SECONDS without opening the "
                         "microphone, so the face can be watched with no audio hardware.")
    ap.add_argument("--say", metavar="TEXT", default=None,
                    help="say TEXT once, with the rig link live, then exit. The lip-sync demo, "
                         "and the first thing to try on a new box.")
    ap.add_argument("--no-speech", action="store_true",
                    help="serve his face but give him no voice")
    ap.add_argument("--no-stt", action="store_true",
                    help="no transcription, so no spoken turns. Skips loading whisper, so it "
                         "starts instantly.")
    ap.add_argument("--no-gate", action="store_true",
                    help="leave the microphone open while he speaks. Only useful for measuring "
                         "what the gate is worth — without it he can hear himself.")
    ap.add_argument("--save-captures", metavar="DIR", default=None,
                    help="write every captured utterance to DIR as a 16kHz WAV, named after "
                         "what it was transcribed as. A wrong transcript alone cannot tell you "
                         "whether the audio was clipped or simply misheard, and those have "
                         "opposite fixes. Also the start of a command fixture set in a real "
                         "voice, which the accuracy numbers still lack.")
    ap.add_argument("--log", metavar="FILE", default="oddball.log",
                    help="also write the log here, so the per-turn timing line survives the "
                         "terminal being closed. Truncated on each run; \"\" disables it.")
    ap.add_argument("-v", "--verbose", action="store_true")
    return ap.parse_args(argv)


def setup_logging(args: argparse.Namespace) -> None:
    """Log to the terminal, and to `--log` as well unless that is empty."""
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )

    # Also to a file, because the per-turn timing line is a MEASUREMENT and the terminal is
    # not a place to keep one. Closing the window lost the first real turn he ever took.
    # Truncated per run rather than appended: this is a log of the current session, and an
    # unbounded file on a Pi's SD card is its own problem.
    if args.log:
        try:
            handler = logging.FileHandler(args.log, mode="w", encoding="utf-8")
            handler.setFormatter(logging.Formatter(
                "%(asctime)s %(levelname)-7s %(name)s %(message)s"))
            logging.getLogger().addHandler(handler)
            LOG.info("logging to %s", Path(args.log).resolve())
        except OSError as exc:
            LOG.warning("could not open the log file %s: %s", args.log, exc)
