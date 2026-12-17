from __future__ import annotations

import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from vibe_monitor.cli import _handle_hook, _linux_codex_hook_is_app_server


class CodexHookTests(unittest.TestCase):
    def _run_hook(self, payload, *, app_server=True, provider="codex"):
        output = io.StringIO()
        with (
            patch("sys.stdin", io.StringIO(json.dumps(payload))),
            patch("vibe_monitor.cli.send_event") as send,
            patch(
                "vibe_monitor.cli._linux_parent_process_contains",
                return_value=False,
            ),
            patch("vibe_monitor.cli._linux_codex_hook_is_app_server", return_value=app_server),
            redirect_stdout(output),
        ):
            result = _handle_hook(provider, strict=True)
        self.assertEqual(0, result)
        self.assertEqual("", output.getvalue())
        return send

    def test_ephemeral_app_server_lifecycle_never_reaches_daemon(self):
        for event_name in (
            "SessionStart", "UserPromptSubmit", "PreToolUse",
            "PermissionRequest", "PostToolUse", "Stop",
            "Interrupt", "SessionEnd",
        ):
            with self.subTest(event=event_name):
                send = self._run_hook({
                    "hook_event_name": event_name,
                    "session_id": "background",
                    "transcript_path": None,
                    "cwd": "/home/ysz",
                    "last_assistant_message": '{"exclude":[]}',
                })
                send.assert_not_called()

    def test_memory_consolidation_is_ignored_even_outside_app_server(self):
        with patch.dict(os.environ, {"CODEX_HOME": ""}):
            for name in (
                "SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest",
                "PostToolUse", "Stop", "Interrupt", "SessionEnd",
            ):
                with self.subTest(event=name):
                    send = self._run_hook({
                        "hook_event_name": name, "session_id": "internal",
                        "cwd": str(Path.home() / ".codex" / "memories"),
                        "transcript_path": None,
                    }, app_server=False)
                    send.assert_not_called()

    def test_cli_memory_filter_requires_exact_root_and_explicit_null_transcript(self):
        home = Path.home() / "other-codex"
        root = home / "memories"
        with patch.dict(os.environ, {"CODEX_HOME": str(home)}):
            for cwd, fields in (
                (root, {}),
                (root, {"transcript_path": "/not-present/rollout.jsonl"}),
                (root / "project", {"transcript_path": None}),
                (Path.home() / ".codex" / "memories", {"transcript_path": None}),
                ("memories", {"transcript_path": None}),
            ):
                with self.subTest(cwd=cwd, fields=fields):
                    send = self._run_hook({
                        "hook_event_name": "UserPromptSubmit", "session_id": "user",
                        "cwd": str(cwd), **fields,
                    }, app_server=False)
                    send.assert_called_once()
                    self.assertEqual("run_started", send.call_args.args[0]["event_type"])

    def test_persistent_app_server_keeps_json_completion_even_if_file_absent(self):
        send = self._run_hook({
            "hook_event_name": "Stop",
            "session_id": "user-task",
            "transcript_path": "/not-present/rollout.jsonl",
            "cwd": "/home/ysz",
            "last_assistant_message": '{"exclude":[]}',
        })
        send.assert_called_once()
        self.assertEqual('{"exclude":[]}', send.call_args.args[0]["summary"])

    def test_legacy_hook_without_transcript_field_is_preserved(self):
        send = self._run_hook({
            "hook_event_name": "Stop",
            "session_id": "legacy-task",
            "last_assistant_message": '{"exclude":[]}',
        })
        send.assert_called_once()

    def test_ephemeral_cli_task_is_preserved(self):
        send = self._run_hook({
            "hook_event_name": "Stop",
            "session_id": "cli-task",
            "transcript_path": None,
            "last_assistant_message": '{"exclude":[]}',
        }, app_server=False)
        send.assert_called_once()
        self.assertEqual('{"exclude":[]}', send.call_args.args[0]["summary"])

    def test_claude_hook_with_null_transcript_is_preserved(self):
        send = self._run_hook({
            "hook_event_name": "Stop",
            "session_id": "claude-task",
            "transcript_path": None,
            "last_assistant_message": "Done",
        }, provider="claude")
        send.assert_called_once()

    def test_app_server_with_config_overrides_is_recognized(self):
        with patch("vibe_monitor.cli._linux_ancestor_argv", return_value=iter([
            ["/bin/sh", "-c", "/usr/bin/vibe-monitor hook codex"],
            ["/usr/lib/chatgpt/resources/codex", "-c", "features.code_mode_host=true", "app-server"],
        ])):
            self.assertTrue(_linux_codex_hook_is_app_server())

    def test_nested_cli_is_not_classified_by_outer_app_server_or_prompt(self):
        with patch("vibe_monitor.cli._linux_ancestor_argv", return_value=iter([
            ["/usr/bin/codex", "exec", "app-server"],
            ["/usr/lib/chatgpt/resources/codex", "app-server"],
        ])):
            self.assertFalse(_linux_codex_hook_is_app_server())

    def test_unknown_ancestry_is_not_suppressed(self):
        with patch("vibe_monitor.cli._linux_ancestor_argv", return_value=iter([
            ["/bin/sh", "-c", "echo app-server"],
        ])):
            self.assertFalse(_linux_codex_hook_is_app_server())

    def test_question_hooks_are_observer_only_for_cli_and_desktop(self):
        for app_server in (True, False):
            for event_name, tool_name, response in (
                ("PreToolUse", "request_user_input", None),
                ("PostToolUse", "request_user_input_async", '{"accepted":true}'),
            ):
                with self.subTest(app_server=app_server, tool=tool_name):
                    send = self._run_hook({
                        "hook_event_name": event_name, "session_id": "user-task",
                        "transcript_path": "/not-present/rollout.jsonl",
                        "tool_name": tool_name, "tool_use_id": "question",
                        "tool_input": {"questions": [{"question": "private-input"}]},
                        "tool_response": response,
                    }, app_server=app_server)
                    self.assertEqual("user_action_required", send.call_args.args[0]["event_type"])
                    self.assertNotIn("private-input", repr(send.call_args))

