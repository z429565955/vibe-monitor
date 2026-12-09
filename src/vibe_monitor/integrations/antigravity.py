from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from vibe_monitor.model import AgentEvent, EventType

from .common import Payload, make_event


def normalize(payload: Payload) -> list[AgentEvent]:
    """Observe official Antigravity hooks without retaining conversation content."""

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
                kind, summary = EventType.RUN_COMPLETED, "Antigravity turn ended"
            else:
                kind, summary = EventType.SESSION_IDLE, "Antigravity stopped"
        else:
            # Missing/invalid completion evidence must not announce success.
            return []
    else:
        return []
    return [make_event("antigravity", clean, kind, summary=summary)]
