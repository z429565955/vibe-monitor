from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from vibe_monitor.cli import _handle_hook, build_parser
from vibe_monitor.config import load_config, serialize_config
from vibe_monitor.daemon import MonitorService


class ObserverHookTests(unittest.TestCase):
    def test_questions_and_permissions_only_notify_on_native_and_orca_hosts(self):
        cases = (
            ("codex", "PermissionRequest", "exec_command", None),
            ("codex", "PreToolUse", "request_user_input", None),
            ("codex", "PostToolUse", "request_user_input_async", {"accepted": True}),
            ("claude", "PermissionRequest", "Bash", None),
            ("claude", "PreToolUse", "AskUserQuestion", None),
            ("claude", "PreToolUse", "ExitPlanMode", None),
            ("claude", "Elicitation", "mcp_example", None),
        )
        for provider, event, tool, response in cases:
            for host in ("cli", "desktop", "orca"):
                with self.subTest(provider=provider, event=event, tool=tool, host=host):
                    owner = [provider, "app-server"] if provider == "codex" and host == "desktop" else [provider]
                    ancestors = [owner, ["/opt/Orca/orca"] if host == "orca" else [host]]
                    payload = {
                        "hook_event_name": event, "session_id": "original-session",
                        "transcript_path": "/private/original.jsonl", "cwd": "/private/worktree",
                        "tool_name": tool, "tool_use_id": "original-question",
                        "tool_input": {"questions": [{"question": "PRIVATE-QUESTION"}],
                                       "command": "PRIVATE-COMMAND"},
                        "tool_response": response,
                        "_vibe_monitor_remote_approval_routed": True,
                    }
                    output = io.StringIO()
                    with patch("sys.stdin", io.StringIO(json.dumps(payload))), redirect_stdout(output), \
                            patch("vibe_monitor.cli._linux_ancestor_argv", side_effect=lambda: iter(ancestors)), \
                            patch("vibe_monitor.claude_channel.observe_claude_hook"), \
                            patch("vibe_monitor.cli.send_event") as send:
                        self.assertEqual(0, _handle_hook(provider, strict=True))
                    self.assertEqual("", output.getvalue())
                    send.assert_called_once()
                    notification = send.call_args.args[0]
                    self.assertEqual("user_action_required", notification["event_type"])
                    self.assertEqual("original-session", notification["session_id"])
                    self.assertNotIn("PRIVATE-", repr(notification))
                    self.assertNotIn("remote_approval_routed", notification["metadata"])
                    self.assertLessEqual(send.call_args.kwargs["timeout"], 1)

    def test_monitor_failure_never_returns_an_answer_or_permission(self):
        for provider in ("claude", "codex"):
            for strict in (False, True):
                with self.subTest(provider=provider, strict=strict):
                    payload = {"hook_event_name": "PermissionRequest", "session_id": "s", "tool_name": "Bash"}
                    output, errors = io.StringIO(), io.StringIO()
                    with patch("sys.stdin", io.StringIO(json.dumps(payload))), \
                            patch("vibe_monitor.claude_channel.observe_claude_hook"), \
                            patch("vibe_monitor.cli._linux_ancestor_argv", return_value=iter([])), \
                            patch("vibe_monitor.cli.send_event", side_effect=OSError("offline")), \
                            redirect_stdout(output), redirect_stderr(errors):
                        result = _handle_hook(provider, strict=strict)
                    self.assertEqual(int(strict), result)
                    self.assertEqual("", output.getvalue())
                    self.assertIn("offline", errors.getvalue())

    def test_retired_control_commands_cannot_be_started(self):
        for args in (["mobile-takeover", "on"], ["codex-desktop"], ["hook", "acp"], ["acp-proxy"]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as result:
                build_parser().parse_args(args)
            self.assertEqual(2, result.exception.code)

    def test_retired_ipc_cannot_create_resolve_or_enable_remote_decisions(self):
        service = MonitorService()
        self.addCleanup(service.close)
        for operation in ("mobile_takeover_get", "mobile_takeover_set", "approval_create",
                          "approval_wait", "approval_cancel", "codex_question_finish"):
            with self.subTest(operation=operation), self.assertRaisesRegex(ValueError, "unknown operation"):
                service.handle({"op": operation, "enabled": True, "approval_id": "old-card", "outcome": "phone"})
        self.assertNotIn("mobile_takeover", service.handle({"op": "snapshot"})["snapshot"])

    def test_old_enabled_config_cannot_reactivate_phone_controls(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            path.write_text('''[notifications.feishu]
enabled = true
app_id = "cli_test"
app_secret = "test-secret"
receive_id = "ou_owner"
allowed_operator_open_ids = ["ou_owner"]
codex_reply_all_projects = true
codex_reply_operator_open_ids = ["ou_codex_owner"]
claude_reply_default_enabled = true
remote_approval_enabled = true
remote_claude_questions_enabled = true
codex_question_project = "/private/project"
approval_timeout_seconds = 600
[[notifications.feishu.bots]]
provider = "codex"
app_id = "cli_codex"
app_secret = "test-codex-secret"
''')
            path.chmod(0o600)
            config = load_config(path, apply_environment=False)
        rendered = serialize_config(config)
        for key in ("remote_approval_enabled", "remote_claude_questions_enabled",
                    "codex_question_project", "approval_timeout_seconds"):
            self.assertFalse(hasattr(config.notifications.feishu, key))
            self.assertNotIn(key, rendered)
        self.assertTrue(config.notifications.feishu.codex_reply_all_projects)
        self.assertTrue(config.notifications.feishu.claude_reply_default_enabled)
