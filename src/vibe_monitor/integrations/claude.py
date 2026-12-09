from __future__ import annotations

from collections.abc import Mapping

from vibe_monitor.model import AgentEvent, Confidence, EventType

from .common import (
    Payload,
    action_summary,
    explicit_process_failure,
    first_text,
    make_event,
    resolve_request_id,
)


PROVIDER = "claude"

_DIALOG_ACTION_NOTIFICATIONS = {
    "permission_prompt",
    "elicitation_dialog",
}
_RESUME_NOTIFICATIONS = {"elicitation_complete", "elicitation_response"}
_INTERACTIVE_TOOL_SUMMARIES = {
    "AskUserQuestion": "Claude needs your answer",
    "ExitPlanMode": "Claude needs plan approval",
}


def normalize(payload: Payload) -> list[AgentEvent]:
    """Normalize Claude Code command-hook stdin objects."""

    if not isinstance(payload, Mapping):
        return []
    if (
        payload.get("_vibe_monitor_managed_by_hermes") is True
        or payload.get("_vibe_monitor_unsupported_host") is True
    ):
        return []

    hook_name = first_text(payload.get("hook_event_name"))

    if hook_name in {"UserPromptSubmit", "MessageDisplay"}:
        return [make_event(PROVIDER, payload, EventType.RUN_STARTED, summary="Claude is working")]

    if hook_name in {"PermissionRequest", "Elicitation"}:
        return [
            make_event(
                PROVIDER,
                payload,
                EventType.USER_ACTION_REQUIRED,
                summary=action_summary(payload, "Claude needs input"),
                request_id=_claude_request_id(payload),
            )
        ]

    if hook_name == "PreToolUse":
        tool_name = first_text(payload.get("tool_name"))
        if tool_name in _INTERACTIVE_TOOL_SUMMARIES:
            return [
                make_event(
                    PROVIDER,
                    payload,
                    EventType.USER_ACTION_REQUIRED,
                    summary=_INTERACTIVE_TOOL_SUMMARIES[tool_name],
                    request_id=resolve_request_id(
                        payload, fingerprint_when_missing=True
                    ),
                    metadata={"interactive_tool": True},
                )
            ]

    if hook_name == "ElicitationResult":
        # This official hook runs after the user answers an MCP elicitation and
        # before Claude sends that answer back to the server. The agentic turn
        # is active again regardless of whether the action was accept, decline,
        # or cancel.
        return [
            make_event(
                PROVIDER,
                payload,
                EventType.RUN_STARTED,
                summary="Claude resumed after MCP input",
                request_id=_claude_request_id(payload),
                metadata={
                    "elicitation_result": True,
                    "elicitation_action": first_text(payload.get("action")),
                    "mcp_server_name": first_text(payload.get("mcp_server_name")),
                },
            )
        ]

    if hook_name == "Stop":
        return [
            make_event(
                PROVIDER,
                payload,
                _stop_event_type(payload),
                summary=first_text(payload.get("last_assistant_message"), "Claude replied"),
            )
        ]

    if hook_name == "StopFailure":
        return [
            make_event(
                PROVIDER,
                payload,
                EventType.RUN_FAILED,
                summary=first_text(
                    payload.get("last_assistant_message"),
                    payload.get("error_details"),
                    payload.get("error"),
                    "Claude API request failed",
                ),
            )
        ]

    if hook_name == "Notification":
        notification_type = first_text(payload.get("notification_type"))
        if notification_type == "agent_needs_input":
            return [
                make_event(
                    PROVIDER,
                    payload,
                    EventType.USER_ACTION_REQUIRED,
                    summary=first_text(
                        payload.get("message"),
                        payload.get("title"),
                        "Claude background agent needs input",
                    ),
                    request_id=_claude_request_id(payload),
                    metadata={"background_agent_attention": True},
                )
            ]
        if notification_type in _DIALOG_ACTION_NOTIFICATIONS:
            return [
                make_event(
                    PROVIDER,
                    payload,
                    EventType.USER_ACTION_REQUIRED,
                    summary=action_summary(payload, "Claude needs input"),
                    request_id=_claude_request_id(payload),
                )
            ]
        if notification_type == "idle_prompt":
            return [
                make_event(
                    PROVIDER,
                    payload,
                    EventType.RUN_COMPLETED,
                    summary=action_summary(payload, "Claude is waiting for the next prompt"),
                )
            ]
        if notification_type == "agent_completed":
            # The documented notification merges background success and failure.
            # Only treat an explicit structured failure as red; never parse prose.
            explicit_status = first_text(payload.get("status"))
            explicit_failure = explicit_status in {"failed", "error"} or payload.get("success") is False
            return [
                make_event(
                    PROVIDER,
                    payload,
                    EventType.RUN_FAILED if explicit_failure else EventType.RUN_COMPLETED,
                    summary=action_summary(payload, "Claude background agent finished"),
                    confidence=Confidence.HIGH if explicit_failure else Confidence.MEDIUM,
                    metadata={"ambiguous_background_completion": not explicit_failure},
                )
            ]
        if notification_type in _RESUME_NOTIFICATIONS:
            return [make_event(PROVIDER, payload, EventType.RUN_STARTED, summary="Claude resumed")]
        if notification_type == "auth_success":
            return [make_event(PROVIDER, payload, EventType.SESSION_IDLE, summary="Claude authenticated")]
        return []

    # These events occur inside an active turn. In particular, a failed tool call
    # is recoverable and must not become RUN_FAILED.
    if hook_name in {
        "PreToolUse",
        "PostToolUse",
        "PostToolUseFailure",
        "PostToolBatch",
        "PermissionDenied",
        "PostCompact",
    }:
        return [
            make_event(
                PROVIDER,
                payload,
                EventType.RUN_STARTED,
                summary="Claude is working",
                request_id=resolve_request_id(payload, fingerprint_when_missing=True),
            )
        ]

    if hook_name in {"SessionStart", "SessionEnd"}:
        return [make_event(PROVIDER, payload, EventType.SESSION_IDLE, summary="Claude session idle")]

    if explicit_process_failure(payload):
        return [
            make_event(
                PROVIDER,
                payload,
                EventType.RUN_FAILED,
                summary=first_text(payload.get("stderr"), "Claude process failed"),
                confidence=Confidence.MEDIUM,
                metadata={"interface": "process-envelope"},
            )
        ]

    return []


def _stop_event_type(payload: Payload) -> EventType:
    # Stop means the foreground reply ended. Claude supplies in-flight tasks
    # and scheduled wakeups separately; neither their commands nor prompts
    # belong in our event metadata or persisted state.
    tasks = payload.get("background_tasks")
    crons = payload.get("session_crons")
    if isinstance(tasks, list) and tasks and all(isinstance(task, Mapping) for task in tasks):
        return EventType.RUN_PROGRESS
    if tasks == []:
        if isinstance(crons, list) and crons and all(isinstance(cron, Mapping) for cron in crons):
            return EventType.RUN_WAITING
        if crons == []:
            return EventType.RUN_COMPLETED
    # Missing/malformed registry data does not establish that work is finished.
    return EventType.REPLY_RECEIVED


def _claude_request_id(payload: Payload) -> str:
    """Prefer Claude's elicitation ID, otherwise use its common request identity."""

    elicitation_id = first_text(payload.get("elicitation_id"))
    if elicitation_id:
        return elicitation_id
    request_id = resolve_request_id(payload, fingerprint_when_missing=True)
    assert request_id is not None
    return request_id
