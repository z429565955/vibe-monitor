from __future__ import annotations

import json
import os
import sqlite3
import stat
import time
from collections.abc import Mapping
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import UUID

from vibe_monitor.model import AgentEvent, EventType

from .common import Payload, make_event


def _last_step(path: Path, stopped_at: float | None) -> dict | None:
    # Conversation logs can grow to many megabytes. Inspect only the last
    # complete record, never an earlier reply behind a new prompt/tool step.
    limit = 1024 * 1024
    if path.resolve() != path:
        return None
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            return None
        # Even an explicit hook path can still end in the previous turn.
        # At delivery, compare against the original stop, not the worker clock.
        reference_time = time.time() if stopped_at is None else stopped_at
        if abs(info.st_mtime - reference_time) > 2:
            return None
        start = max(0, info.st_size - limit)
        stream.seek(start)
        data = stream.read(info.st_size - start).rstrip(b"\r\n")
    _, newline, line = data.rpartition(b"\n")
    if start and not newline:
        return None
    record = json.loads(line)
    if not isinstance(record, dict):
        return None
    if stopped_at is not None or "created_at" in record:
        created = datetime.fromisoformat(record["created_at"])
        if created.tzinfo is None or created.timestamp() > reference_time:
            return None
    return record


def _transcript_paths(session: str) -> tuple[Path, ...]:
    base = Path.home() / ".gemini"
    return tuple(base / product / "brain" / session / ".system_generated/logs/transcript.jsonl"
                 for product in ("antigravity-cli", "antigravity", "antigravity-ide"))


def _read_reply(path: Path, stopped_at: float | None = None) -> str | None:
    try:
        step = _last_step(path, stopped_at)
        if (not step or step.get("source") != "MODEL" or step.get("type") != "PLANNER_RESPONSE"
                or step.get("status") != "DONE" or step.get("tool_calls")):
            return None
        if "content" in (step.get("truncated_fields") or []):
            full = _last_step(path.with_name("transcript_full.jsonl"), stopped_at)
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
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, OverflowError):
        return None


def _final_reply(payload: Payload, session: str) -> tuple[str | None, str]:
    # StopHookArgs defines the string final_model_output. Orca's adapter also
    # recognizes the visible last_assistant_message spelling.
    for field in ("last_assistant_message", "finalModelOutput", "final_model_output"):
        answer = payload.get(field)
        if isinstance(answer, str) and answer.strip():
            return answer.strip(), field
    raw = payload.get("transcriptPath") or payload.get("transcript_path")
    if not isinstance(raw, str) or not raw or Path(session).name != session or session in {".", ".."}:
        return None, "no_transcript_hint"
    try:
        if raw.startswith("file:"):
            uri = urlsplit(raw)
            if uri.netloc not in ("", "localhost") or uri.query or uri.fragment:
                return None, "unrecognized_transcript_hint"
            raw = unquote(uri.path)
        path = Path(raw).expanduser()
        for compact in _transcript_paths(session):
            if path in (compact, compact.with_name("transcript_full.jsonl")):
                answer = _read_reply(compact if compact.exists() else path)
                return answer, "hook_transcript" if answer else "hook_transcript_unavailable"
    except (OSError, ValueError, RuntimeError):
        pass
    return None, "unrecognized_transcript_hint"


def recover_stop_reply(event: AgentEvent) -> str | None:
    """Recover only the current native stop from this conversation's local logs."""
    try:
        if str(UUID(event.session_id)) != event.session_id:
            return None
        stopped = datetime.fromisoformat(event.occurred_at)
        if stopped.tzinfo is None:
            return None
        paths = [path for path in _transcript_paths(event.session_id) if path.parent.is_dir()]
        if len(paths) == 1:
            return _read_reply(paths[0], stopped.timestamp())
    except (ValueError, OSError, OverflowError):
        pass
    return None


def recover_orca_stop_reply(event: AgentEvent) -> str | None:
    """Read only a positively identified completed turn observed by the local Orca host."""
    path = Path.home() / ".config/orca/agent-hooks/last-status.db"
    try:
        if str(UUID(event.session_id)) != event.session_id or not path.is_file() or path.resolve() != path:
            return None
        stop = datetime.fromisoformat(event.occurred_at)
        if stop.tzinfo is None:
            return None
        stop_ms = round(stop.timestamp() * 1000)
        # JSON predicates restrict both the conversation and its host turn before
        # selecting the visible answer. A newer turn or conflicting rows are ambiguous.
        query = """
            SELECT json_extract(value, '$.payload.lastAssistantMessage')
              FROM rows
             WHERE json_extract(value, '$.source') = 'antigravity'
               AND json_extract(value, '$.providerSession.id') = ?
               AND json_extract(value, '$.hostTurn.owner') = ?
               AND json_extract(value, '$.turnEndDisposition') = 'identified'
               AND json_extract(value, '$.payload.state') = 'done'
               AND json_extract(value, '$.payload.agentType') = 'antigravity'
               AND NOT coalesce(json_extract(value, '$.payload.lastAssistantMessageIsToolOutput'), 0)
               AND coalesce(json_extract(value, '$.payload.mainAgent.outcome'), 'success') != 'failure'
               AND json_extract(value, '$.hostTurn.currentTurnKey') = json_extract(value, '$.hostTurn.completed.turnKey')
               AND json_extract(value, '$.turnEndedAt') = json_extract(value, '$.hostTurn.completed.endedAt')
               AND json_extract(value, '$.turnStartedAt') <= min(?, json_extract(value, '$.turnEndedAt'))
               AND json_extract(value, '$.turnEndedAt') BETWEEN ? AND ?
             LIMIT 2
        """
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
            rows = db.execute(query, (event.session_id, event.session_key, stop_ms,
                                      stop_ms - 1000, stop_ms + 1000)).fetchall()
        if len(rows) == 1 and isinstance(rows[0][0], str):
            return rows[0][0].strip() or None
    except (sqlite3.Error, OSError, ValueError, OverflowError):
        pass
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
                kind = EventType.RUN_COMPLETED
                summary, lookup = _final_reply(payload, clean["session_id"])
            else:
                kind, summary = EventType.SESSION_IDLE, "Antigravity stopped"
        else:
            # Missing/invalid completion evidence must not announce success.
            return []
    else:
        return []
    event = make_event("antigravity", clean, kind, summary=summary)
    if kind is EventType.RUN_COMPLETED:
        # Try once now as the user may begin another turn before Feishu sends.
        recovered = event.summary or recover_stop_reply(event)
        source = lookup if event.summary else "session_transcript"
        event = replace(event, summary=recovered, metadata={
            **event.metadata, "summary_lookup": lookup, "summary_source": source if recovered else "missing",
        })
    return [event]
