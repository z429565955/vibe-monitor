from __future__ import annotations

import subprocess
import logging
from collections.abc import Callable, Sequence
from typing import Any

from ..model import AgentEvent
from .base import BaseNotifier, format_event


CommandRunner = Callable[[Sequence[str]], Any]
LOGGER = logging.getLogger(__name__)


class DesktopNotifier(BaseNotifier):
    """Send a freedesktop notification, degrading safely when unavailable."""

    def __init__(
        self,
        command_runner: CommandRunner | None = None,
        *,
        include_summary: bool = False,
    ) -> None:
        self._command_runner = command_runner or _run_command
        self._include_summary = include_summary

    def send(self, event: AgentEvent) -> None:
        message = format_event(
            event,
            include_summary=self._include_summary,
            project_basename_only=True,
        )
        command = [
            "notify-send",
            "--app-name=vibe-monitor",
            f"--urgency={message.urgency}",
            "--",
            message.title,
            message.body,
        ]
        try:
            result = self._command_runner(command)
            return_code = getattr(result, "returncode", 0)
            if isinstance(return_code, int) and return_code != 0:
                LOGGER.warning("notify-send exited with status %s", return_code)
        except Exception as error:
            # Desktop notifications are best effort. A missing binary, display
            # server, or session bus must never stop the monitor daemon.
            LOGGER.warning("desktop notification failed: %s", error)
            return


def _run_command(command: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        command,
        check=False,
        timeout=5.0,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
