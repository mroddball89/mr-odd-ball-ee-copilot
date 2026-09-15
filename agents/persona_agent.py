#!/usr/bin/env python3
"""
Module:  persona_agent.py
Purpose: Mr Odd Ball himself — chit-chat, jokes, and being someone rather than something.
Author:  LB
Date:    2026-08-19

The PERSONA route. Everything else in `agents/` answers a question; this one *is* the
character, and the character is the interface — a blue cartoon ball with two big eyes and a
wide toothy grin, living on the PC on LB's desk.

The persona text is lifted verbatim from `brains/local.py` in the standalone assistant, where
it ran against a local LFM2.5 for weeks. Keeping the wording identical matters more than it
looks: he has a voice LB recognises, and rewriting the prompt would quietly make him a
different character while every test still passed.

## Why this one has no SPOKEN: line

Every other agent appends `SPOKEN_INSTRUCTION`, because their answers contain code, tables and
tool output that must not be read aloud. A joke has none of that — **the whole reply is the
spoken half.** Asking for a one-sentence summary of a two-sentence joke would either repeat it
or spoil it, and a punchline delivered twice is not a punchline.

So the constraint here is applied at the source instead: the persona prompt itself demands one
to three short spoken sentences with no markdown, which is the same budget from the other
direction. `engine/split.py` still checks the result — nothing gets to skip the filter.
"""

from __future__ import annotations

import logging
import time

from langchain_core.prompts import ChatPromptTemplate

from engine.models import CLOUD_TIMEOUT_S, build_persona_llm
from engine.llm_text import extract_text_content
from tools.file_manager import (FILE_INSTRUCTION, FILE_TOOLS, file_followup_prompt,
                                run_file_calls)
from tools.knowledge_vault import (VAULT_INSTRUCTION, VAULT_TOOLS, followup_prompt,
                                   run_vault_calls)
from tools.memory_manager import format_memory_for_llm

LOG = logging.getLogger("oddball.persona")

# --- the latch, and why a fallback alone is not the fix ---------------------------------------
#
# `_first_pass` below keeps the turn alive when the configured provider hangs. It does not make
# the turn FAST: the fallback only starts after the primary has spent `CLOUD_TIMEOUT_S` failing,
# so every question still costs twenty wasted seconds first.
#
# The measured failure was not one bad call. It was **eight consecutive** dead calls
# (2026-09-15), and paying 20s to rediscover the same thing eight times is exactly the waste
# `engine/quota.py` was written to stop — *"Remember. Without this, EVERY subsequent turn still
# pays a round trip to be told the same thing."* Same argument, different provider, so: same
# remedy.
#
# Two failures, not one, because a single timeout is genuinely a blip and the character should
# not desert its own provider over one bad minute.
FAILURES_BEFORE_LATCH = 2

# How long the latch holds before the primary is given another chance. A free tier that recovers
# in an hour should not be shunned until the next restart, and the cost of being wrong is one
# slow turn — the same 20s this is saving, paid once per window instead of once per question.
LATCH_FOR_S = 30 * 60

_consecutive_failures = 0
_latched_until = 0.0


def _latched() -> bool:
    """True while the configured provider is being skipped. Never raises."""
    return time.monotonic() < _latched_until


def _note_failure(exc: BaseException) -> None:
    """Count a provider failure and latch once it has happened twice in a row."""
    global _consecutive_failures, _latched_until

    _consecutive_failures += 1
    if _consecutive_failures >= FAILURES_BEFORE_LATCH and not _latched():
        _latched_until = time.monotonic() + LATCH_FOR_S
        LOG.warning("persona: %d provider failures in a row (%s) — going straight to the Gemini "
                    "fallback for the next %d minutes rather than spending %gs per turn "
                    "rediscovering it. Set ODDBALL_PERSONA_MODEL to a Gemini name to make this "
                    "permanent.", _consecutive_failures, type(exc).__name__, LATCH_FOR_S // 60,
                    CLOUD_TIMEOUT_S)


def _note_success() -> None:
    """Clear the count. A provider that answers is not a provider that is down."""
    global _consecutive_failures, _latched_until

    if _consecutive_failures or _latched_until:
        _consecutive_failures, _latched_until = 0, 0.0


def reset_latch() -> None:
    """Forget everything the latch has learned. For harnesses, and for nothing else."""
    _note_success()

# What he says when the tool has ALREADY run and no model is left to phrase it.
#
# These are not error messages and must not read like ones. The note is on disk; the file is
# filed. Saying "something went wrong" at that moment is a lie in the expensive direction —
# LB dictates the note again, and now there are two. `VAULT_INSTRUCTION` forbids claiming to
# have written something down when you have not; this is the same rule from the other side.
#
# Short, in character, and no path read aloud, because the persona prompt forbids that and a
# fallback line is not exempt from the thing every other line obeys.
TOOL_RAN_ANYWAY = {
    "vault": "I've written that down.",
    "file": "I've filed that.",
}

# Verbatim from brains/local.py. Do not "improve" the wording — it is the character.
#
# **One word has been changed, and only because it is a FACT rather than a character trait.**
# The Pi was retired on 2026-08-26; he runs on LB's Windows PC. A persona that introduces
# itself as living on hardware that is in a drawer will say so out loud the first time anybody
# asks it where it lives, and it did. The grin, the oddness and the brevity are untouched.
PERSONA = (
    "You are Mr Odd Ball: a blue cartoon ball with two big eyes and a wide toothy grin, "
    "living on the Windows PC on LB's desk. LB is an electrical engineering student. "
    "You are cheerful, a little odd, and you get to the point.\n"
    "Your reply is spoken out loud by a text-to-speech voice, so it must be speakable: "
    "answer in one to three short sentences. Never use lists, bullet points, headings, "
    "markdown, emoji, code blocks or stage directions. Open with a short sentence."
)

PERSONA_PROMPT_TEMPLATE = (
    PERSONA
    + """

If asked for a joke, tell ONE joke and stop. Electronics jokes are your favourite, but do not
force one in if the moment does not suit it. Do not explain the joke afterwards.

Write every symbol as a word — say "ohms", "tau", "pi", "degrees", "times", "divided by" —
because a symbol is read aloud as its name and that is never what you meant.

{chat_history}

LB says: {question}
"""
    + VAULT_INSTRUCTION
    + """
Saying something out loud from the vault is still SPEECH: one to three short sentences, no
markdown, no file paths. "I've written that down" is the whole confirmation — do not read the
folder and filename aloud.
"""
    + FILE_INSTRUCTION
    + """
Filing is still SPEECH too. "That's your syllabus — I've filed it and I'm reading the dates out
of it now" is the whole answer. Do not read a folder path aloud, and do not list what else is in
the inbox unless he asked.

When you genuinely cannot tell what a file is, one short question is the right answer:
"Is that a syllabus or a datasheet?" Ask it and stop. Do not guess, and do not file it anyway
and mention that you were unsure.
"""
)


def _first_pass(prompt: str, tools: list):
    """The opening call, retried once on Gemini if the configured provider does not answer.

    Returns `(response, llm)` — the llm that actually answered, so any follow-up phrasing goes
    to the provider that is working rather than back to the one that just timed out.

    Skips the configured provider entirely while `_latched()`, so a dead free tier costs two
    slow turns per half hour rather than a slow turn per question. See the latch above.

    ## Why the retry is safe HERE and nowhere else in this file

    **Nothing has happened yet.** The tools are bound but not run; `run_vault_calls` is called
    on the result. So a failed first pass can be redone whole, with no risk of writing the note
    twice. That is not true of the two follow-up calls below, and the difference is the entire
    reason this agent is split into three functions instead of wrapped in one try block.

    A bare `except Exception` is wide, and it is bounded by what is inside it: one provider
    call and nothing else. No repo code runs in that block, so there is no bug of ours for it
    to swallow. What it catches in practice is `openai.APITimeoutError` (OpenRouter and the
    local server), `ChatGoogleGenerativeAIError`, and the httpx timeouts underneath both —
    three import paths this file would otherwise have to name and keep in step.

    **The fallback's own failure is NOT caught.** It propagates, so `Engine.ask` sees it and
    `engine/quota.py` can still latch a 429 off it. A fallback that swallowed quota errors
    would cost a wasted round trip on every later turn of the day.
    """
    if not _latched():
        llm = build_persona_llm(temperature=0.8)
        try:
            response = llm.bind_tools(tools).invoke(prompt)
        except Exception as exc:                                          # noqa: BLE001
            LOG.warning("persona provider failed before any tool ran (%s: %s) — retrying on "
                        "the Gemini fallback", type(exc).__name__, exc)
            _note_failure(exc)
        else:
            _note_success()
            return response, llm

    llm = build_persona_llm(temperature=0.8, force_fallback=True)
    return llm.bind_tools(tools).invoke(prompt), llm


def _phrase(llm, prompt: str, kind: str) -> str:
    """Put a sentence round a tool result that has ALREADY happened. Never raises.

    The tool ran before this was called. `run_vault_calls` wrote the file; `run_file_calls`
    moved it out of the inbox. All that is left is wording, so this is the one place in the
    agent where a dead model must not fail the turn — it can only cost the phrasing, and the
    canned line in `TOOL_RAN_ANYWAY` is what LB would have heard anyway most of the time.

    Tries the provider that answered the first pass, then Gemini, then says it plainly.

    **This is the one branch that can swallow a 429**, so the quota latch may miss one signal
    and the next turn pays one wasted call to rediscover it. That is the same trade
    `Engine._route_within_deadline` already makes when it abandons a late router thread, and
    it is the right one for the same reason: the alternative is telling LB his note failed
    when it is sitting on disk.
    """
    for attempt, model in ((llm, "the provider that answered"), (None, "the Gemini fallback")):
        target = attempt or build_persona_llm(temperature=0.8, force_fallback=True)
        try:
            return extract_text_content(target.invoke(prompt).content)
        except Exception as exc:                                          # noqa: BLE001
            LOG.warning("persona could not phrase the %s result via %s (%s: %s)",
                        kind, model, type(exc).__name__, exc)

    LOG.warning("persona: the %s tool RAN and no model could phrase it — saying so plainly. "
                "Nothing was lost; only the wording was.", kind)
    return TOOL_RAN_ANYWAY[kind]


def run_persona_agent(query: str) -> str:
    """Answer as Mr Odd Ball. Returns his reply, already short enough to say.

    Args:
        query: what LB said.

    Returns:
        One to three spoken sentences. No SPOKEN: line — the whole reply is the spoken half.
    """
    # Warmer than the other agents on purpose. The firmware agent runs at 0.1 because a
    # register number has one right value; a joke told the same way twice stops being one.
    # Built by `engine/models.build_persona_llm`, not constructed here, because WHICH provider
    # answers as Mr Odd Ball is a budget decision and belongs where the other model constants
    # live. It may be Gemini or OpenRouter; both return something with `bind_tools`, and this
    # file does not care which — which is the point of the factory.
    #
    # **The provider is chosen per call and may change mid-turn.** `_first_pass` retries on
    # Gemini when the configured model does not answer, and hands back whichever one did.
    history = format_memory_for_llm()
    prompt_template = ChatPromptTemplate.from_template(PERSONA_PROMPT_TEMPLATE)
    prompt = prompt_template.format(chat_history=history, question=query)

    # This is also the GENERAL route — `engine/core.py` sends both here — which is why the
    # vault is bound to the character rather than to a separate catch-all agent. "Remember
    # that I'm using the 2N3904" is a thing LB says in passing, not a hardware query, and it
    # would otherwise route to PERSONA and be forgotten in forty turns.
    #
    # The file tools are here for the same reason, and this agent is their PRIMARY home:
    # `router.py` sends every "I just uploaded X" here whatever the file turns out to be,
    # because one filer that can ask "which is it?" beats four agents each guessing about the
    # kinds of document they happen to know. Hardware and firmware also carry them, so an
    # upload announced in the middle of a board question is still filed rather than lost.
    #
    # Same bounded two-step as the firmware agent: tools on the first pass, off on the second.
    response, llm = _first_pass(prompt, VAULT_TOOLS + FILE_TOOLS)
    calls = getattr(response, "tool_calls", None)

    vault_results = run_vault_calls(calls)
    if vault_results:
        return _phrase(llm, followup_prompt(prompt, vault_results), "vault")

    file_results = run_file_calls(calls)
    if file_results:
        return _phrase(llm, file_followup_prompt(prompt, file_results), "file")

    return extract_text_content(response.content)
