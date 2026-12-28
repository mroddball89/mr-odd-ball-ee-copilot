#!/usr/bin/env python3
"""
Module:  run_voice.py
Purpose: The voice loop — press the button, he listens, he answers out loud.
Author:  LB
Date:    2026-08-10

Wires the microphone to the character rig, to Whisper, to the Engine and to his voice.

    python main.py --voice
    ...then open http://127.0.0.1:8765/?chat=1, or run hud/float.py

Flow:  a press of the microphone button in the chat panel
         -> `startle` gesture                     (instant, on the same beat as the click)
         -> `listening`, frames handed to the turn (UtteranceRecorder decides when you stopped)
         -> `thinking` + Whisper + Engine.ask
         -> `speaking`, mic gated                 (his mouth driven by the real audio)
         -> back to rest.

The button is the only way in; docs/DECISIONS.md has the measurements behind that choice.

Three threads: the event loop owns the rig link and the timers, the microphone runs in its own
because sounddevice's read() blocks, and speech runs in a third because playback blocks too —
speaking on the mic thread would stop frames being pulled and overflow PortAudio's buffer. A
fourth, `_typed_thread`, drains what the chat panel sends: a typed question, an Approve click,
and now the press that starts a turn.

This file builds the parts and starts them. The parts are in `engine/voice_options.py` (the
command line), `engine/voice_threads.py` (microphone, turn and speech loops) and
`engine/conversation.py` (who owns the microphone, and the typed channel).
"""

from __future__ import annotations

import asyncio
import logging
import queue
import signal
import sys
import threading
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from audio.gate import MicGate                                 # noqa: E402
from audio.listen import UtteranceRecorder, build_vad          # noqa: E402
from audio.say import PiperSynth, Speaker                      # noqa: E402
from audio.stt import Transcriber                              # noqa: E402
from audio.stt import build_model as build_whisper             # noqa: E402
from engine import claude_brain, models                        # noqa: E402
from engine.conversation import Conversation                   # noqa: E402
from engine.core import Engine                                 # noqa: E402
from engine.turn import Turn                                   # noqa: E402
from engine.voice_options import parse_options, setup_logging  # noqa: E402
from engine.voice_threads import _listen_thread, _speech_thread  # noqa: E402
from orchestrator.hud_bridge import HudBridge                  # noqa: E402
from orchestrator.settings import load_config                  # noqa: E402

LOG = logging.getLogger("oddball.run")


def _warm_embeddings() -> None:
    """Load the sentence-transformer now, so the first corpus question does not.

    Imported inside the function, deliberately: `tools/vector_db` is cheap to import but the
    thing it loads is not, and keeping the import here means `engine/run_voice` can still be
    imported by a harness without dragging torch in behind it.
    """
    began = time.monotonic()
    from tools.vector_db import warm                                  # noqa: PLC0415

    warm()
    LOG.info("embedding model warmed in %.1fs — the first corpus question will not wait",
             time.monotonic() - began)


def _warm_local_router() -> None:
    """Load the routing model into RAM now, so the first QUESTION does not pay for it.

    Imported inside the function for the same reason `_warm_embeddings` does it: a harness that
    imports `engine/run_voice` should not have to reach Ollama.

    `local_router.warm()` returns None and logs rather than raising when
    `ODDBALL_LOCAL_ROUTER` is unset or `ollama serve` is not up, so this is a no-op on a box
    with the switch off and a warning on a box where it is on and Ollama is not — never a
    reason the rig fails to start.
    """
    from orchestrator.local_router import warm                        # noqa: PLC0415

    warm()


def _start_warming() -> None:
    """Load the slow models in the background, so the first question does not wait for them."""
    # `tools/vector_db.get_embeddings` is lazy, and rightly so: a session that never asks a
    # datasheet question should not pay for torch. But the first one that DOES pays all of it
    # at once, and `_corpus_route` in `engine/free_routes.py` sits in the free tier in front of the router,
    # so it lands in the middle of a turn. Measured 2026-08-29:
    #
    #     12:03:23  loading the embedding model (all-MiniLM-L6-v2)
    #     12:03:34  route 'Nothing go to sleep.' -> persona
    #     12:04:09  turn: ... => answered in 48.89s
    #
    # Nine of those seconds were this, on a turn whose answer was a canned dismissal.
    #
    # **A daemon thread, and it must not join anything.** The microphone has to come up whether
    # or not this finishes, and it competes for nothing that matters — the model is not needed
    # until LB asks a corpus question, which is seconds away at the very best. `warm()` never
    # raises, so a machine that cannot load it starts exactly as it did before.
    threading.Thread(target=_warm_embeddings, name="warm-embeddings", daemon=True).start()

    # The routing model, on its own daemon thread for the same reasons — and a SECOND thread
    # rather than a queue behind the first, because the two loads barely compete: warming the
    # router is a POST that Ollama services in its own process, so this thread spends its life
    # waiting on a socket while the embedding thread is the one doing work here. Sequencing them
    # would add the router's load time to the embedding's for no benefit.
    threading.Thread(target=_warm_local_router, name="warm-local-router", daemon=True).start()


def _start_uploads(args, hud_cfg):
    """Start the paperclip's HTTP server. Returns it, or None if the port is taken."""
    # The paperclip's other end. A separate HTTP server on its own port, because the bridge is
    # a WebSocket server and the hook it serves the page from never sees a request BODY —
    # `engine/server.py` makes the whole argument.
    #
    # Wrapped, and the failure is a warning rather than a return: an occupied port must not cost
    # him his voice. The rig's own upload path already reports "is he running?" on a refused
    # connection, so a missing endpoint degrades to a paperclip that says so when pressed —
    # which is the same trade `_quiet()` makes for every other rig call in `engine/turn.py`.
    upload_server = None
    try:
        from engine.server import serve as serve_uploads          # noqa: PLC0415

        upload_server = serve_uploads(args.host or hud_cfg["host"], hud_cfg["upload_port"])
    except OSError as exc:
        LOG.warning("no upload endpoint on port %d (%s) — the paperclip will not work",
                    hud_cfg["upload_port"], exc)

    # What is waiting, named at startup.
    #
    # The endpoint accepts a file whether or not anything is listening to the chat, so a
    # `curl` while the service was stopped — or an upload whose "I just uploaded X" line
    # got misrouted — leaves a document in `data/inbox/` that nobody is ever told about.
    # `list_inbox` finds it, but only if LB thinks to ask, and he has no reason to ask
    # about a file he believes was already filed. One line in the log is the cheapest
    # thing that makes a silent backlog visible.
    try:
        from tools.file_manager import inbox_files                # noqa: PLC0415

        waiting = inbox_files()
        if waiting:
            LOG.info("%d file(s) waiting in data/inbox/ — ask him to file %s",
                     len(waiting), ", ".join(p.name for p in waiting[:5]))
    except Exception:                                             # noqa: BLE001
        # A startup convenience is not worth a failed start. Same trade as every rig call
        # in engine/turn.py: the screen is the second channel, and this is a log line.
        LOG.exception("could not read the inbox; carrying on")
    return upload_server


def _build_engine(quiz_cfg: dict) -> Engine:
    """The EE Copilot engine, with the quiz pacing that a spoken answer needs."""
    # The quiz knobs are passed HERE and nowhere else. `main.py --text` builds a bare `Engine()`
    # and keeps the old behaviour on purpose: the commit phrase exists because a SPOKEN answer
    # has no end marker and the recorder had to guess from silence. Typing already has one.
    engine = Engine(
        quiz_commit=bool(quiz_cfg.get("commit_required", False)),
        quiz_idle_turns=int(quiz_cfg.get("idle_turns", 0)),
        quiz_nudge_after=int(quiz_cfg.get("nudge_after_ignored", 0)),
    )
    # **Report what is actually going to answer, not what the constants default to.**
    #
    # This line printed `router=gemini-3.5-flash-lite` for five days after the router moved onto
    # local Qwen, because `models.ROUTER_MODEL` is the Gemini constant and stays set whether or
    # not anything reads it. The very next line of the log said `local router qwen2.5:1.5b warm
    # in 4.22s`, so the banner contradicted its own successor.
    from router import router_provider                                 # noqa: PLC0415

    if router_provider() == "local":
        from orchestrator.local_router import local_router_model       # noqa: PLC0415

        router_name = f"{local_router_model()} (local)"
    else:
        router_name = models.ROUTER_MODEL
    LOG.info("engine up: router=%s agents=%s persona=%s",
             router_name, models.AGENT_MODEL, models.PERSONA_MODEL)
    LOG.info("brain: %s", f"{claude_brain.CLAUDE_MODEL}, {claude_brain.CHAT_MODEL} for chat, "
             "with the models above as backup"
             if claude_brain.available() else "the models above (Claude is off or not signed in)")
    return engine


def _build_turn(cfg: dict, args, engine, speaker, bridge, gate, conversation) -> Turn:
    """One conversational turn: loads the voice activity detector and Whisper."""
    listen_cfg, stt_cfg, speech_cfg = cfg["listen"], cfg["stt"], cfg["speech"]
    return Turn(
        recorder=UtteranceRecorder(
            vad=build_vad(),
            threshold=listen_cfg["threshold"],
            wait_s=listen_cfg["wait_s"],
            hangover_s=listen_cfg["hangover_s"],
            max_s=listen_cfg["max_s"],
        ),
        transcriber=Transcriber(build_whisper(
            stt_cfg["model"], stt_cfg["compute_type"], stt_cfg["cpu_threads"])),
        engine=engine,
        speaker=speaker,
        bridge=bridge,
        gate=gate,
        frames=conversation.next_frame,
        greeting=speech_cfg["greeting"],
        gate_tail_s=speech_cfg["gate_tail_s"],
        save_dir=Path(args.save_captures) if args.save_captures else None,
        capturing=conversation.capturing,
        drain=conversation.drain_frames,
        # Absent from an older config file means 0.0, which leaves the cap alone — so a
        # deploy that has not picked up the new key behaves exactly as it did before
        # rather than failing to start.
        dictation_max_s=float(listen_cfg.get("dictation_max_s", 0.0)),
        quiz_wait_s=float(listen_cfg.get("quiz_wait_s", 0.0)),
        quiz_max_s=float(listen_cfg.get("quiz_max_s", 0.0)),
    )


async def main(argv: list[str] | None = None) -> int:
    """Build every part, start it, and wait for ctrl-c. Returns the exit code."""
    args = parse_options(argv)
    setup_logging(args)

    cfg = load_config(args.config) if args.config else load_config()
    mic_cfg, speech_cfg, hud_cfg = cfg["mic"], cfg["speech"], cfg["hud"]
    rest = mic_cfg["resting_state"]

    bridge = HudBridge(args.host or hud_cfg["host"], hud_cfg["port"], rest)
    server = await bridge.start()
    loop = asyncio.get_running_loop()
    await bridge.broadcast({"type": "state", "value": rest})

    upload_server = None if args.no_upload else _start_uploads(args, hud_cfg)

    # The quiz's pacing knobs. `[quiz]` is an OPTIONAL section — a config written before
    # 2026-09-06 does not have it — so every read carries the default that reproduces the old
    # behaviour exactly. See orchestrator/settings._OPTIONAL.
    engine = _build_engine(cfg.get("quiz", {}))
    conversation = Conversation(bridge, engine, loop, rest,
                                listen_s=mic_cfg["listen_s"],
                                conversation_s=mic_cfg["conversation_s"])

    # ---- his voice
    speaker: Speaker | None = None
    jobs: queue.Queue[str | None] = queue.Queue(maxsize=1)
    gate = MicGate()
    speech_thread = None

    if not args.no_speech:
        speaker = Speaker(
            synth=PiperSynth(speech_cfg["voice"]),
            device=speech_cfg["device"],
            volume=speech_cfg["volume"],
            extra_latency_ms=speech_cfg["output_latency_ms"],
            prime_ms=speech_cfg["prime_ms"],
        )

        def on_finished() -> None:
            """Speech ended: he goes back to waiting for the request he just asked for."""
            bridge.set_state("listening")
            loop.call_soon_threadsafe(conversation.rearm)

        speech_thread = threading.Thread(
            target=_speech_thread,
            args=(speaker, bridge, gate, speech_cfg["gate_tail_s"], jobs, on_finished),
            name="speech",
            daemon=True,
        )
        speech_thread.start()

    # A turn needs a real microphone: it has to hear the question. Without one, --simulate and
    # --no-mic would set `in_turn` and then block forever on a frame that never arrives, which
    # would look like him freezing rather than like a mode that cannot apply.
    full_turn = (speaker is not None and not args.no_stt and args.say is None
                 and not args.no_mic and not args.simulate)
    _start_warming()
    if full_turn:
        conversation.start(
            _build_turn(cfg, args, engine, speaker, bridge, gate, conversation))

    thread = None
    if args.say is not None:
        if speaker is None:
            LOG.error("--say and --no-speech contradict each other")
            return 2
        LOG.info("open hud/face-preview.html now if you want to watch his mouth — 3s")
        await asyncio.sleep(3.0)
        jobs.put(args.say)
        jobs.put(None)
        speech_thread.join()
        await asyncio.sleep(0.2)          # let the last mouth message reach the rig
        await bridge.broadcast({"type": "state", "value": rest})
        server.close()
        if upload_server is not None:
            upload_server.shutdown()
            upload_server.server_close()
        return 0

    if args.simulate:
        LOG.info("--simulate: startling him every %.1fs, microphone not opened",
                 args.simulate)

        async def fake_presses() -> None:
            while True:
                await asyncio.sleep(args.simulate)
                bridge.play_gesture("startle")
                bridge.set_state("listening")
                conversation.rearm()

        asyncio.create_task(fake_presses())
    elif args.no_mic:
        LOG.info("--no-mic: serving the rig only, nothing is listening")
    else:
        device = args.device if args.device is not None else mic_cfg["device"]
        if device not in ("", None):
            try:
                device = int(device)
            except ValueError:
                pass                        # a name substring; sounddevice resolves it
        if args.no_gate:
            LOG.warning("--no-gate: the microphone stays open while he speaks. He can hear "
                        "himself; this is for measurement only.")

        def mic_lost() -> None:
            """Say on the panel that the ears are gone, and that typing still reaches him.

            This is the shape of failure this project keeps rediscovering; `turn.py`'s
            GATE_RETRY_LINE exists for the same reason, and its note is the rule: a silent
            failure is indistinguishable from a crash. Three lines end it.
            """
            bridge.set_state(rest)
            bridge.say_line("oddball", "My microphone has gone away, so I cannot hear you — "
                                       "the talk button will not do anything either. Type to "
                                       "me instead; everything works that way.")

        thread = threading.Thread(
            target=_listen_thread,
            args=(device, conversation.stop, None if args.no_gate else gate,
                  conversation.in_turn if full_turn else None,
                  conversation.frames_q if full_turn else None, mic_lost,
                  conversation.capturing if full_turn else None),
            name="mic",
            daemon=True,
        )
        thread.start()
        if full_turn:
            LOG.info("press the microphone button in the chat panel to talk to him. Nothing "
                     "is recorded until you do.")
        else:
            LOG.info("the microphone is open but no turn can start on this configuration "
                     "(--no-stt/--no-speech).")

    LOG.info("open hud/face-preview.html to watch him. ctrl-c to stop.")

    # ctrl-c raises KeyboardInterrupt; SIGTERM needs a handler or the `finally` never runs.
    shutdown = asyncio.Event()
    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, shutdown.set)
    except NotImplementedError:
        # Windows has no add_signal_handler. ctrl-c still raises KeyboardInterrupt.
        pass

    try:
        await shutdown.wait()
        LOG.info("shutting down.")
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        # Both, and only here. `stop` ends the audio threads; `closing` ends the typed channel,
        # which has no other reason to stop and must outlive a microphone failure.
        conversation.stop.set()
        conversation.closing.set()
        server.close()
        if upload_server is not None:
            # `shutdown()` blocks until serve_forever has returned, which is why the server was
            # given `daemon_threads = True`: without it an upload still in flight would hold
            # this open, and `systemctl restart oddball` would hang for as long as a 60 MB file
            # takes to arrive.
            upload_server.shutdown()
            upload_server.server_close()
        for worker, q in ((speech_thread, jobs),
                          (conversation.turn_thread, conversation.turn_jobs)):
            if worker is None:
                continue
            try:
                q.put_nowait(None)
            except queue.Full:
                pass                        # mid-turn; the daemon thread dies with us
            worker.join(timeout=2.0)
        if thread is not None:
            thread.join(timeout=1.0)
        LOG.info("stopped.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        raise SystemExit(0)
