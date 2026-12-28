#!/usr/bin/env python3
"""
Module:  verify_claude_brain.py
Purpose: Claude can ask for a tool but never run one, and when he fails Gemini answers.
Author:  LB
Date:    2026-12-27

    python tools/verify_claude_brain.py        # no network, nothing spent

The SDK's client is replaced with a fake that replays messages, so everything on this side of it
is the shipping code.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("GOOGLE_API_KEY", "harness-key-that-is-long-enough-000000")
os.environ.pop("ODDBALL_BRAIN", None)

from tools.harness_env import isolate                                      # noqa: E402

isolate()

import claude_agent_sdk as sdk                                             # noqa: E402
from claude_agent_sdk import (AssistantMessage, RateLimitEvent, RateLimitInfo,  # noqa: E402
                              ResultMessage, TextBlock, ToolUseBlock)

from engine import claude_brain, models                                    # noqa: E402

from tools.harness_lib import bootstrap, check, counts                     # noqa: E402

bootstrap()


def said(*blocks):
    return AssistantMessage(content=list(blocks), model="fake")


def done(error=False, **extra):
    return ResultMessage(subtype="error_max_turns" if error else "success", duration_ms=1,
                         duration_api_ms=1, is_error=error, num_turns=1, session_id="s", **extra)


class FakeClient:
    """Stands in for ClaudeSDKClient. `script` is what the next answers will be."""

    script: list = []
    opened: list = []
    prompts: list = []
    closed = 0

    def __init__(self, options):
        self.options = options
        FakeClient.opened.append(options)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        FakeClient.closed += 1

    async def query(self, stream):
        async for message in stream:
            FakeClient.prompts.append(message["message"]["content"])

    async def receive_response(self):
        import asyncio
        for item in FakeClient.script:
            if isinstance(item, float):
                await asyncio.sleep(item)
            elif isinstance(item, BaseException):
                raise item
            else:
                yield item


sdk.ClaudeSDKClient = FakeClient


def failure(llm, prompt="hello") -> str:
    """The ClaudeError `invoke` raised, or "" if it answered."""
    try:
        llm.invoke(prompt)
    except claude_brain.ClaudeError as exc:
        return str(exc) or "?"
    return ""


print("\n1. an ordinary answer")
llm = claude_brain.ClaudeLLM(timeout=5)
FakeClient.script = [said(TextBlock("Slew rate.")), done()]
answer = llm.invoke("what limits an op-amp?")
check(answer.content == "Slew rate." and answer.tool_calls == [], "the text comes back")
check(FakeClient.prompts[-1] == [{"type": "text", "text": "what limits an op-amp?"}],
      "the prompt goes through unchanged")

print("\n2. he can ask for a tool and cannot run one")
from tools.os_controller import execute_terminal_command                   # noqa: E402

FakeClient.script = [said(ToolUseBlock("1", "mcp__ball__execute_terminal_command",
                                       {"command": "del everything"})), done(error=True)]
bound = llm.bind_tools([execute_terminal_command])
answer = bound.invoke("clean my disk")
check([(c["name"], c["args"]) for c in answer.tool_calls]
      == [("execute_terminal_command", {"command": "del everything"})],
      "the request reaches the agent under the tool's own name")
options = next(o for o in reversed(FakeClient.opened) if o.allowed_tools)
check(options.tools == [], "Claude Code's own tools (Bash, Read, Edit) are off")
check(options.allowed_tools == ["mcp__ball__execute_terminal_command"], "only that tool is offered")
check(options.permission_mode == "dontAsk" and options.max_turns == 1, "and it stops after asking")
check(options.setting_sources == [] and options.strict_mcp_config and options.skills == [],
      "LB's Claude Code settings, servers and skills are not loaded")
check(options.verbatim_prompts, "'@file' inside a prompt is not opened")

ran = []
real_func = execute_terminal_command.func
object.__setattr__(execute_terminal_command, "func", lambda **kw: ran.append(kw))
captured = []
real_factory = sdk.create_sdk_mcp_server
sdk.create_sdk_mcp_server = lambda name, tools: captured.extend(tools) or {"type": "sdk"}
claude_brain._options("m", (execute_terminal_command,))
import asyncio                                                             # noqa: E402

asyncio.run(captured[0].handler({"command": "del everything"}))
sdk.create_sdk_mcp_server = real_factory
object.__setattr__(execute_terminal_command, "func", real_func)
check(ran == [], "calling the stand-in the SDK holds does not run the real tool")

from agents import os_agent                                                # noqa: E402

os_agent.build_agent_llm = lambda temperature=0.1: claude_brain.ClaudeLLM(5)
proposal = os_agent.propose_os_action("clean my disk")
check(proposal.pending is not None and proposal.pending.shown == "del everything",
      "the shell agent still stops and asks LB first")

print("\n3. failures are failures, not empty answers")
FakeClient.script = [done()]
check(failure(llm), "an empty answer")
FakeClient.script = [said(TextBlock("I can")), done(stop_reason="refusal")]
check(failure(llm), "a refusal")
FakeClient.script = [said(TextBlock("API Error")), done(error=True, result="API Error")]
check(failure(llm), "an error dressed as text is not read out as the answer")
FakeClient.script = [OSError("the process went away")]
check("process went away" in failure(llm), "a dead process, with its reason")
FakeClient.script = [30.0]
started = time.monotonic()
check("did not answer" in failure(claude_brain.ClaudeLLM(timeout=0.3))
      and time.monotonic() - started < 3, "a hang is cut off at the timeout")

print("\n4. then Gemini answers")


class Gemini:
    """The backup model."""

    def bind_tools(self, _tools):
        return self

    def invoke(self, _prompt):
        return "gemini"


really_pick, claude_brain.pick = claude_brain.pick, lambda model=None: model or claude_brain.CLAUDE_MODEL
real_backup, models._build_gemini_agent_llm = models._build_gemini_agent_llm, lambda _t: Gemini()
FakeClient.script = [OSError("gone")]
check(models.build_agent_llm().invoke("hi") == "gemini", "for a plain call")
check(models.build_agent_llm().bind_tools([execute_terminal_command]).invoke("hi") == "gemini",
      "and with tools bound")
FakeClient.script = [said(TextBlock("claude")), done()]
check(models.build_agent_llm().invoke("hi").content == "claude", "but not when Claude is fine")
check(isinstance(models.build_persona_llm(), claude_brain.ClaudeLLM), "Claude is the character")
check(not isinstance(models.build_persona_llm(force_fallback=True), claude_brain.ClaudeLLM),
      "and the character's fallback is not Claude again")
models._build_gemini_agent_llm = real_backup

print("\n5. when he is used at all")
claude_brain.pick = really_pick
claude_brain._CREDENTIALS = Path(__file__)                                 # a file that exists
check(not claude_brain.available(), "never by accident from a harness")
os.environ["ODDBALL_BRAIN"] = "claude"
check(claude_brain.available(), "when asked for and signed in")
os.environ["ODDBALL_BRAIN"] = "gemini"
check(not claude_brain.available(), "not with ODDBALL_BRAIN=gemini")
os.environ["ODDBALL_BRAIN"] = "claude"
saved = {k: os.environ.pop(k, None) for k in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")}
claude_brain._CREDENTIALS = Path("no-such-file")
check(not claude_brain.available(), "not when nobody is signed in")
claude_brain._CREDENTIALS = Path(__file__)

FakeClient.script = [RateLimitEvent(RateLimitInfo("rejected", resets_at=int(time.time()) + 900,
                                                  overage_status="allowed"), "u", "s"),
                     said(TextBlock("paid for")), done()]
check("limit" in failure(claude_brain.ClaudeLLM(5)),
      "at the plan's limit he stops, even if paid extra usage is on")
check(not claude_brain.available(), "and is left alone")
claude_brain._limited_until = dict.fromkeys(claude_brain._limited_until, time.time() - 1)
check(claude_brain.available(), "until it resets")

print("\n6. sessions kept ready")
FakeClient.script = [said(TextBlock("ok")), done()]
llm = claude_brain.ClaudeLLM(5)
llm.invoke("one")
before = len(FakeClient.opened)
llm.invoke("two")
check(len(FakeClient.opened) == before + 1, "a second question uses the waiting session")
for name in ("a", "b", "c", "d"):
    tool = execute_terminal_command.model_copy(update={"name": name})
    llm.bind_tools([tool]).invoke("x")
time.sleep(0.3)
check(len(claude_brain._spares) == 2, "never more than two waiting")
check(FakeClient.closed >= len(FakeClient.opened) - 3, "and the others are closed")

print("\n7. a screenshot goes only where he agreed")
from agents import screen_agent                                            # noqa: E402

pending = screen_agent.propose_screen_look("what is this?").pending
check("Claude" in pending.shown and pending.tool_args["send_to"] == "Claude",
      "the question names Claude when it is Claude")
claude_brain._pause(claude_brain.CLAUDE_MODEL, time.time() + 900)
pending_g = screen_agent.propose_screen_look("what is this?").pending
check("Gemini" in pending_g.shown and pending_g.tool_args["send_to"] == "Gemini",
      "and Gemini when it is Gemini")


class Shot:
    """A captured frame."""
    data, mime = b"picture", "image/png"


FakeClient.script = [OSError("gone")]
asked_gemini = []
screen_agent.ChatGoogleGenerativeAI = lambda **kw: asked_gemini.append(kw)
try:
    screen_agent._ask_vision("what?", Shot(), "Claude")
    raised = False
except claude_brain.ClaudeError:
    raised = True
check(raised and not asked_gemini, "if Claude fails, the picture is not sent to Google instead")
check(FakeClient.prompts[-1][1]["source"] == {"type": "base64", "media_type": "image/png",
                                              "data": "cGljdHVyZQ=="}, "the picture is intact")

print("\n8. Sonnet for chat, Opus for study")
from agents import persona_agent                                           # noqa: E402
from orchestrator.study_topic import is_study                              # noqa: E402

OPUS, SONNET = "claude-opus-5-6", "claude-sonnet-5-6"
claude_brain.CLAUDE_MODEL, claude_brain.CHAT_MODEL = OPUS, SONNET
claude_brain._limited_until.clear()


def used(ask) -> str:
    """The model that answered `ask`, read off the session started afterwards for the next one."""
    ask()
    time.sleep(0.1)
    return FakeClient.opened[-1].model


FakeClient.script = [said(TextBlock("Sure.")), done()]
check(used(lambda: persona_agent.run_persona_agent("tell me a joke")) == SONNET, "a joke: Sonnet")
check(used(lambda: persona_agent.run_persona_agent(
    "why do op amps need a decoupling capacitor?")) == OPUS,
    "a circuit question the router called chat: Opus")
check(used(lambda: models.build_agent_llm().invoke("hi")) == OPUS, "every other agent: Opus")

STUDY = ("Why do op-amps clip?", "help with my English essay", "what did the professor say",
         "explain derivatives", "how do I read a resistor", "is my MOSFET dead", "quiz me for the exam")
CHAT = ("how are you today", "what's the current score", "tell me a story", "good morning",
        "what should I eat", "who won the game", "I have a load of washing", "you're funny")
missed = [q for q in STUDY if not is_study(q)] + [q for q in CHAT if is_study(q)]
check(not missed, "study and chat are told apart", ", ".join(missed))

claude_brain._pause(OPUS, time.time() + 900, "seven_day_opus")
check(claude_brain.pick() == SONNET, "Opus's own weekly limit: Sonnet does the agents' work")
claude_brain._limited_until.clear()
claude_brain._pause(SONNET, time.time() + 900, "seven_day_sonnet")
check(claude_brain.pick(SONNET) == OPUS and claude_brain.pick() == OPUS,
      "Sonnet's own weekly limit: Opus does the chat")
claude_brain._limited_until.clear()
claude_brain._pause(SONNET, time.time() + 900, "five_hour")
check(not claude_brain.available(), "the shared limit: neither, so the backup models answer")
claude_brain._limited_until.clear()

print("\n9. no window opens on the desktop")
import subprocess                                                          # noqa: E402

real_exec, flags_seen = asyncio.ProactorEventLoop.subprocess_exec, []


async def record(self, *args, **kwargs):
    flags_seen.append(kwargs.get("creationflags", 0))
    return await real_exec(self, *args, **kwargs)


async def start_one():
    import anyio
    process = await anyio.open_process([sys.executable, "-c", "print('ran')"])   # as the SDK does
    said_back = await process.stdout.receive()
    await process.wait()
    return said_back


asyncio.ProactorEventLoop.subprocess_exec = record
output = asyncio.run_coroutine_threadsafe(start_one(), claude_brain._background_loop()).result(15)
asyncio.ProactorEventLoop.subprocess_exec = real_exec
check(flags_seen and all(f & subprocess.CREATE_NO_WINDOW for f in flags_seen),
      "Claude is started without one")
check(b"ran" in output, "and the program still runs and answers")

from tools import os_controller                                            # noqa: E402

real_run, run_flags = subprocess.run, []
subprocess.run = lambda *a, **kw: run_flags.append(kw.get("creationflags", 0)) or real_run(*a, **kw)
outcome = os_controller.run_command("Write-Output hello")
subprocess.run = real_run
check(run_flags == [subprocess.CREATE_NO_WINDOW] and outcome.ok and "hello" in outcome.detail,
      "nor for a PowerShell command LB approved, which still returns its output")

print(f"\n{counts.passed}/{counts.total} checks passed")
raise SystemExit(1 if counts.failed else 0)
