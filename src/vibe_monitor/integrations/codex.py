from __future__ import annotations

from collections.abc import Mapping
import json
from typing import Any

from vibe_monitor.model import AgentEvent, Confidence, EventType

from .common import (
    Payload,
    action_summary,
    explicit_process_failure,
    first_text,
    make_event,
    nested,
    resolve_request_id,
)


PROVIDER = "codex"

_APP_SERVER_ACTION_METHODS = {
    "item/commandExecution/requestApproval",
    "item/fileChange/requestApproval",
    "item/tool/requestUserInput",
    "item/permissions/requestApproval",
    "mcpServer/elicitation/request",
}


def normalize(payload: Payload) -> list[AgentEvent]:
    """Normalize Codex lifecycle hooks and documented structured event fallbacks."""

    if not isinstance(payload, Mapping):
        return []

    hook_name = first_text(payload.get("hook_event_name"))
    tool_name = first_text(payload.get("tool_name"))
    if hook_name == "UserPromptSubmit":
        return [make_event(PROVIDER, payload, EventType.RUN_STARTED, summary="Codex is working")]

    if hook_name == "PermissionRequest":
        return [
            make_event(
                PROVIDER,
                payload,
                EventType.USER_ACTION_REQUIRED,
                summary=action_summary(payload, "Codex needs approval"),
                request_id=resolve_request_id(payload, fingerprint_when_missing=True),
            )
        ]

    if hook_name == "Stop":
        return [
            make_event(
                PROVIDER,
                payload,
                EventType.RUN_COMPLETED,
                summary=first_text(payload.get("last_assistant_message"), "Codex turn completed"),
            )
        ]

    if hook_name == "SessionStart":
        return [make_event(PROVIDER, payload, EventType.SESSION_IDLE, summary="Codex session ready")]

    if hook_name in {"Interrupt", "SessionEnd"}:
        return [make_event(PROVIDER, payload, EventType.SESSION_IDLE, summary="Codex session idle")]

    if hook_name == "PreToolUse" and tool_name == "request_user_input":
        return [make_event(
            PROVIDER, payload, EventType.USER_ACTION_REQUIRED,
            summary="Codex needs your answer",
            request_id=resolve_request_id(payload, fingerprint_when_missing=True),
            metadata={"interactive_tool": True},
        )]

    if hook_name == "PostToolUse" and tool_name == "request_user_input_async":
        response = payload.get("tool_response")
        if isinstance(response, str):
            try:
                response = json.loads(response)
            except json.JSONDecodeError:
                response = None
        if isinstance(response, Mapping) and response.get("accepted") is True:
            # The native async tool acknowledges displaying the question. It
            # does not wait for an answer; this hook must not call that a resume.
            return [make_event(
                PROVIDER, payload, EventType.USER_ACTION_REQUIRED,
                summary="Codex has asked a question; answer on the computer",
                request_id=resolve_request_id(payload, fingerprint_when_missing=True),
                metadata={"interactive_tool": True},
            )]

    # A failed individual tool is not a failed run. This also moves a session back
    # to working after the user answered a permission prompt and execution resumed.
    if hook_name in {"PreToolUse", "PostToolUse"}:
        return [
            make_event(
                PROVIDER,
                payload,
                EventType.RUN_STARTED,
                summary="Codex is working",
                request_id=resolve_request_id(payload, fingerprint_when_missing=True),
            )
        ]

    method = first_text(payload.get("method"))
    event_type = first_text(payload.get("type"))

    if method == "turn/started" or event_type in {"turn.started", "turn/started"}:
        return [make_event(PROVIDER, payload, EventType.RUN_STARTED, summary="Codex is working")]

    if method in _APP_SERVER_ACTION_METHODS or event_type in {
        "approval-requested",
        "item.commandExecution.requestApproval",
        "item.fileChange.requestApproval",
        "item.permissions.requestApproval",
    }:
        return [
            make_event(
                PROVIDER,
                payload,
                EventType.USER_ACTION_REQUIRED,
                summary=action_summary(payload, "Codex needs input"),
                request_id=resolve_request_id(payload, fingerprint_when_missing=True),
                metadata={"interface": "app-server"},
            )
        ]

    if event_type == "agent-turn-complete":
        return [
            make_event(
                PROVIDER,
                payload,
                EventType.RUN_COMPLETED,
                summary=first_text(payload.get("last-assistant-message"), "Codex turn completed"),
                metadata={"interface": "notify"},
            )
        ]

    if method == "turn/completed" or event_type in {"turn.completed", "turn/completed"}:
        status = first_text(
            nested(payload, "params", "turn", "status"),
            nested(payload, "turn", "status"),
            payload.get("status"),
        )
        if status == "failed":
            return [
                make_event(
                    PROVIDER,
                    payload,
                    EventType.RUN_FAILED,
                    summary=_codex_error_summary(payload),
                    metadata={"interface": "app-server", "turn_status": status},
                )
            ]
        if status == "interrupted":
            return [
                make_event(
                    PROVIDER,
                    payload,
                    EventType.SESSION_IDLE,
                    summary="Codex turn interrupted",
                    metadata={"interface": "app-server", "turn_status": status},
                )
            ]
        return [
            make_event(
                PROVIDER,
                payload,
                EventType.RUN_COMPLETED,
                summary="Codex turn completed",
                metadata={"interface": "app-server", "turn_status": status or "completed"},
            )
        ]

    if event_type in {"turn.failed", "turn/failed"} or method == "error" or event_type == "error":
        return [
            make_event(
                PROVIDER,
                payload,
                EventType.RUN_FAILED,
                summary=_codex_error_summary(payload),
                metadata={"interface": "structured-stream"},
            )
        ]

    if explicit_process_failure(payload):
        return [
            make_event(
                PROVIDER,
                payload,
                EventType.RUN_FAILED,
                summary=first_text(payload.get("stderr"), "Codex process failed"),
                confidence=Confidence.MEDIUM,
                metadata={"interface": "process-envelope"},
            )
        ]

    return []


def _codex_error_summary(payload: Mapping[str, Any]) -> str:
    return (
        first_text(
            nested(payload, "params", "turn", "error", "message"),
            nested(payload, "turn", "error", "message"),
            nested(payload, "params", "error", "message"),
            nested(payload, "error", "message"),
            payload.get("message"),
        )
        or "Codex turn failed"
    )
