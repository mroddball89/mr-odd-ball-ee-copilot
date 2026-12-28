#!/usr/bin/env python3
"""
Module:  verify_persona_fallback.py
Purpose: Prove a hanging persona provider costs the wording and never the turn.
Author:  LB
Date:    2026-09-15

    python tools/verify_persona_fallback.py

Keyless and network-free, per D7. Every model in this file is a stub; `build_persona_llm` is
replaced, so nothing is constructed and nothing is sent.

## The failure this pins, measured before it was fixed

`data/oddball.log`, 2026-09-15. `nvidia/nemotron-3.5-lightning:free` on OpenRouter, every
attempt paired with its outcome:

    16 attempts   7 answered   9 timed out      56% failure
    the last EIGHT consecutive attempts all failed

Not one of the nine returned an HTTP 200 first — nothing came back inside `CLOUD_TIMEOUT_S`, so
each cost 24 seconds of frozen face and then "something went wrong".

**Six of the nine were `general`, not `persona`.** That is the part that made this urgent rather
than cosmetic. `engine/core.py` sends both routes here, and this agent is the only one with
`save_to_vault`, `read_from_vault` and the file tools bound — so a dead chit-chat model was
taking out note-taking and document filing.

`engine/models.build_persona_llm` claimed a fallback and had one only at CONSTRUCTION time, for
an absent key. A provider that constructs perfectly and then never answers had nothing.

## The distinction the whole file is about

Three provider calls happen in `run_persona_agent`, and they are **not** equally safe to retry:

    the first pass    tools are bound but NOT YET RUN. Retrying redoes nothing.
    the two follow-ups   `run_vault_calls` has already written the file. Retrying the AGENT
                         would write it twice; only the wording may be retried.

Section 3 is the one that would catch a regression that collapsed those back into one try
block, because such a regression passes every other check in this file.
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("GOOGLE_API_KEY", "harness-not-a-real-key-but-long-enough-to-pass")
os.environ.setdefault("ODDBALL_VAULT_DIR", tempfile.mkdtemp(prefix="oddball-harness-vault-"))

import agents.persona_agent as persona                                 # noqa: E402
import engine.models as models                                        # noqa: E402
from tools.harness_lib import bootstrap, check, counts, section        # noqa: E402

REPO_ROOT = bootstrap()

BUILT: list[dict] = []          # every build_persona_llm call, in order
INVOKED: list[str] = []         # every provider call that was attempted


class Hangs:
    """A provider that accepts the call and never answers — the measured failure, exactly.

    `openai.APITimeoutError` is what OpenRouter actually raised. It is imported here rather
    than invented so the harness exercises the real type; if the package is absent the stand-in
    is still an Exception, which is what the agent catches.
    """

    def __init__(self, name: str) -> None:
        self.name = name

    def bind_tools(self, _tools):
        return self

    def invoke(self, _prompt):
        INVOKED.append(f"{self.name}:HANG")
        try:
            import openai                                              # noqa: PLC0415

            raise openai.APITimeoutError(request=None)
        except ImportError:
            raise TimeoutError("Request timed out.") from None


class Answers:
    """A provider that works. `tool_calls` is settable so a pass can request a vault write.

    `content` is a real attribute rather than a property on the returned object because that is
    the shape LangChain hands back — `run_persona_agent` reads `response.content` and
    `response.tool_calls` off the same object.
    """

    def __init__(self, name: str, text: str = "Hello LB.", tool_calls=None) -> None:
        self.name, self.tool_calls = name, tool_calls or []
        self.content = text

    def bind_tools(self, _tools):
        return self

    def invoke(self, _prompt):
        INVOKED.append(f"{self.name}:OK")
        return self


class AnswersThenHangs(Answers):
    """Answers the first pass, then hangs. **The real shape of the measured failure.**

    In the log the same OpenRouter model took the opening call and then stopped responding, so
    a stub that always works or always hangs never reaches `_phrase`'s last resort at all. This
    is the one that gets the tool written to disk and then takes the phrasing away.
    """

    def invoke(self, prompt):
        if f"{self.name}:OK" in INVOKED:
            INVOKED.append(f"{self.name}:HANG")
            raise TimeoutError("Request timed out.")
        return super().invoke(prompt)


def _stub_builder(primary, fallback):
    """Replace `build_persona_llm` so `force_fallback` decides which stub is handed out."""
    def _build(temperature: float = 0.8, force_fallback: bool = False, study: bool = False):
        BUILT.append({"temperature": temperature, "force_fallback": force_fallback})
        return fallback if force_fallback else primary
    return _build


def _reset() -> None:
    """Clear the recorders AND the latch.

    The latch is deliberately process-wide state, so without clearing it here section 2's
    deliberate double failure latches the provider and every later section silently tests the
    latched path instead of the one it names. Found exactly that way.
    """
    BUILT.clear()
    INVOKED.clear()
    persona.reset_latch()


# =========================================================================================

def s1_first_pass() -> None:
    section("1. the opening call: a hanging provider is retried once on Gemini")

    _reset()
    primary, fallback = Hangs("openrouter"), Answers("gemini", "Hello LB.")
    persona.build_persona_llm = _stub_builder(primary, fallback)
    try:
        answer = persona.run_persona_agent("tell me a joke")
    except Exception as exc:                                           # noqa: BLE001
        answer = f"RAISED {type(exc).__name__}: {exc}"
    finally:
        persona.build_persona_llm = models.build_persona_llm

    check(answer == "Hello LB.",
          "a turn whose provider hangs still produces an answer",
          f"got {answer!r} — this used to be 24s of frozen face and a failed turn")
    check(INVOKED == ["openrouter:HANG", "gemini:OK"],
          "the configured provider is tried FIRST, then the fallback exactly once",
          f"got {INVOKED}")
    check([b["force_fallback"] for b in BUILT] == [False, True],
          "the second build asks for force_fallback, the first does not",
          f"got {BUILT}")
    check(len(BUILT) == 2, "exactly two models are built — no retry storm",
          f"built {len(BUILT)}")


def s2_fallback_failure_propagates() -> None:
    section("2. when the FALLBACK also fails, the error is raised — the quota latch needs it")

    _reset()
    persona.build_persona_llm = _stub_builder(Hangs("openrouter"), Hangs("gemini"))
    try:
        persona.run_persona_agent("tell me a joke")
        raised = ""
    except Exception as exc:                                           # noqa: BLE001
        raised = type(exc).__name__
    finally:
        persona.build_persona_llm = models.build_persona_llm

    check(bool(raised), "both providers down raises rather than inventing an answer",
          f"raised {raised!r}")
    check(INVOKED == ["openrouter:HANG", "gemini:HANG"],
          "and it tried each exactly once before giving up",
          f"got {INVOKED}")
    # `engine/core.py` reads the exception to decide whether to latch a daily quota. Swallowing
    # it here would cost a wasted round trip on every later turn of the day.
    check(raised != "KeyError",
          "the exception that escapes is the PROVIDER's, not a bug in the fallback path",
          f"got {raised}")


def s3_tool_already_ran() -> None:
    section("3. after a tool has run: the wording may be retried, the TOOL may not")

    # The dangerous case. The model asks to save a note, `run_vault_calls` writes it, and THEN
    # the provider dies while phrasing the confirmation. Re-running the agent would write the
    # note a second time; this asserts it does not.
    _reset()
    ran: list[str] = []

    def _count_vault(calls):
        if not calls:
            return []
        ran.append("vault write")
        return [("save_to_vault", "Saved to ECE350/notes.md")]

    real_vault = persona.run_vault_calls
    persona.run_vault_calls = _count_vault

    asks_to_save = AnswersThenHangs("openrouter", "",
                                    [{"name": "save_to_vault", "args": {}}])
    persona.build_persona_llm = _stub_builder(asks_to_save, Hangs("gemini"))
    try:
        answer = persona.run_persona_agent("write that down")
    except Exception as exc:                                           # noqa: BLE001
        answer = f"RAISED {type(exc).__name__}"
    finally:
        persona.run_vault_calls = real_vault
        persona.build_persona_llm = models.build_persona_llm

    check(INVOKED == ["openrouter:OK", "openrouter:HANG", "gemini:HANG"],
          "the first pass worked, then BOTH phrasing attempts failed",
          f"got {INVOKED}")
    check(ran == ["vault write"],
          "the vault tool ran EXACTLY ONCE, even though the phrasing failed twice",
          f"ran {ran} — a whole-agent retry here would duplicate every note LB dictates")
    check(answer == persona.TOOL_RAN_ANYWAY["vault"],
          "and he says the note is saved, because it is",
          f"got {answer!r}")
    check("wrong" not in answer.lower() and "error" not in answer.lower(),
          "the line is a confirmation, not an error message",
          "telling LB it failed makes him dictate it again, and then there are two")


def s4_no_regression_when_healthy() -> None:
    section("4. a working provider is not disturbed by any of this")

    _reset()
    persona.build_persona_llm = _stub_builder(Answers("openrouter", "All good."),
                                              Answers("gemini", "SHOULD NOT BE USED"))
    try:
        answer = persona.run_persona_agent("hello")
    finally:
        persona.build_persona_llm = models.build_persona_llm

    check(answer == "All good.", "the configured provider answers and is used", f"got {answer!r}")
    check(INVOKED == ["openrouter:OK"], "the fallback is never built or called on a good turn",
          f"got {INVOKED}")
    check(len(BUILT) == 1 and BUILT[0]["force_fallback"] is False,
          "exactly one model is built when nothing goes wrong",
          f"got {BUILT}")
    check(BUILT[0]["temperature"] == 0.8,
          "and at 0.8 — the character's temperature is unchanged",
          "a joke told the same way twice stops being one")


def s5_the_fallback_is_reachable() -> None:
    section("5. force_fallback actually reaches PERSONA_FALLBACK_MODEL")

    # `PERSONA_FALLBACK_MODEL` existed before today and nothing could reach it: the tail of
    # build_persona_llm only chose it when PERSONA_MODEL had a "/" in it, which is the same
    # condition that sent the call to OpenRouter in the first place.
    import inspect                                                     # noqa: PLC0415

    signature = inspect.signature(models.build_persona_llm)
    check("force_fallback" in signature.parameters,
          "build_persona_llm takes force_fallback")
    check(signature.parameters["force_fallback"].default is False,
          "and defaults to False, so every existing caller is unchanged")

    real_model, real_key = models.PERSONA_MODEL, models.OPENROUTER_API_KEY
    models.PERSONA_MODEL = "nvidia/nemotron-3.5-lightning:free"
    models.OPENROUTER_API_KEY = "sk-or-harness-not-a-real-key"
    try:
        check(models.persona_provider() == "openrouter",
              "with the measured config, the normal path is OpenRouter")
        forced = models.build_persona_llm(force_fallback=True)
        name = getattr(forced, "model", "") or getattr(forced, "model_name", "")
        check("nemotron" not in str(name),
              "forced, it does NOT build the model that was timing out",
              f"got {name!r}")
        check(str(models.PERSONA_FALLBACK_MODEL) in str(name),
              f"it builds PERSONA_FALLBACK_MODEL ({models.PERSONA_FALLBACK_MODEL})",
              f"got {name!r}")
        check(hasattr(forced, "bind_tools"),
              "and it binds tools, so GENERAL can still file an upload",
              "the route that files every upload cannot lose its tools to a fallback")
    finally:
        models.PERSONA_MODEL, models.OPENROUTER_API_KEY = real_model, real_key


def s6_banner() -> None:
    section("6. the startup banner names the router that is actually running")

    # It printed `router=gemini-3.5-flash-lite` for five days after the router moved to local
    # Qwen, one line above `local router qwen2.5:1.5b warm in 4.22s`. Checked on the parse tree
    # rather than by running `main()`: what has to be true is that the banner consults
    # `router_provider()`, and no amount of log-reading proves that about a line of source.
    import ast                                                         # noqa: PLC0415

    source = (REPO_ROOT / "engine" / "run_voice.py").read_text(encoding="utf-8")
    tree = ast.parse(source)

    banner = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        first = node.args[0] if node.args else None
        if isinstance(first, ast.Constant) and str(first.value).startswith("engine up:"):
            banner = node
    check(banner is not None, "the banner call is still there and still starts 'engine up:'")
    if banner is None:
        return

    template = banner.args[0].value
    check(template.count("%s") == len(banner.args) - 1,
          "every %s in the banner has an argument",
          f"{template.count('%s')} placeholders, {len(banner.args) - 1} arguments")
    check("persona=" in template,
          "the banner reports the persona model too",
          "the model that broke this week was not named on the startup line at all")

    # The function the banner lives in must consult router_provider(). Without that it is
    # printing a constant that stays set whether or not anything reads it.
    # `async def main` is an AsyncFunctionDef, not a FunctionDef — matching only the latter
    # found nothing and raised StopIteration, which is a harness that fails without testing.
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
              and any(banner is c for c in ast.walk(n)))
    names = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
    check("router_provider" in names,
          "and the banner's function asks router_provider() which one is live",
          "otherwise it names a Gemini model while local Qwen does the routing")


def s7_latch() -> None:
    section("7. two failures in a row and it stops paying 20s to rediscover the same thing")

    # The fallback keeps the TURN alive; it does not keep it fast. The primary still burns
    # CLOUD_TIMEOUT_S before the fallback starts, and the measured failure was eight of those
    # in a row. This is `engine/quota.py`'s argument applied to a provider instead of a quota.
    _reset()
    persona.reset_latch()
    dead, alive = Hangs("openrouter"), Answers("gemini", "Hello LB.")
    persona.build_persona_llm = _stub_builder(dead, alive)
    try:
        for _ in range(5):
            persona.run_persona_agent("tell me a joke")
    finally:
        persona.build_persona_llm = models.build_persona_llm

    attempts = INVOKED.count("openrouter:HANG")
    check(attempts == persona.FAILURES_BEFORE_LATCH,
          f"five turns cost only {persona.FAILURES_BEFORE_LATCH} attempts at the dead provider",
          f"got {attempts} — before the latch this was five, at {models.CLOUD_TIMEOUT_S:g}s each")
    check(INVOKED.count("gemini:OK") == 5,
          "and all five turns were still answered",
          f"got {INVOKED.count('gemini:OK')}")
    check(persona._latched(),
          "the latch is holding after the run")

    # One failure is a blip, not a verdict. The character should not desert its own provider
    # over a single bad minute.
    _reset()
    persona.reset_latch()
    persona.build_persona_llm = _stub_builder(AnswersThenHangs("openrouter", "Hi."), alive)
    try:
        persona.run_persona_agent("hello")          # succeeds
        persona.run_persona_agent("hello again")    # fails once, falls back
    finally:
        persona.build_persona_llm = models.build_persona_llm
    check(not persona._latched(),
          "ONE failure does not latch — a single timeout is a blip",
          f"failures={persona._consecutive_failures}")

    # A provider that answers is not a provider that is down: the count has to clear, or an
    # outage spread across a long session would eventually latch a perfectly healthy model.
    _reset()
    persona.reset_latch()
    persona._note_failure(TimeoutError("blip"))
    check(persona._consecutive_failures == 1, "a failure is counted")
    persona.build_persona_llm = _stub_builder(Answers("openrouter", "Fine."), alive)
    try:
        persona.run_persona_agent("hello")
    finally:
        persona.build_persona_llm = models.build_persona_llm
    check(persona._consecutive_failures == 0,
          "and a success clears the count — failures must be CONSECUTIVE",
          "otherwise one bad call a day eventually latches a working provider")

    check(persona.LATCH_FOR_S > 0 and persona.LATCH_FOR_S <= 3600,
          f"the latch expires ({persona.LATCH_FOR_S // 60} min), so a recovered tier is retried",
          "a free tier that comes back in an hour should not be shunned until the next restart")
    persona.reset_latch()


def main() -> int:
    logging.disable(logging.CRITICAL)      # the agent logs a WARNING per fallback, by design
    print("\n  verify_persona_fallback — a dead provider costs the wording, not the turn\n")
    s1_first_pass()
    s2_fallback_failure_propagates()
    s3_tool_already_ran()
    s4_no_regression_when_healthy()
    s5_the_fallback_is_reachable()
    s6_banner()
    s7_latch()
    logging.disable(logging.NOTSET)

    print("\n" + "=" * 78)
    print(f"  {counts.total} checks, {counts.passed} passed, {counts.failed} failed")
    print("=" * 78)
    if counts.failed:
        print(f"\n  {counts.failed} RED\n")
        return 1
    print(f"\n  {counts.passed}/{counts.total} checks passed — all green")
    print("  PERSONA is also GENERAL: this is the vault and the filer, not just the jokes.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
