#!/usr/bin/env python3
"""
Module:  claude_brain.py
Purpose: Claude as the model behind the agents, through the Claude Agent SDK.
Author:  LB
Date:    2026-12-27
Refs:    docs/DECISIONS.md D62, D63; https://code.claude.com/docs/en/agent-sdk/overview

`ClaudeLLM` has the two methods the agents use on a LangChain chat model, `bind_tools` and
`invoke`, so no agent knows which service answered.

**Claude never runs a tool.** The SDK normally runs tools itself, which would skip the "shall I?"
question in front of shell commands. Here every tool given to Claude is a stand-in that does
nothing, and Claude Code's own tools (Bash, Read, Edit...) are switched off. The request comes
back in `tool_calls` and the agent decides, exactly as with Gemini.

Sign-in is whatever Claude Code on this PC uses, so LB's calls count against his Claude plan.
Anybody else running this repo needs their own ANTHROPIC_API_KEY.
"""

from __future__ import annotations

import asyncio
import atexit
import importlib.util
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

LOG = logging.getLogger("oddball.claude")
logging.getLogger("claude_agent_sdk").setLevel(logging.WARNING)   # a line per session otherwise

__all__ = ["ClaudeLLM", "ClaudeError", "available", "pick", "CLAUDE_MODEL", "CHAT_MODEL"]

# Schoolwork, circuits and everything with an agent of its own.
CLAUDE_MODEL = os.environ.get("ODDBALL_CLAUDE_MODEL", "claude-opus-5-6")
# Casual chat, which does not need the big model and uses less of the plan on this one.
CHAT_MODEL = os.environ.get("ODDBALL_CLAUDE_CHAT_MODEL", "claude-sonnet-5-6")
# How hard he thinks: low, medium, high, xhigh, max. Low, because somebody is waiting to hear it.
CLAUDE_EFFORT = os.environ.get("ODDBALL_CLAUDE_EFFORT", "low")

_CREDENTIALS = Path.home() / ".claude" / ".credentials.json"
_SERVER = "ball"                       # tools reach Claude as mcp__ball__<name>
_PREFIX = f"mcp__{_SERVER}__"
_SYSTEM = "Do what the user message asks. It holds your full instructions and the conversation."

# Starting a session takes over a second, so one is started in advance for the last tool sets
# used. An idle one is thrown away after this long.
_MAX_SPARES = 2
_SPARE_LIFE_S = 20 * 60
# How long to leave Claude alone when the plan's limit is hit and no reset time is given.
_LIMIT_PAUSE_S = 60 * 60

_lock = threading.Lock()
_loop: "asyncio.AbstractEventLoop | None" = None
_spares: "dict[tuple, tuple]" = {}     # (model, tool names) -> (session, started at)
_limited_until: "dict[str, float]" = {}   # model -> wall clock, because the reset time is one


class ClaudeError(RuntimeError):
    """Claude gave no usable answer. No tool has run, so asking another model is safe."""


def available() -> bool:
    """Should this turn go to Claude? False means use the models in `engine/models.py`."""
    return pick() is not None


def pick(preferred: "str | None" = None) -> "str | None":
    """The Claude model to use: `preferred` (the main one if not given), or the other one while
    `preferred` is at its limit. None when Claude is not to be used at all.

    `ODDBALL_BRAIN=gemini` in `.env` turns Claude off. Harnesses never reach it by accident.
    """
    from tools.harness_env import running_under_harness                # noqa: PLC0415

    choice = os.environ.get("ODDBALL_BRAIN", "").strip().lower()
    if choice not in ("", "claude") or (not choice and running_under_harness()):
        return None
    signed_in = (_CREDENTIALS.exists() or os.environ.get("ANTHROPIC_API_KEY")
                 or os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"))
    if not signed_in or importlib.util.find_spec("claude_agent_sdk") is None:
        return None
    for model in (preferred or CLAUDE_MODEL, CLAUDE_MODEL, CHAT_MODEL):
        if time.time() >= _limited_until.get(model, 0.0):
            return model
    return None


def _pause(model: str, resets_at: "float | None", kind: "str | None" = None) -> None:
    """A plan limit is used up: stop asking until it resets.

    Opus and Sonnet can each have a weekly limit of their own. Any other limit covers both.
    """
    until = max(time.time() + 60, resets_at or time.time() + _LIMIT_PAUSE_S)
    models = (model,) if kind in ("seven_day_opus", "seven_day_sonnet") else (
        model, CLAUDE_MODEL, CHAT_MODEL)
    _limited_until.update(dict.fromkeys(models, until))
    LOG.warning("Claude plan limit reached (%s); not using %s until %s", kind or "unknown",
                " or ".join(sorted(set(models))),
                time.strftime("%a %H:%M", time.localtime(until)))


def _options(model: str, tools: tuple):
    """Session settings: LB's Claude Code settings, files and tools are all kept out."""
    from claude_agent_sdk import (ClaudeAgentOptions, SdkMcpTool,      # noqa: PLC0415
                                  create_sdk_mcp_server)
    from langchain_core.utils.function_calling import convert_to_openai_tool  # noqa: PLC0415

    async def stand_in(_args):
        return {"content": [{"type": "text", "text": "Passed on. Stop here."}]}

    specs = [convert_to_openai_tool(t)["function"] for t in tools]
    stand_ins = [SdkMcpTool(name=s["name"], description=s.get("description", ""),
                            input_schema=s["parameters"], handler=stand_in) for s in specs]
    return ClaudeAgentOptions(
        model=model, effort=CLAUDE_EFFORT, system_prompt=_SYSTEM,
        tools=[], skills=[], setting_sources=[], strict_mcp_config=True,
        mcp_servers=({_SERVER: create_sdk_mcp_server(_SERVER, tools=stand_ins)}
                     if stand_ins else {}),
        allowed_tools=[_PREFIX + s["name"] for s in specs], permission_mode="dontAsk",
        max_turns=1,
        # A prompt can hold text out of a PDF or a web page. Without this, "@C:/some/file" in it
        # would make Claude Code read that file.
        verbatim_prompts=True,
        cwd=tempfile.gettempdir(), env={"ENABLE_TOOL_SEARCH": "false"},
        stderr=lambda line: LOG.debug("claude: %s", line),
        extra_args={"no-session-persistence": None})


async def _read_reply(client, model: str) -> "tuple[str, list[dict]]":
    """Collect one answer as (text, tool calls). Raises ClaudeError when there is neither."""
    from claude_agent_sdk import (AssistantMessage, RateLimitEvent,    # noqa: PLC0415
                                  ResultMessage, TextBlock, ToolUseBlock)

    text, calls, problem = [], [], ""
    try:
        async for message in client.receive_response():
            if isinstance(message, RateLimitEvent):
                info = message.rate_limit_info
                if info.status == "rejected":
                    # Stop even if the account would carry on as paid extra usage.
                    _pause(model, info.resets_at, info.rate_limit_type)
                    raise ClaudeError("the Claude plan limit is used up")
            elif isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, TextBlock):
                        text.append(block.text)
                    elif isinstance(block, ToolUseBlock):
                        calls.append({"name": block.name.removeprefix(_PREFIX),
                                      "args": dict(block.input), "id": block.id})
            elif isinstance(message, ResultMessage):
                if message.api_error_status == 429:
                    _pause(model, None)
                if message.is_error or message.stop_reason == "refusal":
                    problem = f"{message.subtype} {message.stop_reason} {message.result or ''}"
    except ClaudeError:
        raise
    except Exception as exc:                                           # noqa: BLE001
        problem = f"{type(exc).__name__}: {exc}"

    # Stopping at `max_turns` straight after a tool request is reported as an error. It is the
    # normal ending here.
    if calls:
        return "".join(text), calls
    if problem or not "".join(text).strip():
        raise ClaudeError(problem.strip() or "Claude sent an empty answer")
    return "".join(text), []


class _Session:
    """One Claude session that answers one prompt. Connects at once, then waits for the prompt.

    Connecting, asking and closing happen in a single task because the SDK requires it.
    """

    def __init__(self, model: str, tools: tuple) -> None:
        self._prompt = asyncio.get_running_loop().create_future()
        self._task = asyncio.create_task(self._run(model, tools))
        # An unused session that fails must not print "exception was never retrieved".
        self._task.add_done_callback(lambda t: t.cancelled() or t.exception())

    async def _run(self, model: str, tools: tuple):
        from claude_agent_sdk import ClaudeSDKClient                   # noqa: PLC0415

        async with ClaudeSDKClient(_options(model, tools)) as client:
            content = await self._prompt

            async def one_message():
                yield {"type": "user", "message": {"role": "user", "content": content}}

            await client.query(one_message())
            return await _read_reply(client, model)

    async def ask(self, content):
        self._prompt.set_result(content)
        return await self._task

    def usable(self) -> bool:
        return not self._task.done()

    def close(self) -> None:
        self._task.cancel()


async def _ask(model: str, tools: tuple, content, timeout: float):
    """Answer on a waiting session if there is one, then start the next one."""
    key = (model, tuple(t.name for t in tools))
    session, started = _spares.pop(key, (None, 0.0))
    if session and (not session.usable() or time.monotonic() - started > _SPARE_LIFE_S):
        session.close()
        session = None
    session = session or _Session(model, tools)
    try:
        return await asyncio.wait_for(session.ask(content), timeout)
    except asyncio.TimeoutError:
        raise ClaudeError(f"Claude did not answer within {timeout:g} seconds") from None
    finally:
        session.close()
        _spares[key] = (_Session(model, tools), time.monotonic())
        while len(_spares) > _MAX_SPARES:
            _spares.pop(next(iter(_spares)))[0].close()


class _WindowlessLoop(asyncio.ProactorEventLoop):
    """Starts programs without a console window.

    He runs under pythonw, which has no console, so Windows opened one for every Claude session.
    Closing it killed the session. The SDK has no setting for this.
    """

    async def subprocess_exec(self, *args, **kwargs):
        flags = kwargs.pop("creationflags", 0) | subprocess.CREATE_NO_WINDOW
        return await super().subprocess_exec(*args, creationflags=flags, **kwargs)


def _background_loop() -> asyncio.AbstractEventLoop:
    """The event loop the sessions live on. The rest of the engine is ordinary threads."""
    global _loop
    with _lock:
        if _loop is None:
            _loop = _WindowlessLoop()
            threading.Thread(target=_loop.run_forever, name="claude", daemon=True).start()
            atexit.register(_close_spares)
        return _loop


def _close_spares() -> None:
    """Shut the waiting sessions when he exits, so no Claude process is left behind."""
    async def close() -> None:
        sessions = [session for session, _started in _spares.values()]
        _spares.clear()
        for session in sessions:
            session.close()
        await asyncio.gather(*(s._task for s in sessions), return_exceptions=True)

    try:
        asyncio.run_coroutine_threadsafe(close(), _loop).result(3)
    except Exception:                                                  # noqa: BLE001
        LOG.debug("could not close the waiting sessions", exc_info=True)


def _to_blocks(prompt) -> "list[dict]":
    """A prompt string, or LangChain messages holding text and images, as Claude content."""
    if isinstance(prompt, str):
        return [{"type": "text", "text": prompt}]
    blocks = []
    for message in prompt:
        parts = message.content
        for part in ([{"type": "text", "text": parts}] if isinstance(parts, str) else parts):
            if part["type"] == "text":
                blocks.append({"type": "text", "text": part["text"]})
                continue
            found = re.match(r"data:([^;]+);base64,(.*)", part["image_url"], re.S)
            if not found:
                raise ClaudeError("only an image held in memory can be sent")
            blocks.append({"type": "image", "source": {
                "type": "base64", "media_type": found[1], "data": found[2]}})
    return blocks


class ClaudeLLM:
    """Claude, shaped like the LangChain chat models the agents already use."""

    def __init__(self, timeout: float, tools: tuple = (), model: "str | None" = None) -> None:
        self._timeout = timeout
        self._model = model or CLAUDE_MODEL
        self._tools = tools

    def bind_tools(self, tools, **_kwargs) -> "ClaudeLLM":
        """The same model, able to ask for `tools`. It can only ask."""
        return ClaudeLLM(self._timeout, tuple(tools), self._model)

    def invoke(self, prompt):
        """Ask once. Returns an AIMessage with `.content` and `.tool_calls`.

        Raises:
            ClaudeError: no answer. Nothing has been run, so it is safe to ask another model.
        """
        from langchain_core.messages import AIMessage                  # noqa: PLC0415

        started = time.monotonic()
        try:
            text, calls = asyncio.run_coroutine_threadsafe(
                _ask(self._model, self._tools, _to_blocks(prompt), self._timeout), _background_loop()).result()
        except ClaudeError:
            raise
        except Exception as exc:                                       # noqa: BLE001
            raise ClaudeError(f"{type(exc).__name__}: {exc}") from exc
        LOG.info("%s answered in %.2fs%s", self._model, time.monotonic() - started,
                 f", asking for {', '.join(c['name'] for c in calls)}" if calls else "")
        return AIMessage(content=text, tool_calls=calls)
