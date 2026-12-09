from __future__ import annotations

from contextlib import closing, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from vibe_monitor.cli import _handle_hook, build_parser
from vibe_monitor.integration_setup import install_detected_integrations
from vibe_monitor.integrations import normalize_hook
from vibe_monitor.integrations.devin import last_reply
from vibe_monitor.model import EventType
from vibe_monitor.notifiers.html_summary import format_html_summary_attachment


class DevinHookTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.database = self.root / "sessions.db"
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.executescript(
                "CREATE TABLE sessions(id TEXT PRIMARY KEY, working_directory TEXT, main_chain_id INTEGER);"
                "CREATE TABLE message_nodes(session_id TEXT,node_id INTEGER,chat_message TEXT);"
            )
            connection.execute("INSERT INTO sessions VALUES(?,?,?)", ("exact-session", str(self.root), 2))
            connection.executemany("INSERT INTO message_nodes VALUES(?,?,?)", [
                ("exact-session", 1, json.dumps({"role": "assistant", "content": "old branch"})),
                ("exact-session", 2, json.dumps({"role": "assistant", "content": "本轮回答" * 180,
                                               "thinking": "private-thought", "metadata": {"token": "secret"}})),
                ("other-session", 2, json.dumps({"role": "assistant", "content": "other session"})),
            ])

    def test_lifecycle_has_exact_session_turn_and_no_prompt_or_tool_content(self):
        for event, kind in [("SessionStart", EventType.SESSION_IDLE), ("UserPromptSubmit", EventType.RUN_STARTED),
                            ("PreToolUse", EventType.RUN_STARTED), ("PermissionRequest", EventType.USER_ACTION_REQUIRED),
                            ("PostToolUse", EventType.RUN_STARTED), ("Stop", EventType.RUN_COMPLETED),
                            ("SessionEnd", EventType.SESSION_IDLE)]:
            normalized = normalize_hook("devin", {
                "hook_event_name": event, "session_id": "exact-session", "prompt_id": "turn1", "cwd": str(self.root),
                "prompt": "private", "tool_input": {"command": "private"},
                "tool_response": {"success": False, "error": "private"}, "summary": "private", "reason": "private",
            })[0]
            self.assertEqual(kind, normalized.event_type)
            self.assertEqual(("devin", "exact-session", "turn1", str(self.root)),
                             (normalized.provider, normalized.session_id, normalized.turn_id, normalized.project))
            self.assertNotIn("private", json.dumps(normalized.to_dict()))
        with self.assertLogs(level="WARNING"):
            self.assertEqual([], normalize_hook("devin", {"hook_event_name": "Stop"}))

    def test_reply_is_only_exact_session_project_and_current_chain_leaf(self):
        before = self.database.read_bytes()
        reply = last_reply("exact-session", str(self.root), database=self.database)
        self.assertEqual("本轮回答" * 180, reply)
        self.assertEqual(before, self.database.read_bytes())
        for session, project in [("missing", str(self.root)), ("exact-session", str(self.root / "wrong"))]:
            with self.assertLogs(level="WARNING"):
                self.assertIsNone(last_reply(session, project, database=self.database))
        for role, tools in [("user", None), ("system", None), ("assistant", ["pending tool"])]:
            with closing(sqlite3.connect(self.database)) as connection, connection:
                connection.execute("UPDATE message_nodes SET chat_message=? WHERE node_id=2 AND session_id='exact-session'",
                                   (json.dumps({"role": role, "tool_calls": tools, "content": "not final"}),))
            with self.assertLogs(level="WARNING"):
                self.assertIsNone(last_reply("exact-session", str(self.root), database=self.database))

    def test_missing_or_incompatible_database_is_visible_and_not_created(self):
        missing = self.root / "missing.db"
        with self.assertLogs(level="WARNING"):
            self.assertIsNone(last_reply("exact-session", str(self.root), database=missing))
        self.assertFalse(missing.exists())
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("DROP TABLE sessions")
        with self.assertLogs(level="WARNING"):
            self.assertIsNone(last_reply("exact-session", str(self.root), database=self.database))

    def test_hook_observes_permissions_and_stdout_stays_empty(self):
        output = io.StringIO()
        payload = {"session_id": "exact-session", "prompt_id": "turn1", "hook_event_name": "PermissionRequest"}
        with patch("sys.stdin", io.StringIO(json.dumps(payload))), redirect_stdout(output), \
                patch.dict(os.environ, {"DEVIN_PROJECT_DIR": str(self.root)}), \
                patch("vibe_monitor.cli.send_event") as send:
            self.assertEqual(0, _handle_hook("devin", strict=True))
        self.assertEqual("", output.getvalue())
        self.assertEqual(str(self.root), send.call_args.args[0]["project"])
        self.assertEqual("devin", build_parser().parse_args(["hook", "devin"]).provider)

    def test_stop_cli_to_full_html_attachment(self):
        summary = "本轮回答" * 180
        output = io.StringIO()
        payload = {"session_id": "exact-session", "prompt_id": "turn1", "hook_event_name": "Stop"}
        with patch("sys.stdin", io.StringIO(json.dumps(payload))), redirect_stdout(output), \
                patch.dict(os.environ, {"DEVIN_PROJECT_DIR": str(self.root)}), \
                patch("vibe_monitor.integrations.devin.last_reply", return_value=summary) as read, \
                patch("vibe_monitor.cli.send_event") as send:
            self.assertEqual(0, _handle_hook("devin", strict=True))
        read.assert_called_once_with("exact-session", str(self.root))
        self.assertEqual("", output.getvalue())
        from vibe_monitor.model import AgentEvent
        event = AgentEvent.from_dict(send.call_args.args[0])
        document = format_html_summary_attachment(event)
        self.assertTrue(document.filename.startswith("Devin-"))
        self.assertIn(summary, document.content.decode())
        self.assertIn("Turn ended", document.content.decode())

    def test_hook_install_preserves_custom_settings_and_repeats_cleanly(self):
        path = self.root / ".config/devin/config.json"
        path.parent.mkdir(parents=True)
        custom = {"matcher": "", "hooks": [{"type": "command", "command": "existing-hook", "timeout": 9}]}
        path.write_text(json.dumps({"hooks": {"Stop": [custom]}, "permissions": {"keep": True}}))
        path.chmod(0o600)
        for changed in (True, False):
            result = next(r for r in install_detected_integrations(
                home=self.root, executable="/usr/bin/vibe-monitor", detections={"devin": True})
                          if r.provider == "devin")
            self.assertEqual(changed, result.changed)
            self.assertTrue(result.configured)
        data = json.loads(path.read_text())
        self.assertEqual(custom, data["hooks"]["Stop"][0])
        self.assertEqual({"keep": True}, data["permissions"])
        self.assertEqual(5, data["hooks"]["PermissionRequest"][-1]["hooks"][0]["timeout"])
        self.assertEqual(0o600, path.stat().st_mode & 0o777)

    def test_devin_is_outbound_only_without_a_reply_entry(self):
        from dataclasses import replace
        from vibe_monitor.config import FeishuBotConfig
        from vibe_monitor.notifiers.feishu import FeishuNotifier
        from vibe_monitor.feishu_reply import FeishuReplyBridge
        from test_feishu_routing import routing_config
        config = routing_config()
        config = replace(config, bots=config.bots + (FeishuBotConfig("devin", "cli_devin", "fixture-secret"),))

        notifier = FeishuNotifier(config)

        self.addCleanup(notifier.close)
        self.assertEqual({}, notifier._provider_notifiers["devin"]._reply_bridges)
        self.assertNotIn("devin-bridge", build_parser().format_help())
        with self.assertRaisesRegex(ValueError, "Unsupported reply provider"):
            FeishuReplyBridge(None, None, "cli_devin", (), provider="devin", submit=Mock())


if __name__ == "__main__":
    unittest.main()
