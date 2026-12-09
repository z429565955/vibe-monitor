from __future__ import annotations

import unittest

from vibe_monitor.model import AgentEvent, EventType
from vibe_monitor.notifiers import DesktopNotifier, Notifier


class DesktopNotifierTests(unittest.TestCase):
    def test_uses_notify_send_without_a_shell(self) -> None:
        commands: list[list[str]] = []

        def runner(command: list[str]) -> None:
            commands.append(command)

        notifier = DesktopNotifier(command_runner=runner)
        self.assertIsInstance(notifier, Notifier)
        notifier.send(
            AgentEvent(
                "claude",
                "session-2",
                EventType.USER_ACTION_REQUIRED,
                project="demo",
                summary="--help; rm -rf /",
            )
        )

        self.assertEqual(1, len(commands))
        command = commands[0]
        self.assertEqual("notify-send", command[0])
        self.assertIn("--urgency=critical", command)
        separator = command.index("--")
        self.assertEqual("claude · Needs attention", command[separator + 1])
        self.assertEqual("Project: demo", command[separator + 2])

    def test_summary_requires_explicit_opt_in(self) -> None:
        commands: list[list[str]] = []
        notifier = DesktopNotifier(
            command_runner=lambda command: commands.append(list(command)),
            include_summary=True,
        )
        notifier.send(
            AgentEvent(
                "claude",
                "session-2",
                EventType.USER_ACTION_REQUIRED,
                project="/home/user/demo",
                summary="safe summary",
            )
        )
        separator = commands[0].index("--")
        self.assertEqual("demo: safe summary", commands[0][separator + 2])

    def test_missing_notify_send_degrades_safely(self) -> None:
        def missing(_: list[str]) -> None:
            raise FileNotFoundError("notify-send")

        notifier = DesktopNotifier(command_runner=missing)
        notifier.send(AgentEvent("codex", "s1", EventType.RUN_COMPLETED))

    def test_runner_failure_does_not_escape(self) -> None:
        def failed(_: list[str]) -> None:
            raise RuntimeError("no desktop session bus")

        notifier = DesktopNotifier(command_runner=failed)
        notifier.send(AgentEvent("hermes", "s2", EventType.RUN_FAILED))


if __name__ == "__main__":
    unittest.main()
