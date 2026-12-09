from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Mapping


class EventType(StrEnum):
    RUN_STARTED = "run_started"
    USER_ACTION_REQUIRED = "user_action_required"
    RUN_COMPLETED = "run_completed"
    RUN_PROGRESS = "run_progress"
    RUN_WAITING = "run_waiting"
    REPLY_RECEIVED = "reply_received"
    RUN_FAILED = "run_failed"
    SESSION_IDLE = "session_idle"


# These events carry a full assistant reply, rather than a short status label.
REPLY_EVENTS = frozenset({
    EventType.RUN_COMPLETED,
    EventType.RUN_PROGRESS,
    EventType.RUN_WAITING,
    EventType.REPLY_RECEIVED,
})


class MonitorState(StrEnum):
    IDLE = "idle"
    WORKING = "working"
    NEEDS_ACTION = "needs_action"
    ERROR = "error"


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class AgentEvent:
    provider: str
    session_id: str
    event_type: EventType
    occurred_at: str = field(default_factory=utc_now_iso)
    turn_id: str | None = None
    project: str | None = None
    summary: str | None = None
    confidence: Confidence = Confidence.HIGH
    request_id: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.provider.strip():
            raise ValueError("provider must not be empty")
        if not self.session_id.strip():
            raise ValueError("session_id must not be empty")

    @property
    def session_key(self) -> str:
        return f"{self.provider}:{self.session_id}"

    @property
    def dedupe_key(self) -> str:
        if self.request_id:
            identity = self.request_id
        elif self.event_type is EventType.RUN_STARTED or self.event_type in REPLY_EVENTS:
            # A session can legitimately resume within the same turn after a
            # permission decision, and a blocking Stop hook can cause more than
            # one completion attempt. A turn id alone is not unique for either.
            identity = f"{self.turn_id or '-'}:{self.occurred_at}"
        else:
            identity = self.turn_id or self.occurred_at
        return f"{self.session_key}:{identity}:{self.event_type.value}"

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["event_type"] = self.event_type.value
        result["confidence"] = self.confidence.value
        result["metadata"] = dict(self.metadata)
        return result

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "AgentEvent":
        return cls(
            provider=str(value["provider"]),
            session_id=str(value["session_id"]),
            event_type=EventType(str(value["event_type"])),
            occurred_at=str(value.get("occurred_at") or utc_now_iso()),
            turn_id=_optional_string(value.get("turn_id")),
            project=_optional_string(value.get("project")),
            summary=_optional_string(value.get("summary")),
            confidence=Confidence(str(value.get("confidence", Confidence.HIGH.value))),
            request_id=_optional_string(value.get("request_id")),
            metadata=dict(value.get("metadata") or {}),
        )


def _optional_string(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
