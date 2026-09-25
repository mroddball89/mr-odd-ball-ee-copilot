#!/usr/bin/env python3
"""
Module:  verify_talk_button.py
Purpose: Prove the microphone button in the chat panel actually opens the microphone.
Author:  LB
Date:    2026-09-23

    python tools/verify_talk_button.py

No microphone, no model, no key — but a REAL browser. The page is loaded into QtWebEngine, the
same Chromium `hud/float.py` ships, over a real `HudBridge` on a real ephemeral port. The button
is clicked by dispatching a real event, and what the bridge receives on its inbound queue is the
assertion.

## Why this is not another stub harness

`tools/verify-chat-send.mjs` slices `wireChat` out of the page and runs it in a Node `vm` against
a stub DOM. That technique is right for the reconnect bug it was written for — the bug was in the
closure, and a stub socket is the cleanest way to have two of them. It cannot see three things
that matter more here, because it replaces the parts they live in:

  * **`type="button"`.** The talk button sits inside `<form id="chatForm">`. A `<button>` in a
    form defaults to `type="submit"`, so getting this wrong means a press submits the form and
    sends an empty question instead of opening the microphone. The stub DOM has no form
    semantics, so it cannot fail that way and cannot catch it.
  * **`disabled` really blocking the click.** The stub calls the handler directly; a real browser
    does not deliver a click to a disabled button at all. Both behaviours are wanted, and only
    one of them is testable in the stub.
  * **The CSS.** `.live` and `[disabled]` are the whole of "is he recording?", and a rule that
    does not match, or a `display:none` that hides the button in `?chat=1`, is invisible to any
    test that never renders.

**There is also no Node on this workstation** (checked 2026-09-23), so the .mjs suite cannot run
here at all. PyQt6-WebEngine is already a hard dependency — `hud/float.py` is the shipping face —
so this adds nothing to `requirements.txt`.

## What it does not cover

Nothing downstream of `bridge.inbound`. That the queue is drained, that `talk` starts a turn, and
that a press arriving mid-turn is dropped rather than queued are `tools/verify_chat.py` section 3
and section 5, which parse `engine/run_voice.py`. This file ends where the message lands.
"""

from __future__ import annotations

import asyncio
import queue
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.harness_lib import bootstrap, check, counts as _tally, section  # noqa: E402

bootstrap()


from orchestrator.hud_bridge import HudBridge                        # noqa: E402

# How long any single wait is given before the harness gives up and says so. Generous: the first
# QtWebEngine start on a cold page cache is seconds, and a harness that flakes on a slow morning
# is a harness LB stops trusting.
TIMEOUT_S = 25.0


def free_port() -> int:
    """An ephemeral port the OS has just confirmed is free.

    Bound, read, closed. There is a race between the close and the bridge's bind, and it is
    accepted for the same reason `verify_chat.py` accepts it: the alternative is a fixed port,
    and a fixed port collides with the live assistant, which is a certainty rather than a race.
    """
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Bridge:
    """A HudBridge running its asyncio loop on its own thread.

    QtWebEngine owns the main thread — it needs the Qt event loop, not an asyncio one — so the
    bridge cannot be `asyncio.run` from here. `broadcast_threadsafe` and `inbound` are both
    already designed for exactly this crossing: the shipping code calls them from the microphone
    thread and from the turn thread, so driving them from a harness thread tests the real seam.
    """

    def __init__(self, port: int) -> None:
        self.bridge = HudBridge("127.0.0.1", port, "sleeping")
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="bridge", daemon=True)

    def start(self) -> None:
        self._thread.start()
        if not self._ready.wait(TIMEOUT_S):
            raise RuntimeError("the bridge never came up")

    def _run(self) -> None:
        async def main() -> None:
            server = await self.bridge.start()
            self._ready.set()
            async with server:
                await asyncio.Event().wait()      # until the process ends; it is a daemon

        asyncio.run(main())


def main() -> int:
    from PyQt6.QtCore import QUrl                                    # noqa: PLC0415
    from PyQt6.QtWebEngineCore import QWebEnginePage                 # noqa: PLC0415
    from PyQt6.QtWebEngineWidgets import QWebEngineView              # noqa: PLC0415
    from PyQt6.QtWidgets import QApplication                         # noqa: PLC0415

    class Page(QWebEnginePage):
        """A page that keeps every console message, so a JS error is a FAILING CHECK.

        This is the most valuable thing in the file and it was not planned. The first version of
        the talk button declared its busy-state list as a module-level `const` beside the
        function that reads it. `setState` runs during page init and the function hoists while
        the `const` does not, so the page threw `ReferenceError: Cannot access 'TALK_BUSY'
        before initialization` on load — and **still rendered his face**, from the markup and
        the CSS, with no WebSocket, no animation and no chat wiring behind any of it.

        The rig is one 2,000-line HTML file with no compiler and no console anyone watches:
        `hud/float.py` is a frameless window with the dev tools off. So an uncaught error in it
        is not a red line somewhere, it is a face that looks fine and answers nothing. Every
        harness here was blind to it — `verify-chat-send.mjs` runs the wiring in a `vm` where
        that `const` is in scope by the time it is read, and `verify_chat.py` reads the file as
        text. Only a real browser can be asked.
        """

        errors: list[str] = []

        def javaScriptConsoleMessage(self, level, message, line, source) -> None:  # noqa: N802
            if level == QWebEnginePage.JavaScriptConsoleMessageLevel.ErrorMessageLevel:
                Page.errors.append(f"line {line}: {message}")

    port = free_port()
    link = Bridge(port)
    link.start()
    bridge = link.bridge

    app = QApplication([sys.argv[0]])
    view = QWebEngineView()
    view.setPage(Page(view))
    # 560x900 is what `config/start_oddball.bat` ships, so the layout under test is the layout
    # LB actually sees. The chat row is a flex row and a narrower window is where a fourth
    # control in it would first wrap.
    view.resize(560, 900)
    loaded: list[bool] = []
    view.loadFinished.connect(loaded.append)
    view.setUrl(QUrl(f"http://127.0.0.1:{port}/?chat=1"))
    view.show()

    def spin(until, what: str) -> bool:
        """Pump the Qt event loop until `until()` is true, or give up. Never hangs."""
        deadline = time.monotonic() + TIMEOUT_S
        while time.monotonic() < deadline:
            app.processEvents()
            if until():
                return True
            time.sleep(0.01)
        print(f"         (gave up waiting for {what} after {TIMEOUT_S:.0f}s)")
        return False

    def js(expr: str):
        """Evaluate `expr` in the page and return its value. Synchronous, by spinning."""
        box: list = []
        view.page().runJavaScript(expr, box.append)
        spin(lambda: bool(box), f"the page to answer {expr!r}")
        return box[0] if box else None

    def drain(kind: str, n: int = 1) -> list[dict]:
        """Everything of `kind` the bridge has been sent, once at least `n` have arrived."""
        got: list[dict] = []

        def enough() -> bool:
            while True:
                try:
                    got.append(bridge.inbound.get_nowait())
                except queue.Empty:
                    break
            return len([m for m in got if m.get("type") == kind]) >= n

        spin(enough, f"{n} {kind!r} message(s) from the page")
        return got

    def state(name: str) -> None:
        """Broadcast a state and wait for the page to have applied it."""
        bridge.set_state(name)
        spin(lambda: js("document.getElementById('rState').textContent") == name,
             f"the page to show state {name!r}")

    # =====================================================================================
    section("1. the page loads, connects, and has a talk button in the chat row")
    # =====================================================================================

    check(spin(lambda: bool(loaded), "the page to load") and loaded[0] is True,
          "hud/face-preview.html loads in QtWebEngine over the bridge's own HTTP",
          "this is the same page and the same Chromium hud/float.py ships")
    check(spin(lambda: bridge.client_count > 0, "the rig to connect"),
          f"and its WebSocket reaches the bridge on port {port}",
          "a page that cannot open the socket cannot press anything either")
    # After the socket, because a page that threw on load never gets that far — so this reads as
    # the REASON for the failure above rather than as a second unrelated one.
    check(not Page.errors,
          "and the page threw no JavaScript errors while loading",
          "an uncaught error takes the rest of the script with it and the face still "
          "renders: he looks fine and answers nothing. Chromium said:  " + "  |  ".join(Page.errors))

    check(js("!!document.getElementById('chatTalk')") is True,
          "the rig has a #chatTalk element")
    # THE check the Node suite structurally cannot make. A <button> inside a <form> defaults to
    # type=submit; get this wrong and a press sends an empty question instead of opening the
    # microphone, and the failure looks like the button doing nothing.
    check(js("document.getElementById('chatTalk').type") == "button",
          "and it is type=button, so a press does not submit #chatForm",
          f"type is {js('document.getElementById(\"chatTalk\").type')!r} — a submit button here "
          f"sends an empty question instead of opening the microphone")
    check(js("document.getElementById('chatTalk').closest('form')?.id") == "chatForm",
          "it lives in the chat form, beside the paperclip and Send")
    # Rendered, not merely present. `#chat` is `display:none` unless `?chat=1`, and a control
    # that exists in the DOM and paints nowhere is a control LB cannot press.
    check(js("(() => { const r = document.getElementById('chatTalk').getBoundingClientRect(); "
             "return r.width > 0 && r.height > 0; })()") is True,
          "and it is actually VISIBLE in ?chat=1, not just present in the DOM",
          "`#chat` is display:none without ?chat=1 — a button that paints nowhere cannot be "
          "pressed, and no DOM-only test can tell the difference")
    check(js("(() => { const t = document.getElementById('chatTalk').getBoundingClientRect(), "
             "f = document.getElementById('chatForm').getBoundingClientRect(); "
             "return t.right <= f.right + 1 && t.bottom <= f.bottom + 1; })()") is True,
          "and it fits inside the row at 560px rather than wrapping out of it",
          "a fourth control in a flex row is where the chat row first overflows")

    # =====================================================================================
    section("2. a press sends {\"type\":\"talk\"} and nothing else")
    # =====================================================================================

    js("document.getElementById('chatTalk').click()")
    got = drain("talk")
    talks = [m for m in got if m.get("type") == "talk"]
    check(len(talks) == 1, "one press, one 'talk' message on the bridge's inbound queue",
          f"the bridge received {got!r}")
    check(talks and set(talks[0]) == {"type"},
          "carrying no payload — the browser records nothing, the engine owns the microphone",
          f"got {talks[0] if talks else None!r}")
    check(not [m for m in got if m.get("type") == "text"],
          "and NO 'text' message — the press did not submit the form",
          f"the bridge also received {[m for m in got if m.get('type') == 'text']!r}")
    check(js("document.getElementById('chatTalk').classList.contains('live')") is True,
          "the button goes live on the same frame as the click",
          "a button that does not react to its own press gets pressed twice")
    check(js("document.getElementById('chatTalk').getAttribute('aria-pressed')") == "true",
          "and says so to a screen reader, which cannot see the colour or the pulse")

    # =====================================================================================
    section("3. the engine's state is what drives the button, not the click")
    # =====================================================================================
    #
    # The click above set `live` optimistically. Everything after it comes from the bridge, and
    # the bridge is the authority: his face and this button must never disagree about whether
    # the microphone is open, because between them they are the entire answer to "is he
    # recording me?".

    state("thinking")
    check(js("document.getElementById('chatTalk').disabled") is True,
          "he starts thinking and the button goes dead",
          "engine/run_voice.py::hand_back DROPS a press that arrives mid-turn, so an armed-"
          "looking button here would be a lie")
    check(js("document.getElementById('chatTalk').classList.contains('live')") is False,
          "and stops claiming to be recording")

    before = bridge.inbound.qsize()
    js("document.getElementById('chatTalk').click()")
    app.processEvents()
    time.sleep(0.3)
    app.processEvents()
    # A real browser does not deliver a click to a disabled button. The Node stub calls the
    # handler directly, so this is a second thing only a real page can be asked.
    check(bridge.inbound.qsize() == before,
          "and a click on it sends nothing at all",
          f"{bridge.inbound.qsize() - before} message(s) got through a disabled button")

    state("speaking")
    check(js("document.getElementById('chatTalk').disabled") is True,
          "the same while he is speaking")

    state("listening")
    check(js("document.getElementById('chatTalk').disabled") is False
          and js("document.getElementById('chatTalk').classList.contains('live')") is True,
          "'listening' from the engine is what turns it green — the microphone really is open")

    state("sleeping")
    check(js("document.getElementById('chatTalk').disabled") is False,
          "and at rest it is pressable again")
    check(js("document.getElementById('chatTalk').classList.contains('live')") is False,
          "with the recording claim withdrawn",
          "a button left green over a closed microphone is the single most misleading thing "
          "this rig can show")

    # The rig knows more state names than the engine broadcasts — the dev panel has `working`,
    # `excited`, `bored` and more. An unrecognised one must leave the button USABLE: failing
    # open costs a dropped press and a log line, failing closed costs LB the microphone with
    # no way to tell why.
    state("excited")
    check(js("document.getElementById('chatTalk').disabled") is False,
          "a state the button has no opinion about leaves it usable rather than trapping it")

    # =====================================================================================
    section("4. it still works after the socket has been replaced")
    # =====================================================================================
    #
    # The reconnect bug verify-chat-send.mjs section 2 exists for, asked of the new button. The
    # page reconnects on its own every LINK_RETRY_MS; the fastest way to force one from here is
    # to close the connection from the bridge's side, which is what a `systemctl restart` or a
    # closed lid does in the field.

    for ws in list(bridge._clients):
        asyncio.run_coroutine_threadsafe(ws.close(), bridge._loop)
    check(spin(lambda: bridge.client_count == 0, "the rig to notice the socket closed"),
          "the socket is dropped from under the page")
    check(spin(lambda: bridge.client_count > 0, "the rig to reconnect"),
          "and the page reconnects on its own",
          "LINK_RETRY_MS is 2s; if this times out the retry path is broken, not this button")

    while not bridge.inbound.empty():
        bridge.inbound.get_nowait()
    state("sleeping")
    js("document.getElementById('chatTalk').click()")
    got = drain("talk")
    check([m for m in got if m.get("type") == "talk"],
          "and a press then reaches the NEW socket",
          f"the bridge received {got!r} — this is the check that fails against a handler that "
          f"closed over its own ws parameter")

    # =====================================================================================
    section("5. the button never claims a microphone the engine is not holding")
    # =====================================================================================
    #
    # Everything here is a review finding from 2026-09-23. Each one left the button pulsing
    # green — the rig's own signal for "he is recording RIGHT NOW" — over a shut microphone.
    # A control that lies about recording is worse than one that plainly does not work.

    # A press nobody answers. Simulated by draining the message and broadcasting nothing, which
    # is exactly what `--no-mic` does (no `_typed_thread` exists to read it at all) and what
    # `hand_back` does when a turn already owns the microphone.
    while not bridge.inbound.empty():
        bridge.inbound.get_nowait()
    state("sleeping")
    js("document.getElementById('chatTalk').click()")
    drain("talk")
    check(js("document.getElementById('chatTalk').classList.contains('live')") is True,
          "a press goes live immediately, before anything has answered it")
    ack_ms = js("(() => { try { return TALK_ACK_MS } catch { return null } })()")
    check(spin(lambda: js("document.getElementById('chatTalk')"
                          ".classList.contains('live')") is False,
               "the unanswered press to give up"),
          "and it gives itself up when the engine never confirms",
          "there is no negative acknowledgement in this protocol and four live paths where he "
          "receives a press and correctly does nothing — --no-mic, a turn already running, a "
          "turn already queued, and a dead engine. None of them can send a correction.")
    check(js("document.getElementById('chatTalk').getAttribute('aria-pressed')") == "false",
          "with the claim withdrawn for a screen reader too")
    check(js("document.querySelectorAll('#chatLog .card, #chatLog *').length") >= 0
          and js("document.getElementById('chatLog').textContent").find("did not pick up") >= 0,
          "and it SAYS the microphone did not open rather than failing silently",
          f"the log reads {js('document.getElementById(\'chatLog\').textContent')[-160:]!r}")

    # The dev-panel keyboard must not be able to touch it. `setState` drives his face and is
    # bound to digits 1-8 and a dozen letters; the button is a claim about hardware.
    state("sleeping")
    before_disabled = js("document.getElementById('chatTalk').disabled")
    # Dispatched on <body>, not on `document`. The handler reads `e.target.matches(...)`,
    # and a real keystroke always targets an ELEMENT — Chromium sends it to <body> when
    # nothing is focused. Firing at `document` gives `e.target` no `.matches` and throws a
    # TypeError that belongs to the test rather than to the page.
    js("document.body.dispatchEvent(new KeyboardEvent('keydown', "
       "{key: '2', bubbles: true}))")
    js("document.body.dispatchEvent(new KeyboardEvent('keydown', "
       "{key: '4', bubbles: true}))")
    check(js("document.getElementById('chatTalk').classList.contains('live')") is False,
          "a dev-panel keystroke cannot make the button claim he is recording",
          "pressing 2 runs setState('listening'); the button must not follow it")
    check(js("document.getElementById('chatTalk').disabled") == before_disabled,
          "nor kill the only control that can start a turn",
          "pressing 4 runs setState('claude'); with the dev panel hidden in ?chat=1 nothing "
          "on screen would explain a button that had gone dead")

    # =====================================================================================
    section("6. losing the socket withdraws the claim")
    # =====================================================================================

    state("listening")
    check(js("document.getElementById('chatTalk').classList.contains('live')") is True,
          "he is listening and the button says so")
    for ws in list(bridge._clients):
        asyncio.run_coroutine_threadsafe(ws.close(), bridge._loop)
    check(spin(lambda: bridge.client_count == 0, "the socket to drop"), "the socket drops")
    check(spin(lambda: js("document.getElementById('chatTalk')"
                          ".classList.contains('live')") is False,
               "the button to withdraw the claim"),
          "and the button stops claiming to be recording at a process that is gone",
          "it heals on reconnect because the bridge replays _last_state — but if he never "
          "comes back, the false green would otherwise be permanent")
    check(spin(lambda: bridge.client_count > 0, "the rig to reconnect"), "the page reconnects")

    # =====================================================================================
    section("7. quiz mode has a way out that is not a microphone")
    # =====================================================================================
    #
    # `Engine.leave_quiz` had exactly two callers: `quiz_heard_nothing`'s silent-turn counter,
    # which can only advance on a turn that ends having heard nothing, and `on_detect`, the wake
    # word. Switching the wake word off took the second; `conversation_s = 0.0` took the first,
    # because no turn re-arms itself any more. That left one exit — a phrase `base.en` has to
    # transcribe correctly — which is the exact trap `leave_quiz`'s docstring was written
    # against: "the way out that does not depend on being heard correctly."

    while not bridge.inbound.empty():
        bridge.inbound.get_nowait()
    bridge.set_mode("quiz")
    spin(lambda: js("document.getElementById('chatMode').hidden") is False,
         "the QUIZ MODE chip to appear")
    chip = "document.getElementById('chatMode')"
    check(js(f"{chip}.hidden") is False, "the QUIZ MODE chip is shown while a quiz is open")
    check(js(f"{chip}.tagName") == "BUTTON",
          "and it is a BUTTON, not a label",
          f"it is a <{js(f'{chip}.tagName')}> — a chip that only NAMES the exit is not one")
    check("click to leave" in (js(f"{chip}.textContent") or "").lower(),
          "that says what it does",
          f"it reads {js(f'{chip}.textContent')!r}")

    js(f"{chip}.click()")
    got = drain("text")
    texts = [m.get("value") for m in got if m.get("type") == "text"]
    check(texts == ["exit quiz"],
          "clicking it sends the exit as an ordinary typed line",
          f"the bridge received {got!r} — engine/core._is_quiz_exit matches this exactly, and "
          f"typed there is no transcription to get wrong")

    bridge.set_mode("normal")
    spin(lambda: js(f"{chip}.hidden") is True, "the chip to go away")
    check(js(f"{chip}.hidden") is True, "and the chip goes away when the mode does")

    # =====================================================================================
    section("8. the controls work before the engine has ever connected")
    # =====================================================================================
    #
    # `wireChat` is called from `ws.onopen`, so until one socket had opened the talk button had
    # no click handler at all — and it is now the only way to start a turn. A press did
    # literally nothing: no message, no card, no visual change, indistinguishable from a broken
    # button. It is now also wired once at load, against a null socket.

    rig_src = (Path(__file__).resolve().parents[1] / "hud" / "face-preview.html").read_text(
        encoding="utf-8")
    call_at = rig_src.find("\n  wireChat(null);")
    connect_at = rig_src.find("(function connect()")
    check(call_at > 0 and connect_at > 0 and call_at < connect_at,
          "the rig wires its controls once at load, before the first connect is attempted",
          "without this, every press made while he is starting up is silently swallowed")

    # =====================================================================================
    section("9. and nothing threw along the way")
    # =====================================================================================

    check(not Page.errors,
          "no JavaScript error was raised by any press or state change above",
          "Chromium said:  " + "  |  ".join(Page.errors))

    view.close()
    return 0


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:                                          # noqa: BLE001
        # A harness that cannot start must say WHY rather than printing a traceback into a log
        # nobody is tailing. The two ways this fails on a fresh box are a missing
        # PyQt6-WebEngine and a machine with no display for Chromium to render into.
        print(f"\n  could not run: {type(exc).__name__}: {exc}")
        print("  needs PyQt6-WebEngine (pip install -r requirements.txt) and a display.\n")
        raise SystemExit(2)

    print("\n" + "=" * 78)
    print(f"  {_tally.passed + _tally.failed} checks, {_tally.passed} passed, "
          f"{_tally.failed} failed")
    print("=" * 78)
    if _tally.failed:
        print(f"\n  {_tally.failed} RED\n")
        raise SystemExit(1)
    print(f"\n  {_tally.passed}/{_tally.passed} checks passed — all green\n")
    raise SystemExit(0)
