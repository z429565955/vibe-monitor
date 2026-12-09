from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from vibe_monitor.model import AgentEvent, Confidence, EventType, REPLY_EVENTS


Payload = Mapping[str, Any]


def optional_text(value: Any) -> str | None:
    """Return a useful string without accepting container reprs as identifiers."""

    if value is None or isinstance(value, (Mapping, Sequence)) and not isinstance(
        value, (str, bytes, bytearray)
    ):
        return None
    text = str(value).strip()
    return text or None


def first_text(*values: Any) -> str | None:
    for value in values:
        text = optional_text(value)
        if text is not None:
            return text
    return None


def nested(payload: Mapping[str, Any], *path: str) -> Any:
    current: Any = payload
    for part in path:
        if not isinstance(current, Mapping):
            return None
        current = current.get(part)
    return current


def source_event(payload: Payload) -> str | None:
    return first_text(
        payload.get("hook_event_name"),
        payload.get("agent_action_name"),
        payload.get("method"),
        payload.get("type"),
        payload.get("event"),
    )


def resolve_session_id(payload: Payload, provider: str) -> tuple[str, bool]:
    """Resolve common session/thread spellings and never return an empty ID."""

    value = first_text(
        payload.get("session_id"),
        payload.get("sessionId"),
        payload.get("conversation_id"),
        payload.get("conversationId"),
        payload.get("thread_id"),
        payload.get("threadId"),
        payload.get("trajectory_id"),
        nested(payload, "params", "sessionId"),
        nested(payload, "params", "session_id"),
        nested(payload, "params", "threadId"),
        nested(payload, "params", "thread_id"),
        nested(payload, "turn", "threadId"),
        nested(payload, "turn", "thread_id"),
        nested(payload, "result", "sessionId"),
        nested(payload, "result", "session_id"),
        nested(payload, "_meta", "sessionId"),
        nested(payload, "_meta", "session_id"),
    )
    if value:
        return value, False

    transcript_path = first_text(payload.get("transcript_path"))
    if transcript_path:
        filename = re.split(r"[\\/]", transcript_path)[-1]
        transcript_id = re.sub(r"\.(jsonl?|log)$", "", filename, flags=re.IGNORECASE)
        if transcript_id:
            return transcript_id, True

    # Keep malformed hook input usable while making collisions unlikely when cwd exists.
    seed = first_text(payload.get("cwd"), payload.get("project"), provider) or provider
    digest = hashlib.sha256(seed.encode("utf-8", errors="replace")).hexdigest()[:12]
    return f"unknown-{digest}", True


def resolve_turn_id(payload: Payload) -> str | None:
    return first_text(
        payload.get("turn_id"),
        payload.get("turnId"),
        payload.get("generation_id"),
        payload.get("generationId"),
        payload.get("execution_id"),
        nested(payload, "params", "turnId"),
        nested(payload, "params", "turn_id"),
        nested(payload, "params", "turn", "id"),
        nested(payload, "turn", "id"),
    )


def resolve_project(payload: Payload) -> str | None:
    return first_text(
        payload.get("cwd"),
        payload.get("project"),
        payload.get("project_path"),
        nested(payload, "tool_info", "cwd"),
        nested(payload, "params", "cwd"),
    )


def resolve_request_id(payload: Payload, *, fingerprint_when_missing: bool = False) -> str | None:
    request_id = first_text(
        payload.get("request_id"),
        payload.get("requestId"),
        payload.get("tool_use_id"),
        payload.get("toolCallId"),
        payload.get("itemId"),
        nested(payload, "params", "requestId"),
        nested(payload, "params", "itemId"),
        nested(payload, "params", "toolCall", "toolCallId"),
        payload.get("id"),
    )
    if request_id or not fingerprint_when_missing:
        return request_id
    return f"hook-{payload_fingerprint(payload)}"


def payload_fingerprint(payload: Payload) -> str:
    try:
        serialized = json.dumps(
            dict(payload),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            default=str,
        )
    except (TypeError, ValueError):
        serialized = repr(sorted((str(key), repr(value)) for key, value in payload.items()))
    return hashlib.sha256(serialized.encode("utf-8", errors="replace")).hexdigest()[:16]


def clipped_summary(value: Any, *, limit: int = 500) -> str | None:
    text = optional_text(value)
    if text is None:
        return None
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def action_summary(payload: Payload, default: str) -> str:
    return (
        clipped_summary(
            first_text(
                payload.get("title"),
                payload.get("message"),
                nested(payload, "tool_input", "description"),
                nested(payload, "params", "reason"),
                nested(payload, "params", "message"),
            )
        )
        or default
    )


def make_event(
    provider: str,
    payload: Payload,
    event_type: EventType,
    *,
    summary: str | None = None,
    confidence: Confidence = Confidence.HIGH,
    request_id: str | None = None,
    session_id: str | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> AgentEvent:
    resolved_session_id, inferred = resolve_session_id(payload, provider)
    session_id = optional_text(session_id) or resolved_session_id
    event_name = source_event(payload)

    details: dict[str, Any] = {}
    if event_name:
        details["source_event"] = event_name
    if inferred and session_id == resolved_session_id:
        details["session_id_inferred"] = True

    for key in (
        "tool_name",
        "notification_type",
        "error",
        "error_details",
        "status",
        "status_detail",
        "permission_mode",
        "reason",
    ):
        value = payload.get(key)
        if value is not None and not isinstance(value, (Mapping, list, tuple)):
            details[key] = value
    if metadata:
        details.update(metadata)

    kwargs: dict[str, Any] = {
        "provider": provider,
        "session_id": session_id,
        "event_type": event_type,
        "turn_id": resolve_turn_id(payload),
        "project": resolve_project(payload),
        # Reply hooks carry both final answers and progress reports. Keep the
        # text intact so notification channels can choose a lossless delivery
        # format (for example, a Markdown attachment). Attention and failure
        # summaries remain bounded because they are status labels rather than
        # final deliverables.
        "summary": (
            optional_text(summary)
            if event_type in REPLY_EVENTS
            else clipped_summary(summary)
        ),
        "confidence": confidence,
        "request_id": request_id,
        "metadata": details,
    }
    occurred_at = first_text(
        payload.get("updated_at"),
        payload.get("occurred_at"),
        payload.get("timestamp"),
        payload.get("created_at"),
    )
    if occurred_at:
        kwargs["occurred_at"] = occurred_at
    return AgentEvent(**kwargs)


def explicit_process_failure(payload: Payload) -> bool:
    """Recognize an adapter envelope, never a nested tool's exit code."""

    value = payload.get("process_exit_code")
    if isinstance(value, bool) or value is None:
        return False
    try:
        return int(value) != 0
    except (TypeError, ValueError):
        return False
