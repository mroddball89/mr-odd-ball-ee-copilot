#!/usr/bin/env python3
"""
Module:  mic.py
Purpose: Microphone capture - 80ms frames of 16kHz mono int16 from a named input device.
Author:  LB
Date:    2026-08-10 (as wake.py; the wake-word detector was removed 2026-12-26)

    python audio/mic.py                     # list input devices
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterator

import numpy as np

LOG = logging.getLogger("oddball.mic")

# 1280 samples at 16kHz is 80ms, which the voice activity detector splits evenly.
SAMPLE_RATE_HZ = 16_000
FRAME_SAMPLES = 1280


def ensure_feature_models(framework: str = "onnx") -> Path:
    """Make sure openWakeWord's support files are on disk. Returns the resources directory.

    No wake word is loaded, but `audio/listen.py` uses the Silero VAD that ships with the
    package, and `download_models` is what fetches it on a fresh machine.
    """
    import openwakeword

    resources = Path(openwakeword.__file__).parent / "resources" / "models"
    ext = "onnx" if framework == "onnx" else "tflite"
    if all((resources / f"{n}.{ext}").exists() for n in ("melspectrogram", "embedding_model")):
        return resources

    LOG.info("openWakeWord's feature models are missing — downloading once into %s", resources)
    # A NON-EMPTY list is what stops it also pulling every pre-trained wake word (~10MB we
    # never load). The feature and VAD models are downloaded unconditionally before that
    # list is consulted, and no official model name contains this sentinel.
    openwakeword.utils.download_models(model_names=["__features_only__"])
    return resources


def list_devices() -> str:
    """Human-readable table of available input devices, grouped by host API.

    The host API is not cosmetic. Windows lists the same physical microphone once per API
    (MME, DirectSound, WASAPI, WDM-KS), and the WDM-KS entries cannot be opened by the
    blocking reads this code uses — they fail with PortAudio's
    `Unanticipated host error [-9999]: 'Blocking API not supported yet'`, which names the
    wrong problem. Without the API in this listing there is no way to tell from the output
    which of five identically-named "Microphone" rows is the one that works, so a name
    substring can match an unusable duplicate and look like a broken microphone.
    """
    import sounddevice as sd

    apis = {i: a["name"] for i, a in enumerate(sd.query_hostapis())}
    lines, default_in = [], sd.default.device[0]
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] < 1:
            continue
        mark = "*" if i == default_in else " "
        api = apis.get(d["hostapi"], "?")
        warn = "  <- cannot be opened for blocking reads" if api == "Windows WDM-KS" else ""
        lines.append(
            f" {mark} [{i:>2}] {api:<16} {d['default_samplerate']:>6.0f}Hz  {d['name']}{warn}"
        )
    if not lines:
        return "no input devices found"
    return "input devices (* = system default):\n" + "\n".join(lines)


def _wasapi_settings(device: str | int | None):
    """`WasapiSettings(auto_convert=True)` when `device` is on WASAPI, else None.

    **Without this, a WASAPI device cannot be opened at all**, and the error says nothing
    useful:

        sounddevice.PortAudioError: Error opening InputStream:
            Invalid sample rate [PaErrorCode -9997]

    WASAPI is the only Windows host API that refuses a rate the hardware does not natively
    support. MME and DirectSound are compatibility shims and resample silently, which is why
    they open at 16 kHz on any device. The C270's native rate is 48000; `SAMPLE_RATE_HZ` is 16000,
    because that is what the VAD and Whisper take.

    Returns None off Windows and for every other host API, so this is a no-op everywhere it is
    not needed rather than a branch the caller has to think about.
    """
    import sounddevice as sd

    if not hasattr(sd, "WasapiSettings"):
        return None
    try:
        info = sd.query_devices(device if device not in ("", None) else None, "input")
        host = sd.query_hostapis(info["hostapi"])["name"]
    except Exception:                                                  # noqa: BLE001
        # A device that cannot be queried is a device the InputStream below will reject with a
        # better message than anything this helper could invent.
        return None
    return sd.WasapiSettings(auto_convert=True) if "WASAPI" in host.upper() else None


def mic_frames(device: str | int | None = None) -> Iterator[np.ndarray]:
    """Yield frames from a live microphone until the caller stops consuming.

    Raises:
        ValueError: the chosen device cannot capture, with the current list in the message.

    Device INDICES ARE NOT STABLE. A Bluetooth headset that drops and reconnects renumbers
    everything after it, so an index that worked minutes ago can silently become an output-only
    endpoint. PortAudio's response to that is `Invalid number of channels [PaErrorCode -9998]`,
    which says nothing about the real problem. Check it here and say so plainly instead.
    """
    import sounddevice as sd

    if device not in ("", None):
        try:
            info = sd.query_devices(device)
        except Exception as exc:
            raise ValueError(f"no such input device {device!r}.\n{list_devices()}") from exc
        if info["max_input_channels"] < 1:
            raise ValueError(
                f"device {device!r} is {info['name']!r}, which has no input channels — it "
                f"cannot record.\nDevice numbers shift when Bluetooth devices reconnect; "
                f"prefer a name substring.\n{list_devices()}"
            )

    with sd.InputStream(
        samplerate=SAMPLE_RATE_HZ,
        channels=1,
        dtype="int16",
        blocksize=FRAME_SAMPLES,
        device=device if device not in ("", None) else None,
        extra_settings=_wasapi_settings(device),
    ) as stream:
        LOG.info("listening at %dHz on %s", SAMPLE_RATE_HZ, stream.device)
        while True:
            block, overflowed = stream.read(FRAME_SAMPLES)
            if overflowed:
                # Dropped audio means a missed syllable, which shows up as a misheard word.
                LOG.warning("input overflow — a frame was dropped")
            yield block[:, 0].copy()


if __name__ == "__main__":
    print(list_devices())
