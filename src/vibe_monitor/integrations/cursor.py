from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from vibe_monitor.model import AgentEvent, EventType

from .common import Payload, first_text, make_event, resolve_request_id


PROVIDER = "cursor"

_WORKING_HOOKS = {
    "preToolUse",
    "postToolUse",
    "postToolUseFailure",
    "beforeShellExecution",
    "afterShellExecution",
    "beforeMCPExecution",
    "afterMCPExecution",
    "afterFileEdit",
}


def normalize(payload: Payload) -> list[AgentEvent]:
    """Normalize documented Cursor Agent hooks without retaining prompts or tools."""

    if not isinstance(payload, Mapping):
        return []
    event_payload = _with_workspace_project(payload)
    hook_name = first_text(event_payload.get("hook_event_name"))

    if hook_name == "beforeSubmitPrompt":
        return [
            make_event(
                PROVIDER,
                event_payload,
                EventType.RUN_STARTED,
                summary="Cursor is working",
            )
        ]

    if hook_name in _WORKING_HOOKS:
        return [
            make_event(
                PROVIDER,
                event_payload,
                EventType.RUN_STARTED,
                summary="Cursor is working",
                request_id=resolve_request_id(
                    event_payload,
                    fingerprint_when_missing=True,
                ),
                metadata={
                    "recoverable_tool_event": hook_name == "postToolUseFailure",
                },
            )
        ]

    if hook_name == "afterAgentResponse":
        return [
            make_event(
                PROVIDER,
                event_payload,
                EventType.RUN_COMPLETED,
                summary=first_text(
                    event_payload.get("text"),
                    "Cursor turn completed",
                ),
            )
        ]

    if hook_name == "stop":
        status = first_text(event_payload.get("status"))
        if status == "error":
            return [
                make_event(
                    PROVIDER,
                    event_payload,
                    EventType.RUN_FAILED,
                    summary="Cursor agent stopped with an error",
                    metadata={"turn_status": status},
                )
            ]
        if status == "aborted":
            return [
                make_event(
                    PROVIDER,
                    event_payload,
                    EventType.SESSION_IDLE,
                    summary="Cursor turn aborted",
                    metadata={"turn_status": status},
                )
            ]
        # afterAgentResponse carries the final assistant text and is the
        # authoritative successful completion. Emitting a second generic
        # completion here would cancel the delayed summary notification.
        return []

    if hook_name == "sessionStart":
        return [
            make_event(
                PROVIDER,
                event_payload,
                EventType.SESSION_IDLE,
                summary="Cursor session ready",
            )
        ]

    if hook_name == "sessionEnd":
        reason = first_text(event_payload.get("reason"))
        if reason == "error":
            return [
                make_event(
                    PROVIDER,
                    event_payload,
                    EventType.RUN_FAILED,
                    summary=first_text(
                        event_payload.get("error_message"),
                        "Cursor session failed",
                    ),
                    metadata={"session_end_reason": reason},
                )
            ]
        return [
            make_event(
                PROVIDER,
                event_payload,
                EventType.SESSION_IDLE,
                summary="Cursor session ended",
                metadata={"session_end_reason": reason or "unknown"},
            )
        ]

    return []


def _with_workspace_project(payload: Payload) -> Mapping[str, Any]:
    """Use the first Cursor workspace root without retaining the whole list."""

    if first_text(
        payload.get("cwd"),
        payload.get("project"),
        payload.get("project_path"),
    ):
        return payload
    roots = payload.get("workspace_roots")
    if not isinstance(roots, Sequence) or isinstance(
        roots,
        (str, bytes, bytearray),
    ):
        return payload
    project = next((first_text(root) for root in roots if first_text(root)), None)
    if project is None:
        return payload
    enriched = dict(payload)
    enriched["project_path"] = project
    return enriched
