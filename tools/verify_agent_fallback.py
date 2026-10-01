#!/usr/bin/env python3
"""
Module:  verify_agent_fallback.py
Purpose: Prove a busy Gemini server costs a second model call, and a dry quota still costs a latch.
Author:  LB
Date:    2026-10-01

    python tools/verify_agent_fallback.py

No key, no network, no model. Every "model" here is a stub that raises what the real one raised,
so what is under test is the branching rather than Google's mood.

## The measurement this exists for

In the week to 2026-10-01, **15 routed turns of about 184 died on `503 UNAVAILABLE`** — roughly
8%, across every route, in clusters. Google's own body: *"This model is currently experiencing
high demand. Spikes in demand are usually temporary."* `agents/persona_agent.py` had had a
fallback since 2026-09-15; the seven ROUTED agents had none, because each built its own
`ChatGoogleGenerativeAI` by hand and a fallback would have had to be written eight times.

## The two checks that matter, and they pull in opposite directions

**Section 2 — a 503 must be rescued.** That is the feature.

**Section 3 — a 429 must NOT be.** That is the feature's safety rail, and it is the one worth
having a harness for. A quota failure has to reach `Engine.ask`, which latches the exhausted
model for the rest of the day. Laundering it onto a second Gemini model would spend the ROUTER's
bucket to hide the agent's exhaustion, and LB would lose routing an hour later for a reason
nothing wrote down. A check that only proved the rescue would pass just as happily on code that
rescued everything.

**Section 4 is the one that justifies the design.** The fallback wraps the MODEL, not the agent,
because an agent run is not idempotent — `firmware_agent` and `hardware_agent` both bind
`save_to_vault` and invoke the model two or three times per turn. A 503 on the follow-up, under
an agent-level retry, would re-run a first pass whose tools had already fired, and LB would get
the same note written twice.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.harness_lib import bootstrap, check, counts as _tally, section  # noqa: E402

bootstrap()


from engine import models                                             # noqa: E402
from engine.models import _FallbackLLM, _is_transient_server_error     # noqa: E402

# The real bodies, verbatim from `data/oddball.log`. Written out rather than paraphrased: the
# branching reads these strings, so a paraphrase would be testing a sentence nobody ever sends.
BODY_503 = ("503 UNAVAILABLE. {'error': {'code': 503, 'message': 'This model is currently "
            "experiencing high demand. Spikes in demand are usually temporary. Please try "
            "again later.', 'status': 'UNAVAILABLE'}}")
BODY_429 = ("429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': 'You exceeded your "
            "current quota', 'status': 'RESOURCE_EXHAUSTED'}}")


class ApiError(Exception):
    """Stands in for google.genai.errors.APIError — the thing that carries a status code."""

    def __init__(self, code: int, body: str) -> None:
        super().__init__(body)
        self.code = code


class Model:
    """A chat model that answers, or raises, and counts how often it was asked."""

    def __init__(self, name: str, raises: Exception | None = None) -> None:
        self.name = name
        self.raises = raises
        # A one-element list so a bound clone shares it. See `bind_tools`.
        self._tally = [0]
        self.bound: list | None = None

    def bind_tools(self, tools, **kwargs):
        """A bound clone that counts onto the SAME tally as the model it came from.

        Without the shared counter a call made through a bound model is counted nowhere, and
        section 4's whole claim — that one failed call costs exactly one fallback call — cannot
        be stated as a number. The first version of that check was written `or True` because of
        it, which is a check that cannot fail: worse than no check, and the exact thing the
        2026-09-23 review was written up for.
        """
        clone = Model(self.name, self.raises)
        clone.bound = list(tools)
        clone._tally = self._tally                                     # noqa: SLF001
        return clone

    @property
    def calls(self) -> int:
        return self._tally[0]

    def invoke(self, *args, **kwargs):
        self._tally[0] += 1
        if self.raises is not None:
            raise self.raises
        return f"{self.name} answered"


def wrap(primary: Model, fallback: Model) -> _FallbackLLM:
    """A wrapper over two stubs. The factory returns the SAME object so calls can be counted."""
    return _FallbackLLM(primary, lambda: fallback, fallback.name)


# =========================================================================================
section("1. what counts as 'the server is busy'")
# =========================================================================================

for code in (500, 502, 503, 504):
    check(_is_transient_server_error(ApiError(code, f"{code} something")) is True,
          f"HTTP {code} is a server failure and may be retried elsewhere")

check(_is_transient_server_error(ApiError(429, BODY_429)) is False,
      "**429 is NOT**, and this is the check that protects the quota latch",
      "a quota failure laundered onto a second model spends the router's bucket to hide the "
      "agent's exhaustion, and nothing learns that the budget is gone")
check(_is_transient_server_error(ApiError(400, "400 INVALID_ARGUMENT")) is False,
      "nor is a 400 — a malformed request fails identically on any model")
check(_is_transient_server_error(ApiError(404, "404 NOT_FOUND")) is False,
      "nor a 404")

# Everything above carried a status code. These do not, which is the case a harness stub and a
# provider that wraps its errors both produce.
check(_is_transient_server_error(RuntimeError(BODY_503)) is True,
      "an exception with no .code is read from its message instead", BODY_503[:60])
check(_is_transient_server_error(RuntimeError(BODY_429)) is False,
      "and the 429 exclusion still holds when there is no code to read",
      "this is the path a stub takes, so a harness that only used codes would not test it")

# =========================================================================================
section("2. a busy server is answered by the other model")
# =========================================================================================

primary = Model("flash", raises=ApiError(503, BODY_503))
fallback = Model("flash-lite")
answer = wrap(primary, fallback).invoke("how wide for 3 amps")

check(answer == "flash-lite answered", "a 503 on the primary is answered by the fallback", answer)
check(primary.calls == 1, "the primary was tried exactly once", f"{primary.calls} calls")
check(fallback.calls == 1, "and the fallback exactly once", f"{fallback.calls} calls")

healthy = Model("flash")
never = Model("flash-lite")
check(wrap(healthy, never).invoke("x") == "flash answered",
      "a healthy call is answered by the primary")
check(never.calls == 0, "and the fallback is never built or called on a healthy turn",
      "the fallback shares ROUTER_MODEL's bucket; spending it on working turns would be a bug")

# =========================================================================================
section("3. a dry quota is NOT rescued — it is raised, so the latch can see it")
# =========================================================================================

primary = Model("flash", raises=ApiError(429, BODY_429))
fallback = Model("flash-lite")
raised = None
try:
    wrap(primary, fallback).invoke("anything")
except Exception as exc:                                               # noqa: BLE001
    raised = exc

check(isinstance(raised, ApiError) and raised.code == 429,
      "a 429 propagates unchanged to Engine.ask", f"got {raised!r}")
check(fallback.calls == 0,
      "and the fallback is NOT called", f"{fallback.calls} calls — the router's bucket was spent")

# A fallback that fails too must raise its own error rather than swallowing the turn.
primary = Model("flash", raises=ApiError(503, BODY_503))
fallback = Model("flash-lite", raises=ApiError(503, BODY_503))
raised = None
try:
    wrap(primary, fallback).invoke("anything")
except Exception as exc:                                               # noqa: BLE001
    raised = exc
check(isinstance(raised, ApiError) and raised.code == 503,
      "when BOTH are busy the error still reaches the caller",
      "swallowing it here would cost the turn its message from `_failure_line`")

# =========================================================================================
section("4. the fallback survives bind_tools — and no tool is re-run")
# =========================================================================================
#
# Both halves are the design. `with_fallbacks` was refused because its result has no
# `bind_tools`, and an agent-level retry was refused because it re-enters tools.

primary = Model("flash", raises=ApiError(503, BODY_503))
fallback = Model("flash-lite")
bound = wrap(primary, fallback).bind_tools(["save_to_vault", "read_from_vault"])

check(hasattr(bound, "invoke") and hasattr(bound, "bind_tools"),
      "binding tools returns something that is still a fallback-capable model")
answer = bound.invoke("write that down")
check(answer == "flash-lite answered",
      "a tool-calling first pass falls back too", answer)
check(bound._primary.bound == ["save_to_vault", "read_from_vault"],        # noqa: SLF001
      "the tools reached the primary")
check(bound._make_fallback().bound == ["save_to_vault", "read_from_vault"],  # noqa: SLF001
      "and the SAME tools reached the fallback",
      "a fallback bound to nothing would answer a tool-calling prompt in prose")

# **The safety claim, stated as a count.** One failed model call costs exactly one fallback
# model call. An agent-level retry would instead re-enter the agent, re-running a first pass
# whose `save_to_vault` had already fired — the duplicated note this design exists to avoid.
first = Model("flash", raises=ApiError(503, BODY_503))
spare = Model("flash-lite")
wrap(first, spare).bind_tools(["save_to_vault"]).invoke("first pass")
check(first.calls == 1 and spare.calls == 1,
      "one failed tool-calling pass costs exactly one primary try and one fallback try",
      f"primary {first.calls}, fallback {spare.calls} — anything more means a pass was repeated, "
      f"and a repeated pass repeats its tools")

# And the wrapper does not LATCH onto the fallback. The next call tries the primary again,
# because a 503 is a moment of congestion and not a verdict on the model.
recovered = Model("flash")
spare = Model("flash-lite")
llm = wrap(recovered, spare)
llm.invoke("first")
llm.invoke("second")
check(recovered.calls == 2 and spare.calls == 0,
      "and a later call goes back to the primary rather than sticking on the fallback",
      f"primary {recovered.calls}, fallback {spare.calls} — the fallback shares ROUTER_MODEL's "
      f"bucket, so sticking to it would quietly spend the routing budget all day")

# =========================================================================================
section("5. switched off, it is exactly what it was before")
# =========================================================================================

was_model, was_fallback = models.AGENT_MODEL, models.AGENT_FALLBACK_MODEL
try:
    models.AGENT_FALLBACK_MODEL = ""
    check(type(models.build_agent_llm(0.1)).__name__ != "_FallbackLLM",
          "an empty ODDBALL_AGENT_FALLBACK_MODEL returns the plain model",
          "a box that does not want this must behave exactly as it did before 2026-10-01")

    models.AGENT_FALLBACK_MODEL = models.AGENT_MODEL
    check(type(models.build_agent_llm(0.1)).__name__ != "_FallbackLLM",
          "and so does a fallback that names the SAME model",
          "wrapping a model in itself would turn one 503 into two")

    models.AGENT_FALLBACK_MODEL = "gemini-3.5-flash-lite"
    check(type(models.build_agent_llm(0.1)).__name__ == "_FallbackLLM",
          "with one configured, the wrapper is what the agents get")
finally:
    models.AGENT_MODEL, models.AGENT_FALLBACK_MODEL = was_model, was_fallback

# =========================================================================================
section("6. every routed agent actually asks for it")
# =========================================================================================
#
# Parsed, not grepped — `build_agent_llm` appears in this repo's prose more than in its code,
# and a check that goes green on a comment is a failure this project has recorded three times.

import ast                                                            # noqa: E402

REPO = Path(__file__).resolve().parents[1]
for name in ("academic", "firmware", "hardware", "math", "os", "quiz", "web"):
    src = (REPO / "agents" / f"{name}_agent.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    builds = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
              and isinstance(n.func, ast.Name) and n.func.id == "build_agent_llm"]
    hand_rolled = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                   and isinstance(n.func, ast.Name) and n.func.id == "ChatGoogleGenerativeAI"]
    check(bool(builds) and not hand_rolled,
          f"{name}_agent builds its model through build_agent_llm",
          f"{len(builds)} builder call(s), {len(hand_rolled)} hand-rolled — a hand-rolled one "
          f"has no fallback, and that is how six of seven agents would quietly keep failing")


if __name__ == "__main__":
    print("\n" + "=" * 78)
    print(f"  {_tally.passed + _tally.failed} checks, {_tally.passed} passed, "
          f"{_tally.failed} failed")
    print("=" * 78)
    if _tally.failed:
        print(f"\n  {_tally.failed} RED\n")
        raise SystemExit(1)
    print(f"\n  {_tally.passed}/{_tally.passed} checks passed — all green\n")
    raise SystemExit(0)
