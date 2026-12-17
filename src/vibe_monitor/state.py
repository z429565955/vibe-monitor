from __future__ import annotations

from collections import OrderedDict
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from typing import Any, Mapping

from . import agy_process
from .model import AgentEvent, EventType, MonitorState, REPLY_EVENTS


STATE_PRIORITY = {
    MonitorState.IDLE: 0,
    MonitorState.WORKING: 1,
    MonitorState.NEEDS_ACTION: 2,
    MonitorState.ERROR: 3,
}

EVENT_TO_STATE = {
    EventType.RUN_STARTED: MonitorState.WORKING,
    EventType.USER_ACTION_REQUIRED: MonitorState.NEEDS_ACTION,
    EventType.RUN_COMPLETED: MonitorState.IDLE,
    EventType.RUN_PROGRESS: MonitorState.WORKING,
    EventType.RUN_WAITING: MonitorState.IDLE,
    EventType.REPLY_RECEIVED: MonitorState.IDLE,
    EventType.RUN_FAILED: MonitorState.ERROR,
    EventType.SESSION_IDLE: MonitorState.IDLE,
}


@dataclass(slots=True)
class SessionSnapshot:
    key: str
    provider: str
    session_id: str
    state: MonitorState
    updated_at: str
    project: str | None = None
    turn_id: str | None = None
    summary: str | None = None
    last_event: EventType = EventType.SESSION_IDLE
    agy_owner: tuple[int, int] | None = None

    def to_dict(self, *, for_storage: bool = False) -> dict[str, Any]:
        value = asdict(self)
        if not for_storage or self.agy_owner is None:
            value.pop("agy_owner")
        value["state"] = self.state.value
        value["last_event"] = self.last_event.value
        return value


@dataclass(frozen=True, slots=True)
class ApplyResult:
    accepted: bool
    state_changed: bool
    previous_state: MonitorState | None
    current_state: MonitorState
    notification_required: bool
    rejection_reason: str | None = None
    owner_changed: bool = False


class StateEngine:
    """In-memory session state with bounded event deduplication."""

    def __init__(self, *, dedupe_capacity: int = 4096, session_capacity: int = 256) -> None:
        if dedupe_capacity <= 0 or session_capacity <= 0:
            raise ValueError("state capacities must be positive")
        self._sessions: dict[str, SessionSnapshot] = {}
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._dedupe_capacity = dedupe_capacity
        self._session_capacity = session_capacity

    def apply(self, event: AgentEvent, *, agy_owner: object = None) -> ApplyResult:
        target_state = EVENT_TO_STATE[event.event_type]
        existing = self._sessions.get(event.session_key)
        previous_state = existing.state if existing else None

        if existing and _is_older(event.occurred_at, existing.updated_at):
            return ApplyResult(
                accepted=False,
                state_changed=False,
                previous_state=previous_state,
                current_state=previous_state,
                notification_required=False,
                rejection_reason="older_event",
            )

        # A generic SessionEnd/idle hook describes process lifecycle, not
        # recovery from a failed run. Keep errors visible until the same
        # session starts again or the user explicitly acknowledges them.
        if (
            existing is not None
            and existing.last_event is EventType.RUN_FAILED
            and event.event_type is EventType.SESSION_IDLE
        ):
            return ApplyResult(
                accepted=False,
                state_changed=False,
                previous_state=previous_state,
                current_state=previous_state,
                notification_required=False,
                rejection_reason="sticky_error",
            )

        if event.dedupe_key in self._seen:
            return ApplyResult(
                accepted=False,
                state_changed=False,
                previous_state=previous_state,
                current_state=previous_state or MonitorState.IDLE,
                notification_required=False,
                rejection_reason="duplicate_event",
            )

        self._remember(event.dedupe_key)
        # A resumed conversation may have a different owner. A newer event
        # with unknown ancestry must also detach the previous process.
        owner = agy_process.session_owner(event.provider, target_state, agy_owner)
        self._sessions[event.session_key] = SessionSnapshot(
            key=event.session_key,
            provider=event.provider,
            session_id=event.session_id,
            state=target_state,
            updated_at=event.occurred_at,
            project=event.project or (existing.project if existing else None),
            turn_id=event.turn_id or (existing.turn_id if existing else None),
            summary=event.summary,
            last_event=event.event_type,
            agy_owner=owner,
        )
        self._enforce_session_capacity()

        should_notify = event.event_type in REPLY_EVENTS or event.event_type in {
            EventType.USER_ACTION_REQUIRED,
            EventType.RUN_FAILED,
        }
        return ApplyResult(
            accepted=True,
            state_changed=previous_state != target_state,
            previous_state=previous_state,
            current_state=target_state,
            notification_required=should_notify,
            owner_changed=existing is not None and existing.agy_owner != owner,
        )

    def idle_exited_agy(self) -> tuple[SessionSnapshot, ...]:
        exited = tuple(
            session for session in self._sessions.values()
            if session.agy_owner is not None and agy_process.has_exited(session.agy_owner)
        )
        for session in exited:
            # Keep the last hook timestamp so a delayed native Stop still wins.
            self._sessions[session.key] = replace(
                session, state=MonitorState.IDLE, last_event=EventType.SESSION_IDLE,
                summary=None, agy_owner=None,
            )
        return exited

    def clear_errors(self) -> tuple[str, ...]:
        """Acknowledge and remove sticky failed sessions."""

        keys = tuple(
            key
            for key, session in self._sessions.items()
            if session.state is MonitorState.ERROR
        )
        for key in keys:
            self._sessions.pop(key, None)
        return keys

    def aggregate_state(self) -> MonitorState:
        if not self._sessions:
            return MonitorState.IDLE
        return max(
            (session.state for session in self._sessions.values()),
            key=STATE_PRIORITY.__getitem__,
        )

    def snapshot(self, *, for_storage: bool = False) -> dict[str, Any]:
        sessions = sorted(
            (session.to_dict(for_storage=for_storage) for session in self._sessions.values()),
            key=lambda value: (STATE_PRIORITY[MonitorState(value["state"])], value["updated_at"]),
            reverse=True,
        )
        counts = {state.value: 0 for state in MonitorState}
        for session in self._sessions.values():
            counts[session.state.value] += 1
        return {
            "aggregate_state": self.aggregate_state().value,
            "counts": counts,
            "sessions": sessions,
        }

    def restore(self, snapshot: Mapping[str, Any]) -> int:
        """Restore validated sessions without emitting notifications."""

        raw_sessions = snapshot.get("sessions")
        if not isinstance(raw_sessions, list):
            return 0
        restored = 0
        for raw in raw_sessions:
            if not isinstance(raw, Mapping):
                continue
            try:
                provider = str(raw["provider"]).strip()
                session_id = str(raw["session_id"]).strip()
                state = MonitorState(str(raw["state"]))
                updated_at = str(raw["updated_at"])
                last_event = EventType(str(raw.get("last_event", EventType.SESSION_IDLE.value)))
                if not provider or not session_id:
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            key = f"{provider}:{session_id}"
            self._sessions[key] = SessionSnapshot(
                key=key,
                provider=provider,
                session_id=session_id,
                state=state,
                updated_at=updated_at,
                project=_optional_snapshot_text(raw.get("project")),
                turn_id=_optional_snapshot_text(raw.get("turn_id")),
                summary=_optional_snapshot_text(raw.get("summary")),
                last_event=last_event,
                agy_owner=agy_process.session_owner(provider, state, raw.get("agy_owner")),
            )
            restored += 1
        self._enforce_session_capacity()
        return restored

    def _remember(self, key: str) -> None:
        self._seen[key] = None
        self._seen.move_to_end(key)
        while len(self._seen) > self._dedupe_capacity:
            self._seen.popitem(last=False)

    def _enforce_session_capacity(self) -> None:
        while len(self._sessions) > self._session_capacity:
            idle = [
                session
                for session in self._sessions.values()
                if session.state is MonitorState.IDLE
            ]
            candidates = idle or list(self._sessions.values())
            victim = min(candidates, key=lambda session: _timestamp_sort_key(session.updated_at))
            self._sessions.pop(victim.key, None)


def _parse_timestamp(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _is_older(candidate: str, current: str) -> bool:
    candidate_time = _parse_timestamp(candidate)
    current_time = _parse_timestamp(current)
    if candidate_time is None or current_time is None:
        return False
    try:
        return candidate_time < current_time
    except TypeError:
        # A provider mixed timezone-aware and naive timestamps. Preserve arrival
        # order rather than guessing a timezone.
        return False


def _timestamp_sort_key(value: str) -> tuple[int, str]:
    parsed = _parse_timestamp(value)
    if parsed is None:
        return (0, value)
    return (1, parsed.isoformat())


def _optional_snapshot_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
