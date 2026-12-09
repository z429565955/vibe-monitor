"""Observe the current Devin Local/CLI hook protocol, without making decisions."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import sqlite3
from contextlib import closing

from vibe_monitor.model import AgentEvent, EventType
from .common import Payload, first_text, make_event


LOGGER = logging.getLogger(__name__)


def normalize(payload: Payload) -> list[AgentEvent]:
    event = payload.get("hook_event_name")
    session = first_text(payload.get("session_id"))
    if not session:
        LOGGER.warning("Devin hook has no session ID; update Devin before enabling monitoring")
        return []
    # Do not copy user prompts, tool inputs/results, thoughts or compaction text.
    clean = {
        "hook_event_name": event, "session_id": session,
        "turn_id": first_text(payload.get("prompt_id")),
        "project_path": first_text(payload.get("project_path"), payload.get("cwd")),
    }
    if event in {"UserPromptSubmit", "PreToolUse", "PostToolUse", "PostCompaction"}:
        kind, summary = EventType.RUN_STARTED, "Devin is working"
    elif event == "PermissionRequest":
        kind, summary = EventType.USER_ACTION_REQUIRED, "Devin needs input on the computer"
    elif event == "Stop":
        kind = EventType.RUN_COMPLETED
        summary = first_text(payload.get("last_assistant_message"), "Devin turn ended")
    elif event in {"SessionStart", "SessionEnd"}:
        kind, summary = EventType.SESSION_IDLE, "Devin session idle"
        if event == "SessionEnd" and payload.get("reason") == "error":
            kind, summary = EventType.RUN_FAILED, "Devin session failed"
    else:
        return []
    return [make_event("devin", clean, kind, summary=summary)]


def last_reply(session: str, project: str, *, database: Path | None = None) -> str | None:
    """Read only the exact session's current assistant leaf, never a nearby session."""
    database = database or Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "devin/cli/sessions.db"
    if not database.is_file():
        LOGGER.warning("Devin reply text unavailable: local session database is missing")
        return None
    try:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.3)) as connection:
            row = connection.execute(
                "SELECT s.working_directory, n.chat_message FROM sessions AS s "
                "JOIN message_nodes AS n ON n.session_id=s.id AND n.node_id=s.main_chain_id "
                "WHERE s.id=?", (session,),
            ).fetchone()
        if not row or Path(row[0]).resolve() != Path(project).resolve():
            LOGGER.warning("Devin reply text unavailable: exact session/project was not found")
            return None
        message = json.loads(row[1])
        if isinstance(message, dict) and message.get("role") == "assistant" and not message.get("tool_calls"):
            text = message.get("content")
            if isinstance(text, str) and text.strip():
                return text
        LOGGER.warning("Devin reply text unavailable: current session leaf is not a final assistant message")
    except (OSError, sqlite3.Error, ValueError, TypeError) as error:
        LOGGER.warning("Devin reply text unavailable (%s)", type(error).__name__)
    return None
