from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from vibe_monitor.model import AgentEvent, EventType

from .common import Payload, first_text, make_event, resolve_request_id


PROVIDER = "hermes"
LOGGER = logging.getLogger(__name__)


def normalize(payload: Payload) -> list[AgentEvent]:
    """Normalize Hermes Agent's observer-grade shell hook payloads."""

    if not isinstance(payload, Mapping):
        return []

    hook_name = first_text(payload.get("hook_event_name"))
    event_payload, extra = _event_payload(payload)
    if hook_name in {
        "pre_llm_call",
        "post_llm_call",
        "pre_approval_request",
        "post_approval_response",
        "on_session_end",
    } and not event_payload.get("session_id"):
        # ``hermes hooks doctor`` intentionally invokes commands with an empty
        # payload. Real observer events carry a session, turn, or session key;
        # ignoring malformed probes prevents a synthetic unknown-* session.
        return []

    if hook_name == "pre_llm_call":
        return [
            make_event(
                PROVIDER,
                event_payload,
                EventType.RUN_STARTED,
                summary="Hermes is working",
            )
        ]

    if hook_name == "pre_approval_request":
        return [
            make_event(
                PROVIDER,
                event_payload,
                EventType.USER_ACTION_REQUIRED,
                summary="Hermes needs approval",
                request_id=resolve_request_id(
                    event_payload, fingerprint_when_missing=True
                ),
            )
        ]

    if hook_name == "post_approval_response":
        return [
            make_event(
                PROVIDER,
                event_payload,
                EventType.RUN_STARTED,
                summary="Hermes resumed work",
                request_id=resolve_request_id(
                    event_payload, fingerprint_when_missing=True
                ),
            )
        ]

    if hook_name == "post_llm_call":
        response = extra.get("assistant_response")
        summary = response.strip() if isinstance(response, str) else ""
        if not summary:
            LOGGER.warning(
                "Hermes completion has no final assistant text; sending status only"
            )
        return [
            make_event(
                PROVIDER,
                event_payload,
                EventType.RUN_COMPLETED,
                summary=summary or "Hermes turn completed",
            )
        ]

    if hook_name == "on_session_end":
        completed = extra.get("completed")
        interrupted = extra.get("interrupted")
        if completed is True:
            # Successful turns already emitted post_llm_call immediately before this.
            return []
        if interrupted is True:
            return [
                make_event(
                    PROVIDER,
                    event_payload,
                    EventType.SESSION_IDLE,
                    summary="Hermes turn interrupted",
                )
            ]
        if completed is False:
            return [
                make_event(
                    PROVIDER,
                    event_payload,
                    EventType.RUN_FAILED,
                    summary="Hermes turn ended without a response",
                )
            ]

    return []


def _event_payload(payload: Payload) -> tuple[dict[str, Any], Mapping[str, Any]]:
    """Keep correlation separate from the final response and other private input."""

    raw_extra = payload.get("extra")
    extra: Mapping[str, Any] = raw_extra if isinstance(raw_extra, Mapping) else {}
    turn_id = first_text(payload.get("turn_id"), extra.get("turn_id"))
    actual_session_id = first_text(
        payload.get("session_id"),
        extra.get("session_id"),
        extra.get("session_key"),
    )
    safe: dict[str, Any] = {
        "hook_event_name": payload.get("hook_event_name"),
        # Approval hooks expose session_key rather than session_id. Using the
        # observer turn ID for all turn events keeps yellow/resume/completion
        # correlated across CLI, TUI, ACP, and gateway surfaces.
        "session_id": turn_id or actual_session_id,
        "turn_id": turn_id,
        "cwd": payload.get("cwd"),
        "request_id": first_text(
            payload.get("request_id"),
            extra.get("tool_call_id"),
            extra.get("approval_id"),
        ),
    }
    return safe, extra
