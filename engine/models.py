#!/usr/bin/env python3
"""
Module:  models.py
Purpose: Which Gemini model does which job, and why. One place, not seven.
Author:  LB
Date:    2026-08-19

## The measurement that made this file necessary

**The free tier is 20 requests per day, per model, per project — not ~1,500.**

Measured 2026-08-19 against this project's own key, from the 429 body:

    quotaId:     GenerateRequestsPerDayPerProjectPerModel-FreeTier
    quotaMetric: generativelanguage.googleapis.com/generate_content_free_tier_requests
    quotaValue:  20
    model:       gemini-3.5-flash

`~/oddball/CLAUDE.md` records the assumption "a *free* Gemini API key from AI Studio is
available separately (~1,500 req/day)". For **gemini-3.5-flash that is wrong by a factor of
75**, and the whole architecture rests on it: a merged turn costs a router call plus one or
two agent calls, so 20/day is roughly **seven to ten questions before he goes quiet for the
rest of the day**. The first end-to-end smoke test of `Engine.ask()` exhausted it in five.

## What the quota being PER MODEL buys

Each model name has its own daily bucket. So splitting jobs across models is not a trick —
it multiplies the usable budget, and it happens to be the right engineering call anyway:

    ROUTER   a 9-way classification with a fixed schema. No reasoning, no long output.
             `flash-lite` does it correctly in ~890ms and leaves `flash`'s bucket alone.
    AGENT    register values, IPC-2221 numbers, physics. Where accuracy is worth paying for.
    PERSONA  jokes and chit-chat. Wrong is cheap here, so it runs on lite as well.

Measured 2026-08-19, same routing prompt, same question:

    gemini-3.5-flash-lite      890ms   -> hardware   (correct)
    gemini-3.1-flash-lite    25469ms   -> hardware   (correct, but unusable on the turn path)

## If he goes quiet

A 429 is not a bug and must not be reported as one. `engine/core.py` catches it and says so.
The real fixes, in the order LB should consider them:

1. Ask fewer questions per turn — the UTILITY route already costs nothing, and widening it is
   free capacity.
2. Enable billing on the API project. LB's standing decision is no card, so this is his call
   and nobody else's.
3. Put Tier 1 back for PERSONA — `brains/local.py` in the standalone assistant ran a local
   LFM2.5 on the Pi with no quota at all. It was deliberately not carried over in the merge,
   and jokes are exactly the traffic it was good at.
"""

from __future__ import annotations

import logging
import os
import warnings
from pathlib import Path

from dotenv import load_dotenv

LOG = logging.getLogger("oddball.models")

__all__ = ["ROUTER_MODEL", "AGENT_MODEL", "AGENT_FALLBACK_MODEL", "build_agent_llm",
           "PERSONA_MODEL", "VISION_MODEL",
           "PERSONA_FALLBACK_MODEL", "OPENROUTER_BASE_URL", "OPENROUTER_API_KEY",
           "LOCAL_BASE_URL", "LOCAL_API_KEY",
           "persona_provider", "build_persona_llm",
           "FREE_TIER_DAILY_LIMIT", "LLM_MAX_RETRIES", "CLOUD_TIMEOUT_S"]

# Measured, not documented — from the 429 body on 2026-08-19. Defined above the key
# guard because the guard quotes it.
FREE_TIER_DAILY_LIMIT = 20


# Loaded HERE, and this is the only place it should be.
#
# `router.py` builds its LangChain chain at import time, and ChatGoogleGenerativeAI validates
# the key in its constructor — so the key must be in the environment before `import router`
# happens, not before `main()` runs. `main.py` called `load_dotenv()` at the top and that was
# enough for `python main.py`, and enough for nothing else: `python -m engine.run_voice` and
# every harness that imports the engine went straight past it and died in Pydantic validation.
#
# models.py is imported by router.py before the chain is built, so putting it here fixes every
# entry point at once, including ones not written yet.
#
# The path is explicit rather than `load_dotenv()` bare: the no-argument form finds the file by
# walking up from the CALLER's frame, which fails outright under `python -` and finds the wrong
# thing under a systemd unit whose working directory is not the repo.
REPO_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = REPO_ROOT / ".env"
load_dotenv(ENV_FILE)

# Below load_dotenv because it reads its settings from the environment when imported.
from engine import claude_brain                                          # noqa: E402

# GEMINI_API_KEY is accepted as an alias, and that is not politeness — it is what the
# standalone assistant's `brains/gemini.py` read, so a Pi that has been running Tier 3 already
# has a `.env` using that name. Without this, deploying the merged copilot onto that Pi fails
# at import with a Pydantic validation error, which reads as a broken install rather than as
# one renamed variable.
if not os.environ.get("GOOGLE_API_KEY") and os.environ.get("GEMINI_API_KEY"):
    os.environ["GOOGLE_API_KEY"] = os.environ["GEMINI_API_KEY"]

# Checked HERE, for the same reason load_dotenv is here: this module is imported before
# `router.py` builds its chain, and ChatGoogleGenerativeAI validates the key in its
# constructor. Without this guard a missing key surfaces as a twenty-line Pydantic traceback
# from inside LangChain — which, under a systemd unit on a headless Pi, is a journal entry
# nobody can act on. The message names the file to create and the page to get a key from.
def _key_problem(key: str) -> str | None:
    """Why this key cannot be real, or None if it looks plausible.

    Checked at import so a bad key fails at STARTUP, next to the file that holds it, instead
    of at question time as a spoken "my API key isn't working" with the reason buried in a log.

    That is not hypothetical. On 2026-08-19 the Pi ran for twenty minutes answering every
    question with that line, because `.env` on both boxes contained the literal string
    `PASTE_NEW_KEY_HERE` — the placeholder out of the setup instructions, pasted verbatim. Every
    layer behaved correctly and none of them could say the useful thing.

    Deliberately NOT a format regex beyond a length floor. Google has changed its key shape at
    least once (this project has seen both `AIza…` and `AQ.Ab8…`), and a validator that rejects
    the next valid format is worse than no validator: it fails closed on a working key, and the
    error tells you to fix the one thing that is not wrong.
    """
    if not key:
        return "is not set"
    lowered = key.lower()
    for placeholder in ("paste", "your-key", "your_key", "here", "xxx", "<", ">", "example"):
        if placeholder in lowered:
            return f"is still the placeholder text ({key[:24]}…)" if len(key) > 24 else \
                   f"is still the placeholder text ({key})"
    if len(key) < 20:
        return f"is only {len(key)} characters — real keys are around 39"
    if any(c.isspace() for c in key):
        return "contains whitespace, so it was probably wrapped or partly pasted"
    return None


_problem = _key_problem(os.environ.get("GOOGLE_API_KEY", "").strip())
if _problem:
    raise SystemExit(
        f"\nThe Gemini API key {_problem}.\n\n"
        f"  File:    {ENV_FILE}\n"
        f"  Content: GOOGLE_API_KEY=AIza...        <- the actual key, not this text\n\n"
        f"Get one from https://aistudio.google.com/apikey — the free tier is "
        f"{FREE_TIER_DAILY_LIMIT} requests per model per day.\n\n"
        # `Read-Host -AsSecureString`,
        # so the key is not echoed, and does not land in PSReadLine's history file, which
        # keeps every command ever typed in plain text. `tools/os_controller.py` refuses to
        # read that file for exactly this reason, so it would be poor form to fill it.
        #
        # No `chmod` equivalent is offered. `.env` inherits the repo directory's ACL, and
        # an icacls line here would be one more thing to get subtly wrong.
        f"Avoid retyping it — pipe it in so nothing can be truncated, and so the key "
        f"never lands in your shell history:\n"
        f"  $k = Read-Host 'paste the key' -AsSecureString\n"
        f"  [Runtime.InteropServices.Marshal]::PtrToStringAuto("
        f"[Runtime.InteropServices.Marshal]::SecureStringToBSTR($k)) |\n"
        f"    ForEach-Object {{ \"GOOGLE_API_KEY=$_\" }} |\n"
        f"    Set-Content -Encoding utf8 '{ENV_FILE}'\n\n"
        f"`.env` is gitignored and excluded from the deploy, so it is created once per machine "
        f"and never syncs.\n"
    )

# The lite models use fixed sampling and warn, on EVERY call, that `temperature` was ignored.
# It is true and it is not actionable — routing wants temperature 0 and gets deterministic
# behaviour regardless — so it is noise printed once per question, in the middle of the answer.
#
# Filtered narrowly by message and category rather than with a blanket
# `warnings.filterwarnings("ignore")`, which is what the original main.py did: a global ignore
# also hides the deprecation warnings that are the only notice LangChain gives before an
# import moves, and this project is pinned across two LangChain 1.x minors.
warnings.filterwarnings("ignore", message=r".*uses fixed sampling defaults.*",
                        category=UserWarning)

# Overridable from .env so LB can move a job to another model without editing code — which is
# the whole reason this file exists, since the name used to be hardcoded in seven places.
# How many times a failed request is retried. **The default is zero, and that is measured.**
#
# ==========================================================================================
# 0 -> 3 on 2026-10-01, via `ODDBALL_LLM_MAX_RETRIES` in `.env`. The paragraph below is still
# the argument for the DEFAULT; this is the measurement that overrode it.
# ==========================================================================================
#
# The cost named at the bottom of this comment — "a genuinely transient blip ... a 503 ... now
# fails the turn" — came due. In the week to 2026-10-01, **15 turns of about 184 died on a
# Gemini `503 UNAVAILABLE`, roughly 8%**, across every route, in clusters: four inside 51
# seconds on 09-30. Google-side congestion, not a fault here.
#
# The 217 seconds below came from the SDK's own default of 5-6 attempts with backoff capped at
# 60s. **Three attempts is ~1s + ~2s of jittered backoff**, so a call that was always going to
# fail costs about three seconds, and a 503 returns instantly (`agent 0.00s` in every log line)
# so a healthy turn pays nothing.
#
# Known and accepted: `CLOUD_TIMEOUT_S` is a PER-REQUEST timeout, not a deadline across
# attempts, so a pathological run can exceed 20s. Written down rather than discovered later.
#
# The google-genai SDK retries a 429 with exponential backoff - 1.78s, 2.54s, 4.44s, 8.79s,
# 16.5s - and on 2026-08-22 that turned one turn into **217 seconds** while the free tier was
# gone. A daily quota does not come back in 8 seconds, so every one of those retries was
# certain to fail before it was sent. Worse, the turn thread is the thread that drains the
# microphone: 3,568 audio frames were dropped while he sat there retrying.
#
# Measured with the quota actually exhausted: default (6) took 217s to give up, 0 took **0.2s**.
#
# The cost of this is real and worth naming: a genuinely transient blip - a dropped wifi packet,
# a 503 - now fails the turn instead of being retried invisibly. That is the right trade at
# 40 words per turn. He says "something went wrong", LB asks again, and it costs three seconds
# rather than three minutes of being deaf. Override with ODDBALL_LLM_MAX_RETRIES if a flaky
# link ever makes that the wrong call.
LLM_MAX_RETRIES = int(os.environ.get("ODDBALL_LLM_MAX_RETRIES", "0"))

# How long a CLOUD call may take before the turn gives up on it.
#
# ## Measured, 2026-09-03, off `data/oddball.log`
#
# The local branch below has had `timeout=30` since it was written, with a comment saying
# exactly why: *"a wedged server is a slow turn and not a hung one."* **Neither cloud branch
# had one at all**, and the reasoning applies to them at least as strongly — a free-tier model
# on a bad day is a wedged server that happens to be somebody else's.
#
# What that cost, in agent-leg seconds:
#
#     147.8s   answering 'Yeah, yeah, yeah, yeah.'
#     134.6s   answering 'Mr. Albo.'
#      92.7s   answering a note request
#
# Thirty persona turns over three seconds came to **970 seconds — 16.2 minutes** — with the
# microphone shut and the face frozen in the `thinking` pose the whole time. The HTTP 200 comes
# back in about a second in every one of those; the rest is the response body arriving, which
# no retry setting and no quota check can see.
#
# 20s to match `ROUTER_DEADLINE_S` in `engine/core.py`, which was chosen the same way and for
# the same reason: the calls that WORK land in 0.77-0.88s, so this is more than twenty times
# the normal cost and cannot be hit by an ordinary slow day.
#
# **What this costs, stated plainly:** a genuinely slow answer is now a failed turn rather than
# a late one. That is the right trade at 40 words a turn — the same trade `LLM_MAX_RETRIES = 0`
# above already makes, for the same reason, and it is why these two constants sit together.
CLOUD_TIMEOUT_S = float(os.environ.get("ODDBALL_CLOUD_TIMEOUT_S", "20"))

ROUTER_MODEL = os.environ.get("ODDBALL_ROUTER_MODEL", "gemini-3.5-flash-lite")
AGENT_MODEL = os.environ.get("ODDBALL_AGENT_MODEL", "gemini-3.5-flash")

# What answers a routed question when AGENT_MODEL's servers will not. Added 2026-10-01.
#
# **A different model NAME, not a different provider, and the error says why.** Gemini's 503
# body is *"This MODEL is currently experiencing high demand"* — the congestion is per model, so
# the cheapest escape from `flash` being busy is `flash-lite`, which is the same SDK, the same
# key and the same tool-calling behaviour. Nothing about an agent's prompt has to change.
#
# **What it costs, said plainly:** this is also `ROUTER_MODEL`, so a fallback spends out of the
# bucket routing needs. At the measured rate — 15 failures in a week — that is noise against 20
# a day, and `Engine.ask`'s latch still protects the bucket if it ever does run dry.
#
# **An OpenRouter slug works here too** (`vendor/model`, as `ODDBALL_PERSONA_MODEL` already
# uses) and is the real answer if Google ever goes down as a whole rather than per model.
# `build_agent_llm` picks the client off the slash, exactly as `persona_provider` does.
#
# Set it equal to AGENT_MODEL, or empty, to switch the whole mechanism off.
AGENT_FALLBACK_MODEL = os.environ.get("ODDBALL_AGENT_FALLBACK_MODEL", "gemini-3.5-flash-lite")

# --- the persona, which is the one route that does not have to be Gemini ------------------
#
# **These four constants resolve to only TWO model names, and that was never written down.**
# `ROUTER_MODEL` and `PERSONA_MODEL` were both `gemini-3.5-flash-lite`, so routing and chit-chat
# shared one bucket of 20 requests a day — while `engine/core.py` claimed "D3 split the jobs
# across three model names precisely so that one running dry does not silence the others",
# which was true of two of them. The comment on VISION_MODEL below states its sharing plainly;
# this one hid.
#
# D3's remedy is the same either way: **the free tier is per model per project, so a different
# model name is a different 20 a day.** LB chose to spend that on a different PROVIDER rather
# than a different Gemini name, which buys the same separation and costs nothing extra —
# OpenRouter's `:free` tier is not drawn from the Google quota at all.
#
# `minimax/minimax-m2.7:free` was checked before this was written, because the persona route is
# also GENERAL, and GENERAL is **the only route that can file an upload**. A model without tool
# calling would break `save_to_vault` and `process_inbox_file` silently, on the one route that
# has no other home. Verified 2026-08-28 on the model's OpenRouter page: it accepts `tools` and
# `tool_choice` for function calling, and carries a 196,608-token context.
OPENROUTER_BASE_URL = os.environ.get("ODDBALL_OPENROUTER_BASE_URL",
                                     "https://openrouter.ai/api/v1")
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()

# Which model answers as Mr Odd Ball.
#
# **A key alone no longer switches the provider, and that is a measurement, not caution.**
# The default was `minimax/minimax-m2.7:free` whenever a key was present. Tested live on
# 2026-08-29 and reverted:
#
#     bare 10-word prompt, tools bound      minimax emits tool_calls    3/3
#     the REAL 6,608-char persona prompt    minimax emits tool_calls    0/3
#     the same prompt, gemini-3.5-flash-lite               tool_calls   1/1
#
# Three configurations of the persona prompt — temperature 0.8 and 0.2, vault+file tools and
# vault only — and minimax called nothing in any of them. Twice it said **"I've written that
# down"** while calling nothing, which is precisely the sentence `VAULT_INSTRUCTION` forbids.
#
# It is not that the model lacks tool calling. Its OpenRouter page advertises `tools` and
# `tool_choice`, and a short prompt proves it. **It stops calling them under a long system
# prompt**, which is worse than lacking the feature: it passes every cheap test and fails on
# the real one, silently, on the route that FILES EVERY UPLOAD.
#
# So OpenRouter is now opt-in BY MODEL NAME. Set `ODDBALL_PERSONA_MODEL` to a slug with a "/"
# in it and the OpenRouter path is taken; leave it unset and the character stays on Gemini
# whether or not a key is present. `tools/probe_persona_tools.py` is how a candidate earns it.
PERSONA_MODEL = os.environ.get("ODDBALL_PERSONA_MODEL", "gemini-3.5-flash-lite")

# The Gemini model to fall back to when OpenRouter is not configured. Named separately so the
# fallback is a decision with a name rather than a string buried in an `or`.
PERSONA_FALLBACK_MODEL = os.environ.get("ODDBALL_PERSONA_FALLBACK_MODEL",
                                        "gemini-3.5-flash-lite")


# --- the third option: a model on this machine ------------------------------------------------
#
# ## The persona is the one job small enough to run at home
#
# It is one to three spoken sentences, in character, with no reasoning in them. That is well
# inside a 1-3B instruct model, and this box has the room for it: a Ryzen 7 5700X with 8 cores
# and 32 GB, plus an RX 6600 whose 4 GB fits a 3B at Q4 through llama.cpp's Vulkan backend.
#
# ## Why it is worth having at all, stated as measurements
#
# Both hosted free tiers are small and both were exhausted on 2026-08-29:
#
#     Gemini      20 requests per model NAME per day
#     OpenRouter  50 requests per day   (429 at noon: "X-RateLimit-Remaining: 0")
#
# And PERSONA is not a luxury route. `router.py` sends GENERAL here too, which is every
# unrecognised question and every uploaded document, so a persona that is out of quota is an
# assistant that cannot file a syllabus.
#
# ## Set up as an OpenAI-compatible endpoint, deliberately
#
# Ollama and llama.cpp's `llama-server` both speak the OpenAI chat API, so this needs no new
# client, no new dependency, and no second code path to keep working — it is the SAME
# `ChatOpenAI` branch OpenRouter uses, pointed somewhere else. Nothing here is installed yet;
# this is the seam, and it stays inert until `ODDBALL_LOCAL_BASE_URL` is set.
#
#     ollama serve                                   # then, in another shell:
#     ollama pull llama3.2:3b
#     setx ODDBALL_LOCAL_BASE_URL http://127.0.0.1:11434/v1
#     setx ODDBALL_PERSONA_MODEL llama3.2:3b
#
# **A local model is chosen by URL, not by model name**, because a local name has no reliable
# shape — "llama3.2:3b" has no "/" and "qwen2.5/3b" does, so name-sniffing would guess wrong
# in both directions. The URL is the unambiguous signal and it is the thing that has to be
# right anyway.
LOCAL_BASE_URL = os.environ.get("ODDBALL_LOCAL_BASE_URL", "").strip()

# llama.cpp ignores it; Ollama ignores it; the OpenAI client REFUSES TO CONSTRUCT without one.
# So it is a placeholder rather than a secret, and saying so here stops the next person hunting
# for where the local key is configured.
LOCAL_API_KEY = os.environ.get("ODDBALL_LOCAL_API_KEY", "not-needed-for-a-local-server")


# Status codes that mean "the server, not the request". Lifted from the google-genai SDK's own
# `_RETRY_HTTP_STATUS_CODES` minus 408 and 429: a timeout is `CLOUD_TIMEOUT_S`'s business, and
# 429 is the one that must NEVER come here — see `_is_transient_server_error`.
_SERVER_ERROR_CODES = frozenset({500, 502, 503, 504})


def _is_transient_server_error(exc: BaseException) -> bool:
    """Is this a server that is busy, rather than a request that is wrong or a budget that is gone?

    **429 is excluded deliberately, and it is the whole safety argument of this module.** A quota
    failure has to reach `Engine.ask`, which latches the exhausted model for the rest of the day
    (`engine/quota.py`). Retrying it on a second Gemini model would spend the ROUTER's bucket to
    paper over the agent's, hide the exhaustion from the latch, and leave LB with no routing an
    hour later for reasons nothing logged. A 503 is the opposite: nothing is used up, the server
    is simply busy, and Google's own body says *"Spikes in demand are usually temporary."*

    The status code is preferred over the message because `google.genai.errors.APIError` carries
    one. The substring pass is for everything that does not — a `RuntimeError` raised by a
    harness stub, or a provider whose client wraps the error in something plainer.
    """
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        return code in _SERVER_ERROR_CODES
    text = str(exc)
    if "429" in text or "RESOURCE_EXHAUSTED" in text:
        return False
    return any(marker in text for marker in ("503", "502", "504", "UNAVAILABLE", "500 INTERNAL"))


class _FallbackLLM:
    """A chat model that answers on a second model when the first one's SERVER is busy.

    ## Per CALL, and that is a safety property rather than a style choice

    The obvious place for a fallback is around the agent: catch, rebuild, run the agent again.
    It is also wrong here, because an agent run is not idempotent. `agents/firmware_agent.py`
    and `agents/hardware_agent.py` both bind `save_to_vault`, and every one of them invokes the
    model two or three times — a first pass that may call tools, then a follow-up that writes
    the answer. A 503 on the FOLLOW-UP would re-run a first pass whose tools had already fired,
    and LB would get the note he asked for, twice.

    Wrapping the model instead means only the call that actually failed is repeated. Nothing a
    tool did is undone or redone, because no tool is re-entered.

    ## Why not `Runnable.with_fallbacks`

    LangChain has one, and it returns a `RunnableWithFallbacks` that has no `bind_tools`. The
    agents here use both forms of the same object — `llm.bind_tools(TOOLS).invoke(...)` for the
    first pass and a bare `llm.invoke(...)` for the follow-up — so the fallback has to survive
    binding. `bind_tools` below returns another wrapper with the tools bound to BOTH sides,
    which is the one thing the built-in cannot do.

    Everything else delegates to the primary, so this is a drop-in wherever a chat model was.
    """

    def __init__(self, primary, make_fallback, label: str = "", name: str = "",
                 should_fall_back=_is_transient_server_error) -> None:
        # Assigned first: `__getattr__` below reads `_primary`, and an instance that is asked
        # for an attribute before this line would recurse into it forever.
        self._primary = primary
        self._make_fallback = make_fallback
        self._label = label
        self._name = name or AGENT_MODEL
        self._should_fall_back = should_fall_back

    def bind_tools(self, tools, **kwargs):
        """Bind to both sides, so a fallback can answer a tool-calling first pass too."""
        return _FallbackLLM(self._primary.bind_tools(tools, **kwargs),
                            lambda: self._make_fallback().bind_tools(tools, **kwargs),
                            self._label, self._name, self._should_fall_back)

    def invoke(self, *args, **kwargs):
        try:
            return self._primary.invoke(*args, **kwargs)
        except Exception as exc:                                       # noqa: BLE001
            if not self._should_fall_back(exc):
                raise
            LOG.warning("agent model %s returned %s — answering on %s instead",
                        self._name, f"{type(exc).__name__}: {str(exc)[:200]}",
                        self._label or AGENT_FALLBACK_MODEL)
            # NOT wrapped in its own try. A fallback that also fails must raise its own
            # exception to `Engine.ask`, which is where the quota latch and `_failure_line`
            # live — swallowing it here would cost the turn its error message.
            return self._make_fallback().invoke(*args, **kwargs)

    def __getattr__(self, name):
        """Anything this class does not define behaves exactly as the primary does."""
        return getattr(self._primary, name)


def build_agent_llm(temperature: float = 0.1):
    """The chat model for every ROUTED agent — academic, firmware, hardware, math, os, web, quiz.

    Seven agents constructed `ChatGoogleGenerativeAI(model=AGENT_MODEL, ...)` by hand before
    this existed, which is why none of them had a fallback: adding one would have meant adding
    it eight times, in eight files, identically. `build_persona_llm` had made the same argument
    for the persona a fortnight earlier and this is the other half of it.

    Returns the plain model when no fallback is configured, so a box with
    `ODDBALL_AGENT_FALLBACK_MODEL=""` behaves exactly as it did before 2026-10-01.

    Claude answers when it is available (`engine/claude_brain.py`), with all of the above behind
    it. Any failure of Claude's falls back, not only a busy server: its tools never run, so no
    failure can leave something half done.
    """
    model = claude_brain.pick()
    if model:
        return _FallbackLLM(claude_brain.ClaudeLLM(CLOUD_TIMEOUT_S, model=model),
                            lambda: _build_gemini_agent_llm(temperature), AGENT_MODEL,
                            model, lambda _exc: True)
    return _build_gemini_agent_llm(temperature)


def _build_gemini_agent_llm(temperature: float):
    """`build_agent_llm` without Claude: Gemini, then the Gemini fallback."""
    from langchain_google_genai import ChatGoogleGenerativeAI          # noqa: PLC0415

    def _google(name: str):
        return ChatGoogleGenerativeAI(model=name, temperature=temperature,
                                      max_retries=LLM_MAX_RETRIES, timeout=CLOUD_TIMEOUT_S)

    primary = _google(AGENT_MODEL)
    if not AGENT_FALLBACK_MODEL or AGENT_FALLBACK_MODEL == AGENT_MODEL:
        return primary

    def _fallback():
        # The slash test is `persona_provider`'s, for the same reason: a name with a vendor in
        # it is an OpenRouter slug and needs the OpenAI-shaped client, and the two have to
        # agree or the call 404s on a model the service has never heard of.
        if "/" in AGENT_FALLBACK_MODEL:
            if not OPENROUTER_API_KEY:
                raise RuntimeError(
                    f"ODDBALL_AGENT_FALLBACK_MODEL={AGENT_FALLBACK_MODEL!r} is an OpenRouter "
                    f"slug but OPENROUTER_API_KEY is not set")
            from langchain_openai import ChatOpenAI                    # noqa: PLC0415

            return ChatOpenAI(model=AGENT_FALLBACK_MODEL, temperature=temperature,
                              max_retries=LLM_MAX_RETRIES,
                              base_url=OPENROUTER_BASE_URL, api_key=OPENROUTER_API_KEY,
                              default_headers={
                                  "HTTP-Referer": "https://github.com/mroddball89/mr-odd-ball-ee-copilot",
                                  "X-Title": "Mr Odd Ball EE Copilot",
                              },
                              timeout=CLOUD_TIMEOUT_S)
        return _google(AGENT_FALLBACK_MODEL)

    return _FallbackLLM(primary, _fallback, AGENT_FALLBACK_MODEL)


def persona_provider() -> str:
    """"claude", "local", "openrouter" or "google" — which service answers as Mr Odd Ball.

    `claude` whenever it is available. Of the others, `local` wins when `ODDBALL_LOCAL_BASE_URL` is set, because a machine that can answer for
    free should not be spending a quota. The remaining two are decided by whether
    `OPENROUTER_API_KEY` is set and whether `PERSONA_MODEL` looks like an OpenRouter slug
    (`vendor/model`), because those are the two things that have to agree. Setting
    `ODDBALL_PERSONA_MODEL` to a Gemini name with an OpenRouter key present is a perfectly
    reasonable thing to want, and it should not be overridden.
    """
    if claude_brain.available():
        return "claude"
    if LOCAL_BASE_URL:
        return "local"
    if OPENROUTER_API_KEY and "/" in PERSONA_MODEL:
        return "openrouter"
    return "google"


def build_persona_llm(temperature: float = 0.8, force_fallback: bool = False,
                      study: bool = False):
    """The chat model for the PERSONA and GENERAL routes.

    Args:
        temperature: sampling temperature. 0.8 for the character, lower for a re-phrase.
        force_fallback: skip the configured provider and build `PERSONA_FALLBACK_MODEL`
            directly. **This is the parameter that made the fallback real.** Everything the
            docstring below promised was true only at CONSTRUCTION time — a key that was
            absent. A provider that constructs perfectly and then never answers had no
            fallback at all, which is the failure measured on 2026-09-15 (see the section
            after next). `agents/persona_agent.py` passes True after catching one.

            When `ODDBALL_PERSONA_MODEL` already names a Gemini model this returns the same
            model again, and that is deliberate rather than a gap: at that point the call has
            degraded to "retry once", which is exactly right for the 503 UNAVAILABLE and 499
            CANCELLED that `gemini-3.5-flash` also produced in that log.
        study: the question is about school or electronics, so Claude answers with the main
            model and not the chat one (D63). The other providers have one model either way.

    Returns a LangChain chat model with `bind_tools` support either way, so
    `agents/persona_agent.py` does not care which provider answered.

    ## Measured, 2026-09-15, off `data/oddball.log`

    `nvidia/nemotron-3.5-lightning:free` on OpenRouter, paired attempt by attempt:

        16 attempts   7 answered   9 timed out      56% failure
        the last EIGHT consecutive attempts all failed

    Not one of the nine returned an HTTP 200 first — nothing came back at all inside
    `CLOUD_TIMEOUT_S`, so each cost 24 seconds of frozen face before "something went wrong".
    And six of the nine were `general`, not `persona`: this route is also the only one with
    `save_to_vault`, `read_from_vault` and the file tools bound, so a dead persona model takes
    out note-taking and document filing, not chit-chat.

    **Falls back to Gemini rather than failing.** An OpenRouter key that is absent, expired or
    rate-limited must not take the character offline — PERSONA is also GENERAL, which is where
    every unrecognised question and every upload lands. A missing key is reported once, loudly,
    in the log, and then he carries on as he did before this existed.
    """
    provider = "google" if force_fallback else persona_provider()

    if provider == "claude":
        return claude_brain.ClaudeLLM(CLOUD_TIMEOUT_S, model=claude_brain.pick(
            claude_brain.CLAUDE_MODEL if study else claude_brain.CHAT_MODEL))

    if provider == "local":
        from langchain_openai import ChatOpenAI                       # noqa: PLC0415

        LOG.info("persona: local %s at %s (no quota, no network)",
                 PERSONA_MODEL, LOCAL_BASE_URL)
        return ChatOpenAI(model=PERSONA_MODEL, temperature=temperature,
                          max_retries=LLM_MAX_RETRIES,
                          base_url=LOCAL_BASE_URL, api_key=LOCAL_API_KEY,
                          # A local model that is loading, swapping or thinking on CPU can sit
                          # for a while, and the caller is a voice turn. Bounded here rather
                          # than left to the client default, so a wedged server is a slow turn
                          # and not a hung one.
                          timeout=float(os.environ.get("ODDBALL_LOCAL_TIMEOUT_S", "30")))

    if provider == "openrouter":
        from langchain_openai import ChatOpenAI                       # noqa: PLC0415

        LOG.info("persona: OpenRouter %s (its own quota, separate from Gemini's)",
                 PERSONA_MODEL)
        return ChatOpenAI(model=PERSONA_MODEL, temperature=temperature,
                          max_retries=LLM_MAX_RETRIES,
                          base_url=OPENROUTER_BASE_URL, api_key=OPENROUTER_API_KEY,
                          # OpenRouter asks callers to identify themselves; it is optional and
                          # costs nothing, and an unattributed app is the first thing a free
                          # tier rate-limits.
                          default_headers={
                              "HTTP-Referer": "https://github.com/mroddball89/mr-odd-ball-ee-copilot",
                              "X-Title": "Mr Odd Ball EE Copilot",
                          },
                          # The measured one. A `:free` model answered 'Yeah, yeah, yeah,
                          # yeah.' in 147.8s on 2026-09-02, HTTP 200 in the first second and
                          # the body dribbling in for the rest. See CLOUD_TIMEOUT_S.
                          timeout=CLOUD_TIMEOUT_S)

    from langchain_google_genai import ChatGoogleGenerativeAI          # noqa: PLC0415

    model = PERSONA_MODEL if "/" not in PERSONA_MODEL else PERSONA_FALLBACK_MODEL

    if force_fallback:
        # Its own line, because the two below would both be wrong here and one of them
        # actively misleading — "set OPENROUTER_API_KEY" printed at the moment OpenRouter has
        # just failed would send LB to configure a key he already has.
        LOG.warning("persona: falling back to Gemini %s — the configured provider did not "
                    "answer. Routing is unaffected; this is the character and the vault.", model)
    elif OPENROUTER_API_KEY and "/" not in PERSONA_MODEL:
        LOG.info("persona: Gemini %s (an OpenRouter key is set, but ODDBALL_PERSONA_MODEL "
                 "names a Gemini model)", PERSONA_MODEL)
    elif not OPENROUTER_API_KEY:
        LOG.info("persona: Gemini %s — set OPENROUTER_API_KEY to give the character its own "
                 "quota instead of sharing the router's", PERSONA_FALLBACK_MODEL)
    return ChatGoogleGenerativeAI(model=model, temperature=temperature,
                                  max_retries=LLM_MAX_RETRIES, timeout=CLOUD_TIMEOUT_S)

# Reading a screenshot — `agents/screen_agent.py`. Defaults to the SAME NAME as AGENT_MODEL,
# which means it shares that model's daily bucket, and that is worth stating rather than hiding:
# looking at the screen costs the firmware agent a question.
#
# The reason it is a separate constant anyway is D3's own argument. The free tier is per model
# per project, so pointing this at a different model name is how LB buys screen-reading its own
# 20 requests a day without touching anything else — one environment variable, no code change.
# It is not defaulted that way because accuracy matters here more than budget: reading a dialog
# box off a downscaled JPEG is the job, and `flash-lite` is the model this repo already measured
# as the cheap one, not the careful one.
VISION_MODEL = os.environ.get("ODDBALL_VISION_MODEL", AGENT_MODEL)
