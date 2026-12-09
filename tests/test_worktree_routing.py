from __future__ import annotations

import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from vibe_monitor.claude_channel import ClaudeChannel
from vibe_monitor.codex_reply import submit_codex_reply
from vibe_monitor.config import FeishuProjectConfig, project_notification_keys, project_routing_keys
from vibe_monitor.feishu_reply import FeishuReplyBridge, ReplyError
from vibe_monitor.model import AgentEvent, EventType
from vibe_monitor.notifiers.feishu import FeishuNotifier
from test_codex_reply import THREAD_A, incoming
from test_feishu_notifier import _FakeChannel
from test_feishu_routing import routing_config


@unittest.skipUnless(shutil.which("git"), "Git required for real worktree routing checks")
class WorktreeRoutingTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"VIBE_MONITOR_STATE_DIR": str(self.folder / "state")}))
        self.main = self.folder / "repos" / "deep" / "主项目"
        self.main.mkdir(parents=True)
        self.git(self.main, "init", "-q")
        # Only this disposable test repository is committed; no user repo is written.
        self.git(self.main, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "fixture")
        self.worktree = self.folder / "wt"
        self.git(self.main, "worktree", "add", "--detach", "-q", str(self.worktree))
        self.child = self.worktree / "实验 子目录"
        self.child.mkdir()
        self.config = replace(routing_config(), projects=(FeishuProjectConfig(str(self.main), "oc_main"),))

    def git(self, path, *args):
        environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        return subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull, "-C", str(path), *args], capture_output=True,
                              text=True, check=True, env=environment).stdout

    def test_linked_directory_and_descendant_inherit_main_without_changing_identity(self):
        main_key = project_routing_keys(str(self.main))[0]
        for path in (self.worktree, self.child):
            self.assertEqual("oc_main", self.config.project_chat(str(path)))
            keys = project_notification_keys(str(path))
            self.assertEqual("oc_main", self.config.project_chat_from_keys(keys))
            self.assertEqual(project_routing_keys(str(path))[0], keys[0])
            self.assertIn(main_key, keys)
            self.assertNotIn(main_key, project_routing_keys(str(path)))

    def test_direct_worktree_and_nested_routes_override_a_deeper_main_root(self):
        config = replace(self.config, projects=self.config.projects + (
            FeishuProjectConfig(str(self.worktree), "oc_worktree"),
            FeishuProjectConfig(str(self.child), "oc_child"),
        ))
        for path, expected in ((self.worktree, "oc_worktree"), (self.child, "oc_child")):
            self.assertEqual(expected, config.project_chat(str(path)))
            self.assertEqual(expected, config.project_chat_from_keys(project_notification_keys(str(path))))
        with patch("vibe_monitor.config.subprocess.run", side_effect=AssertionError("Git should not be needed")):
            self.assertEqual("oc_child", config.project_chat(str(self.child)))

    def test_completion_setting_inherits_main_for_new_and_saved_worktrees(self):
        config = replace(self.config, projects=(
            FeishuProjectConfig(str(self.main), "oc_main", False),
        ))
        keys = project_notification_keys(str(self.child))
        self.assertFalse(config.completion_enabled_from_keys(keys))
        # A route saved by automatic group creation still follows its main project.
        config = replace(config, projects=config.projects + (
            FeishuProjectConfig(str(self.worktree), "oc_worktree"),
        ))
        self.assertFalse(config.completion_enabled_from_keys(keys))
        config = replace(config, projects=config.projects[:-1] + (
            FeishuProjectConfig(str(self.worktree), "oc_worktree", True),
        ))
        self.assertTrue(config.completion_enabled_from_keys(keys))
        self.assertFalse(config.completion_enabled_from_keys(project_notification_keys(str(self.main))))

    def test_standalone_repositories_non_git_and_unmapped_main_keep_default(self):
        other = self.folder / "主项目-copy"
        other.mkdir()
        self.git(other, "init", "-q")
        plain = self.folder / "plain"
        plain.mkdir()
        for path in (other, plain, self.folder / "missing"):
            self.assertIsNone(self.config.project_chat(str(path)))
        self.assertEqual((), project_notification_keys("relative"))
        unmapped = replace(self.config, projects=(FeishuProjectConfig(str(other), "oc_other"),))
        self.assertIsNone(unmapped.project_chat(str(self.child)))

    def test_new_and_moved_worktrees_are_discovered_without_cached_configuration(self):
        added = self.folder / "新增 分支"
        self.git(self.main, "worktree", "add", "--detach", "-q", str(added))
        self.assertEqual("oc_main", self.config.project_chat(str(added)))
        moved = self.folder / "迁移后的分支"
        self.git(self.main, "worktree", "move", str(added), str(moved))
        self.assertEqual("oc_main", self.config.project_chat(str(moved)))
        self.assertIsNone(self.config.project_chat(str(added)))

    def test_null_delimited_paths_and_symlinks_resolve_the_registered_worktree(self):
        added = self.folder / "带空格\n换行"
        self.git(self.main, "worktree", "add", "--detach", "-q", str(added))
        alias = self.folder / "alias"
        alias.symlink_to(added, target_is_directory=True)
        self.assertEqual("oc_main", self.config.project_chat(str(alias)))
        self.assertEqual("oc_main", self.config.project_chat(str(added)))

    def test_inherited_git_environment_cannot_redirect_an_unrelated_project(self):
        other = self.folder / "unrelated"
        other.mkdir()
        with patch.dict(os.environ, {"GIT_DIR": str(self.main / ".git"),
                                    "GIT_WORK_TREE": str(self.worktree),
                                    "GIT_COMMON_DIR": str(self.main / ".git")}):
            self.assertIsNone(self.config.project_chat(str(other)))
            self.assertEqual("oc_main", self.config.project_chat(str(self.child)))

    def test_git_failure_is_visible_and_keeps_directory_default_behavior(self):
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("git", 2)):
            with patch("vibe_monitor.config.subprocess.run", side_effect=error), self.assertLogs(level="WARNING"):
                self.assertEqual(project_routing_keys(str(self.child)), project_notification_keys(str(self.child)))
        for stdout, code, stderr in (("broken", 0, ""), ("worktree relative\0\0", 0, ""),
                                      ("", 128, "permission denied"),
                                      ("", 128, "fatal: not a git repository: /private/broken.git")):
            result = SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)
            with patch("vibe_monitor.config.subprocess.run", return_value=result), self.assertLogs(level="WARNING"):
                self.assertIsNone(self.config.project_chat(str(self.child)))
        bare = f"worktree {self.main}\0bare\0\0worktree {self.worktree}\0HEAD abc\0\0"
        with patch("vibe_monitor.config.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=bare)):
            self.assertIsNone(self.config.project_chat(str(self.child)))

    def test_notifications_attachments_attention_and_replies_share_route_not_identity(self):
        channels = {}
        def factory(config):
            channel = _FakeChannel()
            channel.reply = Mock()
            channels[config.app_id] = channel
            return channel

        config = replace(self.config, claude_reply_all_project_groups=True,
                         claude_reply_operator_open_ids=("ou_claude_owner",),
                         codex_reply_all_projects=True, codex_reply_operator_open_ids=("ou_codex_owner",))
        notifier = FeishuNotifier(config, channel_factory=factory)
        self.addCleanup(notifier.close)
        notifier.start()
        for provider, operator in (("claude", "ou_claude_owner"), ("codex", "ou_codex_owner")):
            owner = notifier._provider_notifiers[provider]
            bridge = owner._reply_bridges[provider]
            bridge._submit = Mock()
            notifier.send(AgentEvent(provider, THREAD_A, EventType.RUN_COMPLETED,
                                     project=str(self.child), summary="结果" * 300))
            channel = channels["cli_" + provider]
            self.assertEqual(["oc_main", "oc_main"], [item[0] for item in channel.sent])
            self.assertIn(self.child.name, json.dumps(channel.sent[-1][1], ensure_ascii=False))
            message = incoming("message-1", chat_id="oc_main", sender=SimpleNamespace(
                open_id=operator, sender_type="user", is_bot=False))
            asyncio.run(owner._handle_reply_message(message))
            self.assertEqual(project_routing_keys(str(self.child))[0], bridge._submit.call_args.args[1])
            channel.reply.assert_not_called()
        notifier.send(AgentEvent("claude", THREAD_A, EventType.USER_ACTION_REQUIRED,
                                 project=str(self.child), summary="Claude needs your answer"))
        self.assertEqual("oc_main", channels["cli_claude"].sent[-1][0])
        self.assertIn("原 AI 客户端", json.dumps(channels["cli_claude"].sent[-1][1], ensure_ascii=False))

    def test_same_repository_does_not_authorize_reply_to_a_different_worktree(self):
        client = Mock()
        client.request.return_value = {"thread": {"id": THREAD_A, "cwd": str(self.child)}}
        with patch("vibe_monitor.codex_reply.CodexQueueClient") as factory:
            factory.return_value.__enter__.return_value = client
            with self.assertRaisesRegex(ReplyError, "项目已变化"):
                submit_codex_reply(THREAD_A, project_routing_keys(str(self.main))[0], "hello", "om_test")
        self.assertEqual(1, client.request.call_count)
        channel = object.__new__(ClaudeChannel)
        channel.project = str(self.child)
        with patch("vibe_monitor.claude_channel.shutil.which", return_value="claude"):
            with self.assertRaisesRegex(ReplyError, "项目校验失败"):
                channel._verify_owner(project_routing_keys(str(self.main))[0])
        restricted = FeishuReplyBridge(str(self.main), "oc_main", "cli_claude", ("ou_owner",),
                                      provider="claude", submit=Mock())
        self.assertFalse(restricted.eligible(AgentEvent("claude", THREAD_A, EventType.RUN_COMPLETED,
                                                      project=str(self.child)), "oc_main"))

    def test_old_default_quote_survives_new_main_group_inheritance(self):
        channels = {}
        class Channel(_FakeChannel):
            async def send(self, recipient, payload, options):
                result = await super().send(recipient, payload, options)
                result.message_id = "om_" + uuid4().hex
                result.raw = {"data": {"chat_id": recipient if options.get("receive_id_type") == "chat_id" else "oc_dm"}}
                self.last_id = result.message_id
                return result
        def factory(config):
            channels[config.app_id] = Channel()
            return channels[config.app_id]

        config = replace(self.config, projects=(), claude_reply_default_enabled=True)
        event = AgentEvent("claude", THREAD_A, EventType.RUN_COMPLETED, project=str(self.child))
        with patch("vibe_monitor.notifiers.feishu.submit_claude_reply") as submit:
            notifier = FeishuNotifier(config, channel_factory=factory)
            notifier.start()
            try:
                notifier.send(event)
                old_id = channels["cli_test"].last_id
            finally:
                notifier.close()
            config = replace(config, projects=self.config.projects, claude_reply_all_project_groups=True,
                             claude_reply_operator_open_ids=("ou_claude_owner",))
            notifier = FeishuNotifier(config, channel_factory=factory)
            self.addCleanup(notifier.close)
            notifier.start()
            old_reply = incoming(old_id, chat_id="oc_dm", chat_type="p2p", mentioned_bot=False,
                                 sender=SimpleNamespace(open_id="ou_owner", sender_type="user", is_bot=False))
            asyncio.run(notifier._handle_reply_message(old_reply))
            notifier.send(event)
            self.assertEqual("oc_main", channels["cli_claude"].sent[-1][0])
            new_reply = incoming(channels["cli_claude"].last_id, "om_new", chat_id="oc_main",
                                 sender=SimpleNamespace(open_id="ou_claude_owner", sender_type="user", is_bot=False))
            asyncio.run(notifier._provider_notifiers["claude"]._handle_reply_message(new_reply))
            self.assertEqual([THREAD_A, THREAD_A], [call.args[0] for call in submit.call_args_list])
            self.assertTrue(all(call.args[1] == project_routing_keys(str(self.child))[0] for call in submit.call_args_list))


if __name__ == "__main__":
    unittest.main()
