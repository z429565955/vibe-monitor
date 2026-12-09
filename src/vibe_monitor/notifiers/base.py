from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
import re
from typing import Protocol, runtime_checkable

from ..model import AgentEvent, EventType, REPLY_EVENTS


class NotificationError(RuntimeError):
    """A notification could not be delivered."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class NotificationMessage:
    title: str
    body: str
    urgency: str


@dataclass(frozen=True, slots=True)
class SummaryAttachment:
    filename: str
    content: bytes


_EVENT_PRESENTATION = {
    EventType.RUN_STARTED: ("Working", "low"),
    EventType.USER_ACTION_REQUIRED: ("Needs attention", "critical"),
    EventType.RUN_COMPLETED: ("Completed", "normal"),
    EventType.RUN_PROGRESS: ("Progress update", "normal"),
    EventType.RUN_WAITING: ("Waiting for follow-up", "normal"),
    EventType.REPLY_RECEIVED: ("New reply", "normal"),
    EventType.RUN_FAILED: ("Failed", "critical"),
    EventType.SESSION_IDLE: ("Idle", "low"),
}


def format_event(
    event: AgentEvent,
    *,
    include_summary: bool = True,
    project_basename_only: bool = False,
) -> NotificationMessage:
    """Create a short, channel-neutral notification from an agent event."""

    label, urgency = _EVENT_PRESENTATION[event.event_type]
    if (
        event.event_type is EventType.RUN_COMPLETED
        and event.provider.strip().lower() in {"claude", "codex", "devin", "antigravity", "deepseek"}
    ):
        label = "Turn ended"
    title = f"{event.provider.strip()} · {label}"

    project = event.project.strip() if event.project else None
    if project and project_basename_only:
        project = re.split(r"[/\\]", project.rstrip("/\\"))[-1] or "project"
    summary = event.summary.strip() if include_summary and event.summary else None
    if project and summary:
        body = f"{project}: {summary}"
    elif summary:
        body = summary
    elif project:
        body = f"Project: {project}"
    else:
        body = f"Session: {event.session_id}"

    return NotificationMessage(title=title, body=body, urgency=urgency)


def needs_summary_attachment(
    event: AgentEvent,
    rendered_text: str,
    *,
    text_byte_limit: int | None = None,
    character_threshold: int = 500,
) -> bool:
    """Return whether an assistant reply should be delivered as a file."""

    if event.event_type not in REPLY_EVENTS or not event.summary:
        return False
    if len(event.summary) > character_threshold:
        return True
    return (
        text_byte_limit is not None
        and len(rendered_text.encode("utf-8")) > text_byte_limit
    )


def format_summary_attachment(event: AgentEvent) -> SummaryAttachment:
    """Build an in-memory Markdown document without exposing a full project path."""

    provider = event.provider.strip()
    if provider.lower() in {"codex", "claude", "cursor", "hermes", "devin"}:
        provider = provider.capitalize()
    message = format_event(
        replace(event, provider=provider),
        include_summary=False,
        project_basename_only=True,
    )
    summary = event.summary.strip() if event.summary else ""
    document = (
        f"# {message.title}\n\n"
        f"{message.body}\n\n"
        "## AI summary\n\n"
        f"{summary}\n"
    )
    provider = re.sub(r"[^A-Za-z0-9._-]+", "-", provider).strip("-._")
    provider = provider[:40] or "agent"
    timestamp = re.sub(r"[^0-9]+", "", event.occurred_at)[:14] or "summary"
    return SummaryAttachment(
        filename=f"{provider}-{timestamp}.md",
        content=document.encode("utf-8"),
    )


def format_attachment_notice(event: AgentEvent) -> str:
    """Build the short text sent alongside a full Markdown attachment."""

    message = format_event(
        event,
        include_summary=False,
        project_basename_only=True,
    )
    return f"{message.title}\n{message.body}\nFull AI summary is attached as Markdown."


@runtime_checkable
class Notifier(Protocol):
    def send(self, event: AgentEvent) -> None:
        """Deliver a notification for *event*."""


class BaseNotifier(ABC):
    @abstractmethod
    def send(self, event: AgentEvent) -> None:
        """Deliver a notification for *event*."""
