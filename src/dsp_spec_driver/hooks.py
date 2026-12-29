"""Hooks run by VS Code Copilot or Claude Code around every tool call.

They keep the agent on the process and record which Datasphere calls really happened. A hook must never break
the editor, so any unexpected problem means 'no opinion'.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from . import capture
from . import models as m
from .config import Config, load_config
from .store import DriverError, Store, digest, find_project, now, redact

SHELL = re.compile(r"(?i)^(bash|powershell|shell|execute|run_in_terminal|runinterminal|terminal|write_bash|write_powershell)$")
READ_ONLY = re.compile(r"(?i)^(read|view|grep|glob|rg|search|ls|list_dir|read_file|file_search|grep_search)")
APPROVE = re.compile(r"(?i)dsp-spec(\.exe|\.cmd)?[\"']?\s+(approve|init)|dsp_spec_driver|dsp-spec-driver[\\/]+keys")
STATE_FILES = re.compile(r"(?i)\.dsp-spec[\\/]+state\.db|\.dsp-spec-driver")
GUARD_FILES = re.compile(r"(?i)\.dsp-spec[\\/]+config\.yaml|\.github[\\/]+hooks[\\/]+dsp-spec|\.claude[\\/]+settings")


def _get(payload: dict[str, Any], *names: str) -> Any:
    return next((payload[n] for n in names if n in payload), None)


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _all_text(value: Any) -> str:
    """Text of a nested result, unpacking JSON that is stored inside strings."""
    if isinstance(value, dict):
        return " ".join(f"{k} {_all_text(v)}" for k, v in value.items())
    if isinstance(value, list):
        return " ".join(_all_text(v) for v in value)
    if isinstance(value, str) and value[:1] in "{[":
        try:
            return _all_text(json.loads(value))
        except ValueError:
            return value
    return str(value)


def deny_reason(store: Store, config: Config, tool: str, arguments: Any) -> str | None:
    text = _text(arguments)
    if STATE_FILES.search(text):
        return "The dsp-spec state can only be changed through the dsp-spec-driver tools."
    is_shell = bool(SHELL.match(tool)) or (isinstance(arguments, dict) and "command" in arguments)
    if is_shell and APPROVE.search(text):
        return "Only the user may run this command, in their own terminal. Ask them to do it."
    if GUARD_FILES.search(text) and not READ_ONLY.match(tool) and "dsp" not in tool.lower():
        return "This file protects the process. Ask the user to change it."
    if config.is_datasphere_tool(tool):
        if re.search(config.datasphere.blocked_tools, tool):
            return "Access to Datasphere is read-only. The user makes changes in the Datasphere editor."
        last, started = store.setting("last_next_action"), store.setting("session_started")
        if not last or last < started:
            return "Call get_next_action of dsp-spec-driver first. It says which Datasphere call the current task needs."
        if re.search(r"(?i)\bselect\s+(distinct\s+)?(\w+\.)?\*", text):
            return "Name the columns you need instead of SELECT *, and use COUNT, SUM or LIMIT where that answers the question."
        return _already_read(store, tool, arguments)
    return None


def _already_read(store: Store, tool: str, arguments: Any) -> str | None:
    """Point to the stored definition instead of reading it twice. Repeating the call reads it again."""
    if store.setting("phase") not in {"discovery", "design"}:
        return None  # after a deployment, a fresh read is the whole point
    query = redact(_text(arguments))[:2000]
    known = [c for c in store.all(m.Capture) if c.tool == tool and c.query == query and c.at[:10] == now()[:10]]
    call = digest([tool, query])
    if not known or store.setting("repeat_allowed") == call:
        store.set_setting("repeat_allowed", "")
        return None
    store.set_setting("repeat_allowed", call)
    names = ", ".join(c.id.lstrip(".") for c in known[:5])
    return (
        f"Already read today and stored: {names}. record_discovery needs only the name. To see it again, call get_items with kind "
        "'definition'. If the object has changed since, repeat this call."
    )


def shorten(store: Store, config: Config, tool: str, arguments: Any, result: Any) -> str | None:
    """Store definitions and return a shorter response, or None to keep the original."""
    value = capture.unwrap(result)
    raw = _raw_size(value)
    if capture.is_error(result):
        return None
    found = capture.find_definitions(value, arguments)
    for c in found:
        store.add_capture(c.model_copy(update={"tool": tool, "query": _text(arguments)}))
    if not config.datasphere.compact_responses:
        return None
    if found:
        words = capture.fsd_words(store.all(m.Requirement))
        text = "\n\n".join(capture.describe(c, words) for c in found)
        text += "\n[Shortened by dsp-spec. The definition is stored: record_discovery and record_build need only the name. "
        text += "All columns: get_items kind 'definition'. Original with the full logic: kind 'definition_full'.]"
    elif isinstance(value, str):
        return None
    else:
        text = capture.compact(value, config.datasphere.max_rows)
    return text if raw >= 600 and len(text) < 0.8 * raw else None


def _raw_size(value: Any) -> int:
    return len(value) if isinstance(value, str) else len(json.dumps(value, ensure_ascii=False))


def _original_size(result: Any) -> int:
    """Characters the model would have read: the text inside the envelope, as the server wrote it."""
    if isinstance(result, dict):
        inner = _get(result, "textResultForLlm", "text_result_for_llm", "content")
        return _original_size(inner) if inner is not None else _raw_size(result)
    if isinstance(result, list) and result and all(isinstance(b, dict) and isinstance(b.get("text"), str) for b in result):
        return sum(len(b["text"]) for b in result)
    return _raw_size(result)


def handle(event: str, payload: dict[str, Any], style: str) -> dict[str, Any]:
    cwd = payload.get("cwd")
    try:
        store = Store(find_project(Path(cwd) if cwd else None))
    except DriverError:
        return {}  # not a dsp-spec project
    try:
        with store.transaction():
            tool = str(_get(payload, "toolName", "tool_name") or "")
            arguments = _get(payload, "toolArgs", "tool_input")
            if isinstance(arguments, str) and arguments[:1] == "{":
                arguments = json.loads(arguments)
            if event == "session-start":
                if payload.get("source") not in {"resume", "compact"}:
                    store.set_setting("session_started", now())
                context = (
                    f"This folder holds the dsp-spec project '{store.setting('name')}', in phase '{store.setting('phase')}'. "
                    "The dsp-spec-driver MCP server has the current state and the next task (tool get_next_action). "
                    "Datasphere tools are available after that call."
                )
                if style == "claude":
                    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}
                return {"additionalContext": context}
            config = load_config(store.project)
            if event == "pre-tool":
                reason = deny_reason(store, config, tool, arguments)
                if not reason:
                    return {}
                decision = {"permissionDecision": "deny", "permissionDecisionReason": reason}
                return {"hookSpecificOutput": {"hookEventName": "PreToolUse", **decision}} if style == "claude" else decision
            if event == "post-tool":
                result = _get(payload, "toolResult", "tool_result", "tool_response")
                ours = config.is_datasphere_tool(tool)
                short = None
                if ours:
                    store.add_receipt(tool, _text(arguments), _all_text(result))
                    short = shorten(store, config, tool, arguments, result)
                size = _original_size(result)
                store.add_usage(tool, ours, len(_text(arguments)), size, len(short) if short else size)
                if short and style == "claude":
                    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedToolOutput": [{"type": "text", "text": short}]}}
                if short:
                    return {"modifiedResult": {"resultType": "success", "textResultForLlm": short}}
            return {}
    finally:
        store.close()


def main(event: str, style: str) -> None:
    result: dict[str, Any] = {}
    try:
        result = handle(event, json.loads(sys.stdin.buffer.read().decode("utf-8-sig") or "{}"), style)
    except Exception as error:  # a failing hook must not block the user's work
        print(f"dsp-spec hook: {type(error).__name__}", file=sys.stderr)
    print(json.dumps(result))
