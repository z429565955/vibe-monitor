from __future__ import annotations

import json
import os
import stat
from collections.abc import Mapping
from pathlib import Path

from vibe_monitor.model import AgentEvent, EventType

from .common import Payload, make_event


def _last_step(path: Path) -> dict | None:
    # Conversation logs can grow to many megabytes. Inspect only the last
    # complete record, never an earlier reply behind a new prompt/tool step.
    limit = 1024 * 1024
    if path.resolve() != path:
        return None
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            return None
        start = max(0, info.st_size - limit)
        stream.seek(start)
        data = stream.read(info.st_size - start).rstrip(b"\r\n")
    _, newline, line = data.rpartition(b"\n")
    if start and not newline:
        return None
    record = json.loads(line)
    return record if isinstance(record, dict) else None


def _final_reply(payload: Payload, session: str) -> str | None:
    raw_path = payload.get("transcriptPath")
    if not isinstance(raw_path, str) or not raw_path or Path(session).name != session or session in {".", ".."}:
        return None
    try:
        path = Path(raw_path).expanduser()
        base = Path.home() / ".gemini"
        if not any(path == base / product / "brain" / session / ".system_generated/logs/transcript.jsonl"
                   for product in ("antigravity-cli", "antigravity", "antigravity-ide")):
            return None
        step = _last_step(path)
        if (not step or step.get("source") != "MODEL" or step.get("type") != "PLANNER_RESPONSE"
                or step.get("status") != "DONE" or step.get("tool_calls")):
            return None
        if "content" in (step.get("truncated_fields") or []):
            full = _last_step(path.with_name("transcript_full.jsonl"))
            if not full or type(step.get("step_index")) is not int:
                return None
            keys = ("step_index", "type", "source", "status", "created_at")
            if (any(step.get(key) != full.get(key) for key in keys) or full.get("tool_calls")
                    or "content" in (full.get("truncated_fields") or [])):
                return None
            step = full
        content = step.get("content")
        if isinstance(content, str):
            return content.strip() or None
        return None
    except (OSError, ValueError, RuntimeError, TypeError, RecursionError):
        return None


def normalize(payload: Payload) -> list[AgentEvent]:
    """Observe native hooks and attach the visible final reply on completion."""

    session = payload.get("conversationId")
    if not isinstance(session, str) or not session.strip():
        return []
    hook = payload.get("hook_event_name")
    if not isinstance(hook, str):
        return []
    # Do not pass the original payload to make_event: it can contain prompts,
    # tool arguments, transcript paths and raw errors with private content.
    clean = {"session_id": session.strip(), "hook_event_name": hook}
    roots = payload.get("workspacePaths")
    if isinstance(roots, list):
        project = next((root for root in roots if isinstance(root, str)
                        and Path(root).is_absolute()), None)
        if project:
            clean["project_path"] = project

    if hook == "SessionStart":
        kind, summary = EventType.SESSION_IDLE, "Antigravity session ready"
    elif hook in {"PreInvocation", "PreToolUse", "PostToolUse"}:
        tool = payload.get("toolCall")
        name = tool.get("name") if isinstance(tool, Mapping) else None
        if hook == "PreToolUse" and name in ("ask_question", "ask_permission"):
            kind = EventType.USER_ACTION_REQUIRED
            summary = "Antigravity needs input in the original client"
        else:
            # A recoverable tool error does not mean the whole turn failed.
            kind, summary = EventType.RUN_STARTED, "Antigravity is working"
    elif hook == "Stop":
        reason = payload.get("terminationReason")
        error = payload.get("error")
        if reason in ("ERROR", "MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS",
                      "MAX_TOKEN_BUDGET_EXCEEDED", "error", "max_steps_exceeded") or (
            isinstance(error, str) and error.strip()
        ):
            kind, summary = EventType.RUN_FAILED, "Antigravity stopped with an error or step limit"
        elif payload.get("fullyIdle") is False:
            kind, summary = EventType.RUN_STARTED, "Antigravity background tasks are still running"
        elif payload.get("fullyIdle") is True:
            if reason in ("NO_TOOL_CALL", "model_stop"):
                kind, summary = EventType.RUN_COMPLETED, _final_reply(payload, clean["session_id"])
            else:
                kind, summary = EventType.SESSION_IDLE, "Antigravity stopped"
        else:
            # Missing/invalid completion evidence must not announce success.
            return []
    else:
        return []
    return [make_event("antigravity", clean, kind, summary=summary)]
