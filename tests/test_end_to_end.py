from __future__ import annotations

import io
import json
import os
import threading
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from vibe_monitor.cli import _enrich_hook_payload, main
from vibe_monitor.daemon import MonitorService, NotificationDispatcher, _build_server
from vibe_monitor.integrations import normalize_hook
from vibe_monitor.transport import Endpoint, request_snapshot


class HookEndToEndTests(unittest.TestCase):
    def test_antigravity_lifecycle_crosses_hook_ipc_boundary(self) -> None:
        for hook, fields, state in (
            ("SessionStart", {}, "idle"),
            ("PreInvocation", {}, "working"),
            ("PreToolUse", {"toolCall": {"name": "ask_question"}}, "needs_action"),
            ("PostToolUse", {"toolCall": {"name": "ask_question"}}, "working"),
            ("Stop", {"fullyIdle": False, "terminationReason": "model_stop"}, "working"),
            ("Stop", {"fullyIdle": True, "terminationReason": "model_stop"}, "idle"),
            ("Stop", {"fullyIdle": True, "terminationReason": "error"}, "error"),
        ):
            payload = dict(conversationId="antigravity-session", workspacePaths=["/workspace/project"], **fields)
            output = io.StringIO()
            with patch("sys.stdin", io.StringIO(json.dumps(payload))), redirect_stdout(output):
                self.assertEqual(0, main(["hook", "antigravity", "--event", hook, "--strict"]))
            self.assertEqual("", output.getvalue())
            self.assertEqual(state, request_snapshot(endpoint=self.endpoint)["aggregate_state"])

    def test_agy_exit_is_detected_without_another_hook_or_manual_refresh(self) -> None:
        exited = threading.Event()
        checked = threading.Event()

        def has_exited(owner):
            if owner == (33, 123) and exited.is_set():
                checked.set()
                return True
            return False

        with patch("vibe_monitor.agy_process.hook_owner", return_value=(33, 123)), \
             patch("vibe_monitor.agy_process.has_exited", side_effect=has_exited), \
             patch("sys.stdin", io.StringIO('{"conversationId":"session-a"}')):
            self.assertEqual(0, main(["hook", "antigravity", "--event", "PreInvocation", "--strict"]))
            self.assertEqual("working", request_snapshot(endpoint=self.endpoint)["aggregate_state"])
            exited.set()
            self.assertTrue(checked.wait(timeout=3))
            self.assertEqual("idle", request_snapshot(endpoint=self.endpoint)["aggregate_state"])

    def test_question_hook_returns_while_notification_delivery_is_blocked(self) -> None:
        class BlockedNotifier:
            def __init__(self):
                self.entered = threading.Event()
                self.release = threading.Event()
                self.events = []

            def send(self, event):
                self.events.append(event)
                self.entered.set()
                self.release.wait(timeout=3)

        notifier = BlockedNotifier()
        dispatcher = NotificationDispatcher((notifier,), completion_delay_seconds=0)
        self.server.monitor_service = MonitorService(dispatcher=dispatcher)
        dispatcher.start()
        question = {
            "hook_event_name": "PreToolUse", "session_id": "native-question",
            "tool_name": "AskUserQuestion", "tool_use_id": "question-1",
            "tool_input": {"questions": [{"question": "Private question"}]},
        }
        output = io.StringIO()
        try:
            with patch("vibe_monitor.claude_channel.observe_claude_hook"), \
                    patch("vibe_monitor.cli._linux_ancestor_argv", return_value=iter([])), \
                    patch("sys.stdin", io.StringIO(json.dumps(question))), redirect_stdout(output):
                self.assertEqual(0, main(["hook", "claude", "--strict"]))
            self.assertEqual("", output.getvalue())
            self.assertTrue(notifier.entered.wait(timeout=1))
            self.assertFalse(notifier.release.is_set())
            self.assertEqual("needs_action", request_snapshot(endpoint=self.endpoint)["aggregate_state"])
            self.assertEqual("user_action_required", notifier.events[0].event_type.value)
            self.assertNotIn("Private question", repr(notifier.events))
            resumed = dict(question, hook_event_name="PostToolUse", tool_response={"answers": {}})
            with patch("vibe_monitor.claude_channel.observe_claude_hook"), \
                    patch("vibe_monitor.cli._linux_ancestor_argv", return_value=iter([])), \
                    patch("sys.stdin", io.StringIO(json.dumps(resumed))), redirect_stdout(output):
                self.assertEqual(0, main(["hook", "claude", "--strict"]))
            self.assertEqual("", output.getvalue())
            self.assertEqual("working", request_snapshot(endpoint=self.endpoint)["aggregate_state"])
        finally:
            notifier.release.set()
            dispatcher.close()

    def test_claude_stop_classification_crosses_hook_ipc_boundary(self) -> None:
        for fields, expected_state, expected_event in (
            ({"background_tasks": [{"id": "job", "status": "running"}]}, "working", "run_progress"),
            ({"background_tasks": [], "session_crons": [{"id": "wake"}]}, "idle", "run_waiting"),
            ({}, "idle", "reply_received"),
            ({"background_tasks": [], "session_crons": []}, "idle", "run_completed"),
        ):
            payload = {"hook_event_name": "Stop", "session_id": "claude-reply", **fields}
            output = io.StringIO()
            with patch("sys.stdin", io.StringIO(json.dumps(payload))), redirect_stdout(output):
                self.assertEqual(0, main(["hook", "claude", "--strict"]))
            self.assertEqual("", output.getvalue())
            snapshot = request_snapshot(endpoint=self.endpoint)
            self.assertEqual(expected_state, snapshot["aggregate_state"])
            self.assertEqual(expected_event, snapshot["sessions"][0]["last_event"])

    def setUp(self) -> None:
        self.server = _build_server(Endpoint(kind="tcp", host="127.0.0.1", port=0), MonitorService())
        host, port = self.server.server_address
        self.endpoint = Endpoint(kind="tcp", host=host, port=port)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.environment = patch.dict(
            os.environ,
            {"VIBE_MONITOR_ENDPOINT": f"tcp://{host}:{port}"},
        )
        self.environment.start()

    def tearDown(self) -> None:
        self.environment.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_claude_hook_reaches_daemon_and_updates_status(self) -> None:
        started = {
            "hook_event_name": "UserPromptSubmit",
            "session_id": "session-1",
            "cwd": "/home/user/demo",
        }
        with patch("sys.stdin", io.StringIO(json.dumps(started))):
            self.assertEqual(0, main(["hook", "claude", "--strict"]))
        self.assertEqual("working", request_snapshot(endpoint=self.endpoint)["aggregate_state"])

        permission = {
            "hook_event_name": "PermissionRequest",
            "session_id": "session-1",
            "tool_use_id": "request-1",
            "title": "Approve command?",
        }
        with patch("sys.stdin", io.StringIO(json.dumps(permission))):
            self.assertEqual(0, main(["hook", "claude", "--strict"]))
        self.assertEqual("needs_action", request_snapshot(endpoint=self.endpoint)["aggregate_state"])

        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(0, main(["status"]))
        rendered = json.loads(output.getvalue())
        self.assertEqual("needs_action", rendered["aggregate_state"])
        self.assertEqual("demo", rendered["sessions"][0]["project"].rsplit("/", 1)[-1])


    def test_claude_hooks_in_retired_host_do_not_reach_daemon(self) -> None:
        for environment, ancestor in (("/home/user/project", False), ("", True)):
            for hook in ("UserPromptSubmit", "PermissionRequest", "Stop", "StopFailure"):
                with (
                    self.subTest(environment=bool(environment), hook=hook),
                    patch.dict(os.environ, {"DEVIN_PROJECT_DIR": environment}),
                    patch("vibe_monitor.cli._linux_ancestor_argv", return_value=(
                        [["/app/windsurf/devin/bin/devin", "acp"]] if ancestor else []
                    )),
                    patch("sys.stdin", io.StringIO(json.dumps({
                        "hook_event_name": hook, "session_id": "unsupported-host",
                    }))),
                ):
                    self.assertEqual(0, main(["hook", "claude", "--strict"]))

        snapshot = request_snapshot(endpoint=self.endpoint)
        self.assertEqual([], snapshot["sessions"])
        self.assertEqual("idle", snapshot["aggregate_state"])

    def test_retired_binary_mentioned_in_shell_argument_keeps_claude_hook(self) -> None:
        with (
            patch.dict(os.environ, {"DEVIN_PROJECT_DIR": ""}),
            patch("vibe_monitor.cli._linux_ancestor_argv", return_value=[
                ["/bin/bash", "-c", "test /app/windsurf/devin/bin/devin"],
            ]),
            patch("sys.stdin", io.StringIO(json.dumps({
                "hook_event_name": "UserPromptSubmit", "session_id": "real-claude",
            }))),
        ):
            self.assertEqual(0, main(["hook", "claude", "--strict"]))
        self.assertEqual("working", request_snapshot(endpoint=self.endpoint)["aggregate_state"])

    def test_claude_hook_spawned_by_hermes_is_ignored(self) -> None:
        failed = {
            "hook_event_name": "StopFailure",
            "session_id": "nested-claude-session",
            "cwd": "/home/user/.hermes/scripts",
            "error": "nested task failed",
        }
        with (
            patch.dict(os.environ, {"DEVIN_PROJECT_DIR": ""}),
            patch(
                "vibe_monitor.cli._linux_parent_process_contains",
                side_effect=lambda fragment: fragment == "hermes",
            ),
        ):
            provider, enriched = _enrich_hook_payload("claude", failed)
            self.assertTrue(enriched["_vibe_monitor_managed_by_hermes"])
            self.assertEqual([], normalize_hook(provider, enriched))
            with patch("sys.stdin", io.StringIO(json.dumps(failed))):
                self.assertEqual(0, main(["hook", "claude", "--strict"]))

        snapshot = request_snapshot(endpoint=self.endpoint)
        self.assertEqual("idle", snapshot["aggregate_state"])
        self.assertEqual([], snapshot["sessions"])


    def test_cursor_hook_reaches_daemon_and_keeps_final_response(self) -> None:
        started = {
            "hook_event_name": "beforeSubmitPrompt",
            "conversation_id": "cursor-e2e",
            "generation_id": "cursor-turn-1",
            "workspace_roots": ["/home/user/cursor-project"],
            "prompt": "private prompt",
        }
        with patch("sys.stdin", io.StringIO(json.dumps(started))):
            self.assertEqual(0, main(["hook", "cursor", "--strict"]))
        self.assertEqual(
            "working",
            request_snapshot(endpoint=self.endpoint)["aggregate_state"],
        )

        completed = dict(
            started,
            hook_event_name="afterAgentResponse",
            text="Cursor finished the requested change.",
        )
        with patch("sys.stdin", io.StringIO(json.dumps(completed))):
            self.assertEqual(0, main(["hook", "cursor", "--strict"]))
        snapshot = request_snapshot(endpoint=self.endpoint)

        self.assertEqual("idle", snapshot["aggregate_state"])
        self.assertEqual("cursor", snapshot["sessions"][0]["provider"])
        self.assertEqual("cursor-e2e", snapshot["sessions"][0]["session_id"])
        self.assertEqual(
            "Cursor finished the requested change.",
            snapshot["sessions"][0]["summary"],
        )
        self.assertNotIn("private prompt", repr(snapshot))


    def test_hermes_observer_hooks_reach_daemon(self) -> None:
        started = {
            "hook_event_name": "pre_llm_call",
            "session_id": "hermes-session",
            "cwd": "/home/user/project",
            "extra": {"turn_id": "hermes-e2e-turn"},
        }
        with patch("sys.stdin", io.StringIO(json.dumps(started))):
            self.assertEqual(0, main(["hook", "hermes", "--strict"]))
        snapshot = request_snapshot(endpoint=self.endpoint)
        self.assertEqual("working", snapshot["aggregate_state"])
        self.assertEqual("hermes", snapshot["sessions"][0]["provider"])

        completed = dict(started, hook_event_name="post_llm_call")
        with patch("sys.stdin", io.StringIO(json.dumps(completed))):
            self.assertEqual(0, main(["hook", "hermes", "--strict"]))
        self.assertEqual(
            "idle", request_snapshot(endpoint=self.endpoint)["aggregate_state"]
        )


if __name__ == "__main__":
    unittest.main()
