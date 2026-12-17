"""Bounded, private status diagnostics shared by local Ubuntu processes."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import time
from typing import Any

from . import __version__
from .model import AgentEvent, MonitorState
from .paths import state_dir


MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 3
_UTC8 = timezone(timedelta(hours=8))
_WARNED = False
_PROVIDERS = {"antigravity", "codex", "claude", "cursor", "hermes", "devin", "deepseek"}
_STATES = {state.value for state in MonitorState}
_SOURCE_EVENTS = {
    "SessionStart", "SessionEnd", "PreInvocation", "PreToolUse", "PostToolUse",
    "PostToolUseFailure", "Stop", "StopFailure", "PermissionRequest", "Notification",
    "UserPromptSubmit", "Elicitation", "ElicitationResult", "SubagentStart", "SubagentStop",
    "beforeSubmitPrompt", "beforeShellExecution", "afterShellExecution",
    "beforeMCPExecution", "afterMCPExecution", "stop", "agent-turn-complete",
    "turn.started", "turn.failed", "turn/completed", "error",
}
_TEXT_FIELDS = {
    "previous_state": _STATES, "current_state": _STATES, "display_state": _STATES,
    "mode": {"live", "demo", "unavailable"},
    "reason": {"older_event", "sticky_error", "duplicate_event", "ephemeral",
               "codex_memory", "unsupported_host", "managed_by_hermes"},
    "termination_reason": {"NO_TOOL_CALL", "ERROR", "MAX_INVOCATIONS",
        "MAX_FORCED_INVOCATIONS", "MAX_TOKEN_BUDGET_EXCEEDED", "USER_CANCELED",
        "TERMINAL_STEP_TYPE", "TERMINAL_CUSTOM_HOOK", "INJECTED_RESPONSE",
        "model_stop", "error", "max_steps_exceeded", "cancelled"},
}


def log_path() -> Path:
    return state_dir() / "diagnostics" / "status.log"


def snapshot_fields(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Exclude project names, account information and all conversation content."""
    state = snapshot.get("aggregate_state")
    counts = snapshot.get("counts")
    sessions = snapshot.get("sessions")
    return {
        "aggregate_state": state if isinstance(state, str) and state in _STATES else "unknown",
        "counts": {key: value for key, value in counts.items()
                   if key in _STATES and type(value) is int and value >= 0}
                  if isinstance(counts, Mapping) else {},
        "providers": sorted({session["provider"] for session in sessions
            if isinstance(session, Mapping) and session.get("state") == state
            and isinstance(session.get("provider"), str) and session["provider"] in _PROVIDERS})
            if isinstance(sessions, list) else [],
    }


def record(
    component: str, action: str, *, provider: str | None = None,
    session_id: object = None, source_event: object = None,
    event: AgentEvent | None = None, snapshot: Mapping[str, Any] | None = None,
    error: BaseException | None = None, **fields: Any,
) -> None:
    """Write allowlisted metadata only; a diagnostic failure never stops monitoring."""
    entry: dict[str, Any] = {
        "time": datetime.now(_UTC8).isoformat(timespec="milliseconds"),
        "version": __version__, "pid": os.getpid(), "component": component, "action": action,
    }
    if event is not None:
        provider, session_id = event.provider, event.session_id
        source_event = event.metadata.get("source_event")
        entry["event_type"] = event.event_type.value
        try:
            occurred = datetime.fromisoformat(event.occurred_at.replace("Z", "+00:00"))
            entry["event_at"] = (occurred.astimezone(_UTC8) if occurred.tzinfo else occurred).isoformat()
        except (ValueError, TypeError):
            entry["event_at"] = "invalid"
    if provider is not None:
        entry["provider"] = provider if provider in _PROVIDERS else "unknown"
    if isinstance(session_id, str) and session_id:
        entry["session"] = hashlib.sha256(f"{provider}:{session_id}".encode()).hexdigest()[:16]
    if isinstance(source_event, str):
        entry["source_event"] = source_event if source_event in _SOURCE_EVENTS else "unknown"
    if snapshot is not None:
        entry.update(snapshot_fields(snapshot))
    if error is not None:
        entry["error_type"] = type(error).__name__
    for key, value in fields.items():
        if key in _TEXT_FIELDS and (value is None or isinstance(value, str) and value in _TEXT_FIELDS[key]):
            entry[key] = value
        elif key in {"accepted", "state_changed", "fully_idle", "alternate_icon"} and type(value) is bool:
            entry[key] = value
        elif key in {"events", "cleared", "invocation", "execution", "step"} and type(value) is int and value >= 0:
            entry[key] = value
    try:
        _append((json.dumps(entry, ensure_ascii=True, separators=(",", ":")) + "\n").encode())
    except (OSError, ImportError) as exc:
        global _WARNED
        if not _WARNED:
            logging.getLogger(__name__).warning(
                "Local status diagnostic log unavailable (%s); monitoring continues", type(exc).__name__)
            _WARNED = True


def _append(line: bytes) -> None:
    # Hook processes are short-lived and concurrent. A stable lock protects both
    # append and rotation; locking the log itself would race with its rename.
    import fcntl

    path = log_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.is_symlink():
        raise OSError("diagnostic directory must not be a symlink")
    path.parent.chmod(0o700)
    lock_fd = os.open(path.parent / ".lock", os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(lock_fd, 0o600)
        deadline = time.monotonic() + 0.05
        while True:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.002)
        if path.is_symlink():
            raise OSError("diagnostic log must not be a symlink")
        if path.exists() and path.stat().st_size + len(line) > MAX_BYTES:
            for index in range(BACKUP_COUNT, 0, -1):
                source = path if index == 1 else path.with_name(f"{path.name}.{index - 1}")
                if source.exists():
                    source.replace(path.with_name(f"{path.name}.{index}"))
        fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "ab") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(line)
    finally:
        os.close(lock_fd)
