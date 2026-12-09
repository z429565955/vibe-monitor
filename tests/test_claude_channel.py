from __future__ import annotations

import asyncio
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from vibe_monitor.claude_channel import (
    ClaudeChannel, channel_path, close_session_channel, launch_claude, submit_claude_reply,
    observe_claude_hook, PENDING_REPLY_MESSAGE,
)
from vibe_monitor.config import (
    AppConfig, ConfigValidationError, NotificationConfig, load_config,
    project_routing_keys, save_config,
)
from vibe_monitor.feishu_reply import FeishuReplyBridge, ReplyError
from vibe_monitor.model import AgentEvent, EventType, REPLY_EVENTS
from vibe_monitor.notifiers.feishu import FeishuNotifier
from vibe_monitor.cli import _handle_hook
from test_codex_reply import THREAD_A, THREAD_B, incoming
from test_feishu_routing import routing_config
from test_feishu_notifier import _FakeChannel


class ClaudeReplyTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name)
        self.environment = patch.dict(os.environ, {
            "VIBE_MONITOR_RUNTIME_DIR": str(self.path),
            "VIBE_MONITOR_STATE_DIR": str(self.path / "state"),
            "CLAUDE_CODE_SESSION_ID": THREAD_A,
        })
        self.environment.start()
        self.addCleanup(self.directory.cleanup)
        self.addCleanup(self.environment.stop)

    def bridge(self, submit):
        return FeishuReplyBridge("/projects/qss", "oc_qss", "cli_claude", ("ou_claude_owner",),
                                 provider="claude", submit=submit)

    def message(self, parent="om_a", **changes):
        return incoming(parent, sender=SimpleNamespace(open_id="ou_claude_owner", sender_type="user", is_bot=False), **changes)

    def test_two_claude_targets_keep_independent_bindings_and_silent_persistent_dedup(self):
        submit = Mock()
        bridge = self.bridge(submit)
        bridge.bind("om_a", THREAD_A)
        bridge.bind("om_b", THREAD_B)
        self.assertIsNone(bridge.handle(self.message("om_b")))
        bridge = self.bridge(submit)
        self.assertIn("不会重复", bridge.handle(self.message("om_b"))[0])
        self.assertIsNone(bridge.handle(self.message("om_a", message_id="om_next")))
        self.assertEqual([THREAD_B, THREAD_A], [c.args[0] for c in submit.call_args_list])
        self.assertNotIn("继续检查", bridge.path.read_text())

    def test_claude_only_accepts_own_project_reply_events_and_operator(self):
        submit = Mock()
        bridge = self.bridge(submit)
        for event_type in REPLY_EVENTS:
            self.assertTrue(bridge.eligible(AgentEvent("claude", THREAD_A, event_type, project="/projects/qss"), "oc_qss"))
        for provider, project, kind in (("codex", "/projects/qss", EventType.RUN_COMPLETED),
                                       ("claude", "/projects/sda", EventType.RUN_COMPLETED),
                                       ("claude", "/projects/qss", EventType.RUN_STARTED)):
            self.assertFalse(bridge.eligible(AgentEvent(provider, THREAD_A, kind, project=project), "oc_qss"))
        bridge.bind("om_a", THREAD_A)
        for message in (incoming(), self.message(chat_id="oc_else"), self.message(mentioned_bot=False),
                        self.message(chat_type="p2p")):
            self.assertIsNone(bridge.handle(message))
        self.assertIn("Claude", bridge.handle(self.message("unknown"))[0])
        submit.assert_not_called()

    def test_trial_config_roundtrip_requires_bot_group_and_own_operator(self):
        config = replace(routing_config(), claude_reply_project="/projects/qss",
                         claude_reply_operator_open_ids=("ou_claude_owner",))
        app = AppConfig(notifications=NotificationConfig(feishu=config))
        destination = self.path / "config.toml"
        save_config(app, destination)
        self.assertEqual(app, load_config(destination, apply_environment=False))
        for changes in ({"claude_reply_project": "/other"}, {"claude_reply_operator_open_ids": ()},
                        {"claude_reply_operator_open_ids": ("bad",)}, {"bots": ()}):
            with self.assertRaises(ConfigValidationError):
                save_config(replace(app, notifications=replace(app.notifications, feishu=replace(config, **changes))), destination)

    def test_all_project_groups_roundtrip_requires_groups_bot_and_own_operator(self):
        config = replace(routing_config(), claude_reply_all_project_groups=True,
                         claude_reply_operator_open_ids=("ou_claude_owner",))
        app = AppConfig(notifications=NotificationConfig(feishu=config))
        destination = self.path / "config.toml"
        save_config(app, destination)
        self.assertEqual(app, load_config(destination, apply_environment=False))
        for changes in ({"projects": ()}, {"bots": ()}, {"claude_reply_operator_open_ids": ()}):
            with self.assertRaises(ConfigValidationError):
                save_config(replace(app, notifications=replace(app.notifications, feishu=replace(config, **changes))), destination)

    def test_group_expansion_keeps_old_bindings_and_rejects_cross_group_and_default_dm(self):
        self.bridge(Mock()).bind("om_a", THREAD_A)
        config = replace(routing_config(), claude_reply_all_project_groups=True,
                         claude_reply_operator_open_ids=("ou_claude_owner",))

        notifier = FeishuNotifier(config, channel_factory=lambda _: _FakeChannel())
        self.addCleanup(notifier.close)
        bridge = notifier._provider_notifiers["claude"]._reply_bridges["claude"]
        self.assertEqual({}, notifier._reply_bridges)
        bridge._submit = Mock()
        bridge.bind("om_sda", THREAD_B, chat_id="oc_sda", project_key=project_routing_keys("/projects/sda")[0])
        self.assertIsNone(bridge.handle(self.message(message_id="om_qss")))
        self.assertIsNone(bridge.handle(self.message("om_sda", chat_id="oc_sda", message_id="om_sda_reply")))
        for event_type in REPLY_EVENTS:
            self.assertTrue(bridge.eligible(AgentEvent("claude", THREAD_B, event_type, project="/projects/sda/subdir"), "oc_sda"))
        self.assertFalse(bridge.eligible(AgentEvent("claude", THREAD_A, EventType.RUN_COMPLETED, project="/other"), None))
        for message in (self.message("om_sda", message_id="om_wrong_group"),
                        self.message(chat_id="oc_unknown"), self.message(chat_type="p2p"), incoming()):
            bridge.handle(message)
        self.assertEqual([THREAD_A, THREAD_B], [c.args[0] for c in bridge._submit.call_args_list])

    def test_provider_bots_have_separate_bridges_and_claude_success_stays_quiet(self):
        config = replace(routing_config(), claude_reply_project="/projects/qss",
                         claude_reply_operator_open_ids=("ou_claude_owner",),
                         codex_reply_project="/projects/qss", codex_reply_operator_open_ids=("ou_codex_owner",))

        notifier = FeishuNotifier(config, channel_factory=lambda _: _FakeChannel())
        self.addCleanup(notifier.close)
        notifier.start()
        claude = notifier._provider_notifiers["claude"]
        codex = notifier._provider_notifiers["codex"]
        self.assertNotEqual(claude._reply_bridges["claude"].path, codex._reply_bridges["codex"].path)
        self.assertEqual(("ou_claude_owner",), claude._reply_bridges["claude"].operators)
        self.assertEqual({}, notifier._reply_bridges)
        bridge = claude._reply_bridges["claude"]
        bridge.bind("om_a", THREAD_A)
        bridge._submit = Mock()
        claude._channel.reply = AsyncMock()
        asyncio.run(claude._handle_reply_message(self.message()))
        bridge._submit.assert_called_once()
        claude._channel.reply.assert_not_called()

    def owner_result(self, channel, **changes):
        owner = {"kind": "interactive", "pid": channel.parent_pid,
                 "sessionId": channel.thread_id, "cwd": channel.project, "status": "idle"}
        owner.update(changes)
        return SimpleNamespace(stdout=json.dumps([owner]))

    def test_native_owner_and_project_checked_before_channel_write(self):
        channel = ClaudeChannel()
        self.addCleanup(channel.close)
        channel._initialized = True
        key = project_routing_keys(channel.project)[0]
        request = {"op": "reply", "session_id": THREAD_A, "project_key": key,
                   "text": "继续", "message_id": "om_a"}
        with patch("vibe_monitor.claude_channel.shutil.which", return_value="/bin/claude"), \
                patch("vibe_monitor.claude_channel.subprocess.run", return_value=self.owner_result(channel)) as run, \
                patch.object(channel, "_write") as write:
            channel._receive(request)
            self.assertEqual(["/bin/claude", "agents", "--json"], run.call_args.args[0])
            self.assertEqual("notifications/claude/channel", write.call_args.args[0]["method"])
            write.reset_mock()
            with self.assertRaises(ReplyError):
                channel._receive({**request, "project_key": "0" * 64})
            with self.assertRaises(ReplyError):
                channel._receive({**request, "session_id": THREAD_B})
            write.assert_not_called()

    def test_clear_changed_owner_or_unavailable_registry_never_delivers(self):
        for change in ({"sessionId": THREAD_B}, {"cwd": "/other"}, {"pid": -1}, {"kind": "background"}):
            channel = ClaudeChannel()
            channel._initialized = True
            with patch("vibe_monitor.claude_channel.shutil.which", return_value="/bin/claude"), \
                    patch("vibe_monitor.claude_channel.subprocess.run", return_value=self.owner_result(channel, **change)), \
                    patch.object(channel, "_write") as write:
                with self.assertRaises(ReplyError):
                    channel._verify_owner(project_routing_keys(channel.project)[0])
                self.assertTrue(channel._closed.is_set())
                write.assert_not_called()
        channel = ClaudeChannel()
        with patch("vibe_monitor.claude_channel.subprocess.run", side_effect=subprocess.TimeoutExpired("claude", 3)):
            with self.assertRaises(ReplyError):
                channel._verify_owner(project_routing_keys(channel.project)[0])

    def test_native_waiting_or_unknown_status_rejects_without_writing(self):
        channel = ClaudeChannel()
        self.addCleanup(channel.close)
        channel._initialized = True
        request = {"op": "reply", "session_id": THREAD_A,
                   "project_key": project_routing_keys(channel.project)[0], "text": "同意", "message_id": "om_a"}
        with patch("vibe_monitor.claude_channel.shutil.which", return_value="/bin/claude"), \
                patch("vibe_monitor.claude_channel.subprocess.run") as run, patch.object(channel, "_write") as write:
            for status in ("waiting", None, "unexpected"):
                run.return_value = self.owner_result(channel, status=status, waitingFor="private pending detail")
                with self.assertRaises(ReplyError) as error:
                    channel._receive(request)
                self.assertNotIn("private pending detail", str(error.exception))
            write.assert_not_called()
            run.return_value = self.owner_result(channel, status="busy")
            channel._receive(request)
            write.assert_called_once()

    def hook(self, channel, name, **fields):
        payload = {"hook_event_name": name, "session_id": channel.thread_id, "cwd": channel.project, **fields}
        observe_claude_hook(payload)
        return payload

    def pending_hook(self, channel):
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        def cleanup():
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=3)
        self.addCleanup(cleanup)
        channel._receive({"op": "attention", "session_id": channel.thread_id,
                          "project_key": project_routing_keys(channel.project)[0], "hook_pid": process.pid})
        return process

    def test_native_idle_after_manual_denial_releases_without_auto_replay(self):
        channel = ClaudeChannel()
        self.addCleanup(channel.close)
        channel._start()
        hook = self.pending_hook(channel)
        key = project_routing_keys(channel.project)[0]
        with patch("vibe_monitor.claude_channel.shutil.which", return_value="/bin/claude"), \
                patch("vibe_monitor.claude_channel.subprocess.run") as run, patch.object(channel, "_write") as write:
            # A blocking phone Hook takes precedence even over an idle registry.
            run.return_value = self.owner_result(channel, status="idle")
            with self.assertRaisesRegex(ReplyError, "未提交"):
                submit_claude_reply(THREAD_A, key, "rejected text", "om_old")
            hook.terminate()
            hook.wait(timeout=3)
            run.return_value = self.owner_result(channel, status="waiting")
            with self.assertRaisesRegex(ReplyError, "未提交"):
                submit_claude_reply(THREAD_A, key, "still awaiting native dialog", "om_still_waiting")
            write.assert_not_called()
            run.return_value = self.owner_result(channel, status="idle")
            submit_claude_reply(THREAD_A, key, "explicit new message", "om_resend")
            write.assert_called_once()
            self.assertEqual("explicit new message", write.call_args.args[0]["params"]["content"])
            self.assertEqual({}, channel._pending_hooks)

    def test_question_plan_permission_and_elicitation_register_only_hook_identity(self):
        channel = ClaudeChannel()
        with patch("vibe_monitor.claude_channel.send_request") as send:
            for hook, tool in (("PreToolUse", "AskUserQuestion"), ("PreToolUse", "ExitPlanMode"),
                               ("PermissionRequest", "Bash"), ("Elicitation", None)):
                self.hook(channel, hook, tool_name=tool, tool_input={"private": "do not transmit"})
                payload = send.call_args.args[0]
                self.assertEqual({"op", "session_id", "project_key", "hook_pid"}, set(payload))
                self.assertEqual(os.getpid(), payload["hook_pid"])
            self.assertEqual(4, send.call_count)
            for hook in ("PostToolUse", "PostToolUseFailure", "Stop", "UserPromptSubmit"):
                self.hook(channel, hook, tool_name="Bash", tool_input={})
            self.assertEqual(4, send.call_count)

    def test_parallel_phone_hooks_block_independently_then_busy_tool_accepts_followup(self):
        channel = ClaudeChannel()
        self.addCleanup(channel.close)
        channel._start()
        first, second = self.pending_hook(channel), self.pending_hook(channel)
        key = project_routing_keys(channel.project)[0]
        with patch("vibe_monitor.claude_channel.shutil.which", return_value="/bin/claude"), \
                patch("vibe_monitor.claude_channel.subprocess.run", return_value=self.owner_result(channel, status="busy")), \
                patch.object(channel, "_write") as write:
            self.hook(channel, "PostToolUse", tool_name="unrelated", tool_input={})
            with self.assertRaises(ReplyError):
                submit_claude_reply(THREAD_A, key, "pending", "om_first")
            first.terminate()
            first.wait(timeout=3)
            with self.assertRaises(ReplyError):
                submit_claude_reply(THREAD_A, key, "one still pending", "om_second")
            second.terminate()
            second.wait(timeout=3)
            write.assert_not_called()
            # Approved tool is still busy; no PostToolUse/Stop has occurred.
            submit_claude_reply(THREAD_A, key, "continue after running tool", "om_new")
            write.assert_called_once()

    def test_reused_hook_pid_is_not_mistaken_for_pending_approval(self):
        channel = ClaudeChannel()
        self.addCleanup(channel.close)
        channel._start()
        self.pending_hook(channel)
        key = project_routing_keys(channel.project)[0]
        with patch.object(channel, "_verify_owner"), \
                patch("vibe_monitor.claude_channel._hook_process_start", return_value="different-start-time"), \
                patch.object(channel, "_write") as write:
            submit_claude_reply(THREAD_A, key, "new message", "om_new")
            write.assert_called_once()
            self.assertEqual({}, channel._pending_hooks)

    def test_pending_hook_latches_before_observer_event(self):
        channel = ClaudeChannel()
        self.addCleanup(channel.close)
        channel._start()
        payload = {"hook_event_name": "PermissionRequest", "session_id": THREAD_A,
                   "cwd": channel.project, "tool_name": "Bash", "tool_input": {"command": "private"}}
        def event(_event, **_kwargs):
            self.assertTrue(channel._pending_hooks)
            with self.assertRaisesRegex(ReplyError, "未提交.*重新发送"):
                submit_claude_reply(THREAD_A, project_routing_keys(channel.project)[0], "同意", "om_pending")
        with patch("sys.stdin", io.StringIO(json.dumps(payload))), patch.object(channel, "_verify_owner"), \
                patch.object(channel, "_write") as write, patch("vibe_monitor.cli.send_event", side_effect=event):
            self.assertEqual(0, _handle_hook("claude", strict=True))
            write.assert_not_called()

    def test_pending_session_rejects_without_queue_while_other_session_succeeds_then_resend(self):
        first = ClaudeChannel()
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": THREAD_B}):
            second = ClaudeChannel()
        for channel in (first, second):
            self.addCleanup(channel.close)
            channel._start()
        key = project_routing_keys(first.project)[0]
        bridge = FeishuReplyBridge(first.project, "oc_qss", "cli_claude", ("ou_claude_owner",),
                                   provider="claude", submit=submit_claude_reply)
        bridge.bind("om_a", THREAD_A, project_key=key)
        bridge.bind("om_b", THREAD_B, project_key=key)
        hook = self.pending_hook(first)
        with patch.object(first, "_verify_owner"), patch.object(second, "_verify_owner"), \
                patch.object(first, "_write") as first_write, patch.object(second, "_write") as second_write:
            self.assertEqual(PENDING_REPLY_MESSAGE, bridge.handle(self.message())[0])
            first_write.assert_not_called()
            self.assertIsNone(bridge.handle(self.message("om_b", message_id="om_other")))
            second_write.assert_called_once()
            hook.terminate()
            hook.wait(timeout=3)
            first_write.assert_not_called()  # No deferred delivery after resolution.
            self.assertIn("不会重复", bridge.handle(self.message())[0])
            self.assertIsNone(bridge.handle(self.message(message_id="om_resend")))
            first_write.assert_called_once()

    def test_real_unix_socket_delivers_and_session_end_closes_without_text_logging(self):
        channel = ClaudeChannel()
        self.addCleanup(channel.close)
        channel._start()
        self.assertEqual(0o600, channel.path.stat().st_mode & 0o777)
        self.assertEqual(0o700, channel.path.parent.stat().st_mode & 0o777)
        with patch.object(channel, "_verify_owner"), patch.object(channel, "_write") as write:
            submit_claude_reply(THREAD_A, project_routing_keys(channel.project)[0], "hello", "om_a")
            self.assertEqual("hello", write.call_args.args[0]["params"]["content"])
            close_session_channel(THREAD_A)
            self.assertFalse(channel.path.exists())
            with self.assertRaisesRegex(ReplyError, "未连接"):
                submit_claude_reply(THREAD_A, "0" * 64, "hello", "om_b")
            write.assert_called_once()

    def test_duplicate_live_session_and_symlink_cannot_replace_endpoint(self):
        first = ClaudeChannel()
        self.addCleanup(first.close)
        first._start()
        second = ClaudeChannel()
        with self.assertRaisesRegex(ReplyError, "已有"):
            second._start()
        second.close()
        self.assertTrue(first.path.exists())
        first.close()
        first.path.symlink_to(self.path / "unused")
        with self.assertRaisesRegex(ReplyError, "符号链接"):
            ClaudeChannel()._start()

    def test_session_end_hook_invalidates_channel_before_normal_observer_event(self):
        channel = ClaudeChannel()
        self.addCleanup(channel.close)
        channel._start()
        payload = {"hook_event_name": "SessionEnd", "session_id": THREAD_A, "cwd": channel.project}
        def observed(_event, **_kwargs):
            self.assertFalse(channel.path.exists())
            return {"ok": True}
        with patch("sys.stdin", io.StringIO(json.dumps(payload))), \
                patch("vibe_monitor.cli.send_event", side_effect=observed):
            self.assertEqual(0, _handle_hook("claude", strict=True))

    def test_startup_keeps_normal_permissions_and_supports_explicit_resume(self):
        with patch("vibe_monitor.claude_channel.shutil.which", return_value="/bin/claude"), \
                patch("vibe_monitor.claude_channel.os.execv") as execute:
            launch_claude(["--", "--resume", THREAD_A])
            args = execute.call_args.args[1]
            self.assertEqual(["/bin/claude", "--resume", THREAD_A], args[:3])
            self.assertNotIn("--dangerously-skip-permissions", args)
            self.assertNotIn("--strict-mcp-config", args)
            self.assertIn("server:vibe-monitor", args)
            for forbidden in (["-p", "text"], ["--mcp-config=other"]):
                with self.assertRaises(ReplyError):
                    launch_claude(forbidden)

    def test_mcp_wire_capability_and_legacy_fallback_with_no_tools_or_approvals(self):
        process = subprocess.Popen([sys.executable, "-m", "vibe_monitor.cli", "claude-channel"],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            def request(value):
                process.stdin.write(json.dumps(value).encode() + b"\n")
                process.stdin.flush()
            def response():
                self.assertTrue(select.select([process.stdout], [], [], 3)[0])
                return json.loads(process.stdout.readline())
            request({"jsonrpc": "2.0", "id": 1, "method": "server/discover"})
            self.assertEqual(-32601, response()["error"]["code"])
            request({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}})
            result = response()["result"]
            self.assertEqual({"experimental": {"claude/channel": {}}}, result["capabilities"])
            request({"jsonrpc": "2.0", "method": "notifications/initialized"})
            request({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
            self.assertEqual([], response()["result"]["tools"])
            self.assertTrue(channel_path(THREAD_A).exists())
            process.stdin.close()
            self.assertEqual(0, process.wait(timeout=3))
            self.assertFalse(channel_path(THREAD_A).exists())
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            for stream in (process.stdin, process.stdout, process.stderr):
                stream.close()


if __name__ == "__main__":
    unittest.main()
