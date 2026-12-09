from __future__ import annotations

import asyncio
import concurrent.futures
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import socketserver
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from vibe_monitor.config import (
    AppConfig, ConfigValidationError, FeishuProjectConfig, NotificationConfig,
    load_config, project_notification_keys, project_routing_keys, save_config,
)
from vibe_monitor.model import AgentEvent, EventType
from vibe_monitor.notifiers.base import NotificationError
from vibe_monitor.notifiers.feishu import FeishuNotifier, _create_channel
from vibe_monitor.notifiers.feishu_worktrees import ensure_worktree_chat, worktree_needing_chat
from vibe_monitor.transport import Endpoint
from test_codex_reply import THREAD_A, incoming
from test_feishu_notifier import _FakeChannel
from test_feishu_routing import routing_config
import test_worktree_routing as routing


@unittest.skipUnless(shutil.which("git"), "Git required for real worktree group checks")
class WorktreeGroupTests(unittest.TestCase):
    git = routing.WorktreeRoutingTests.git

    def setUp(self):
        routing.WorktreeRoutingTests.setUp(self)
        self.path = self.folder / "config.toml"
        self.enterContext(patch.dict(os.environ, {"VIBE_MONITOR_CONFIG": str(self.path)}))
        self.config = replace(self.config, auto_worktree_groups=True,
                              codex_reply_all_projects=True, codex_reply_operator_open_ids=("ou_codex_owner",),
                              claude_reply_all_project_groups=True, claude_reply_operator_open_ids=("ou_claude_owner",))
        self.original = AppConfig(notifications=NotificationConfig(feishu=self.config))
        save_config(self.original, self.path)

        self.channels = {}
        self.creator = self.enterContext(patch("vibe_monitor.notifiers.feishu.ensure_worktree_chat", return_value="oc_worktree"))

    def factory(self, config):
        channel = _FakeChannel()
        channel.client = Mock()
        channel.update_policy = Mock()
        channel.reply = AsyncMock()
        self.channels[config.app_id] = channel
        return channel

    def notifier(self, config=None):
        notifier = FeishuNotifier(config or self.config, channel_factory=self.factory)
        self.addCleanup(notifier.close)
        notifier.start()
        return notifier

    def event(self, provider="claude", path=None, **kwargs):
        return AgentEvent(provider, THREAD_A, EventType.RUN_COMPLETED,
                          project=str(path or self.child), **kwargs)

    def test_only_registered_linked_worktrees_of_configured_main_are_created(self):
        keys = project_notification_keys(str(self.child))
        self.assertEqual(self.worktree, worktree_needing_chat(self.config, keys))
        self.assertIsNone(worktree_needing_chat(replace(self.config, auto_worktree_groups=False), keys))
        self.assertIsNone(worktree_needing_chat(replace(self.config, projects=()), keys))
        self.assertIsNone(worktree_needing_chat(self.config, project_notification_keys(str(self.main))))
        for path in (self.worktree, self.child):
            configured = replace(self.config, projects=self.config.projects + (FeishuProjectConfig(str(path), "oc_explicit"),))
            self.assertIsNone(worktree_needing_chat(configured, keys))

    def test_worktree_nested_under_main_also_gets_its_own_group(self):
        nested = self.main / "nested"
        self.git(self.main, "worktree", "add", "--detach", "-q", str(nested))
        self.assertEqual(nested, worktree_needing_chat(self.config, project_notification_keys(str(nested))))

    def test_concurrent_providers_create_once_persist_and_reuse_after_restart(self):
        notifier = self.notifier()
        events = [self.event(provider) for provider in ("claude", "codex") * 4]
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            list(executor.map(notifier.send, events))
        self.creator.assert_called_once()
        saved = load_config(self.path)
        self.assertEqual("oc_worktree", saved.notifications.feishu.project_chat(str(self.child)))
        self.assertEqual("oc_main", saved.notifications.feishu.project_chat(str(self.main)))
        self.assertEqual(self.original.notifications.desktop, saved.notifications.desktop)
        self.assertEqual(0o600, self.path.stat().st_mode & 0o777)
        notifier.close()
        reloaded = self.notifier(saved.notifications.feishu)
        reloaded.send(self.event())
        self.creator.assert_called_once()
        self.assertEqual("oc_worktree", self.channels["cli_claude"].sent[-1][0])

    def test_two_worktrees_receive_separate_groups_and_unmatched_uses_default(self):
        second = self.folder / "another"
        self.git(self.main, "worktree", "add", "--detach", "-q", str(second))
        self.creator.side_effect = ["oc_first", "oc_second"]
        notifier = self.notifier()
        notifier.send(self.event())
        notifier.send(self.event(path=second))
        notifier.send(self.event(path=self.main))
        notifier.send(self.event(path=self.folder / "unmapped"))
        self.assertEqual(["oc_first", "oc_second", "oc_main"], [item[0] for item in self.channels["cli_claude"].sent])
        self.assertEqual(self.config.receive_id, self.channels["cli_test"].sent[-1][0])

    def test_first_attention_creates_worktree_group_and_uses_provider_bot(self):
        notifier = self.notifier()
        for provider in ("claude", "codex"):
            notifier.send(AgentEvent(provider, THREAD_A, EventType.USER_ACTION_REQUIRED,
                                     project=str(self.child), summary="Needs input"))
            target, payload, _ = self.channels["cli_" + provider].sent[-1]
            self.assertEqual("oc_worktree", target)
            rendered = json.dumps(payload, ensure_ascii=False)
            self.assertIn("原 AI 客户端", rendered)
            self.assertNotIn("approval_id", rendered)
            self.assertNotIn(str(self.folder), rendered)
        self.creator.assert_called_once()


    def test_new_group_policy_and_quote_bindings_use_actual_worktree_session(self):
        notifier = self.notifier()
        for provider in ("claude", "codex"):
            owner = notifier._provider_notifiers[provider]
            bridge = owner._reply_bridges[provider]
            bridge._submit = Mock()
            notifier.send(self.event(provider))
            message = incoming("message-1", chat_id="oc_worktree", sender=SimpleNamespace(
                open_id=f"ou_{provider}_owner", sender_type="user", is_bot=False))
            asyncio.run(owner._handle_reply_message(message))
            self.assertEqual((THREAD_A, project_routing_keys(str(self.child))[0]), bridge._submit.call_args.args[:2])
            self.channels[f"cli_{provider}"].reply.assert_not_called()
            self.channels[f"cli_{provider}"].update_policy.assert_called_with(
                group_policy="allowlist", group_allowlist=["oc_main", "oc_worktree"])
            wrong = incoming("message-1", "om_wrong", chat_id="oc_main", sender=message.sender)
            asyncio.run(owner._handle_reply_message(wrong))
            self.assertEqual(1, bridge._submit.call_count)
        sdk_channel = _create_channel(notifier._provider_notifiers["claude"]._config,
                                      reply_bridge=bridge)
        sdk_channel.update_policy(group_policy="allowlist", group_allowlist=["oc_main", "oc_worktree"])
        self.assertEqual(["oc_main", "oc_worktree"], sdk_channel.get_policy().group_allowlist)

    def test_old_parent_group_quote_still_targets_original_worktree(self):
        notifier = self.notifier()
        owner = notifier._provider_notifiers["claude"]
        bridge = owner._reply_bridges["claude"]
        bridge.bind("om_old_parent", THREAD_A, chat_id="oc_main", project_key=project_routing_keys(str(self.child))[0])
        bridge._submit = Mock()
        notifier.send(self.event())
        message = incoming("om_old_parent", chat_id="oc_main", sender=SimpleNamespace(
            open_id="ou_claude_owner", sender_type="user", is_bot=False))
        asyncio.run(owner._handle_reply_message(message))
        bridge._submit.assert_called_once()
        self.assertEqual(THREAD_A, bridge._submit.call_args.args[0])

    def test_creation_failure_never_sends_to_parent_or_default(self):
        self.creator.side_effect = NotificationError("missing create scope")
        notifier = self.notifier()
        with self.assertRaisesRegex(NotificationError, "create scope"):
            notifier.send(self.event())
        self.assertTrue(all(not channel.sent for channel in self.channels.values()))
        self.assertEqual(self.original, load_config(self.path))

    def test_save_failure_keeps_route_disabled_and_visible_until_recovered(self):
        notifier = self.notifier()
        with patch("vibe_monitor.notifiers.feishu.save_config", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                notifier.send(self.event())
        self.assertTrue(all(not channel.sent for channel in self.channels.values()))
        self.assertEqual(self.original, load_config(self.path))
        notifier.send(self.event())
        self.assertEqual("oc_worktree", self.channels["cli_claude"].sent[-1][0])

    def test_concurrent_settings_edit_is_not_overwritten_by_created_route(self):
        notifier = self.notifier()
        changed = replace(self.original, notifications=replace(self.original.notifications, completion_delay_seconds=9))
        def create(*args):
            save_config(changed, self.path)
            return "oc_worktree"
        self.creator.side_effect = create
        with self.assertRaisesRegex(ConfigValidationError, "配置已更新"):
            notifier.send(self.event())
        self.assertEqual(changed, load_config(self.path))
        self.assertTrue(all(not channel.sent for channel in self.channels.values()))

    def test_stale_settings_cannot_remove_an_automatically_added_route(self):
        self.notifier().send(self.event())
        latest = load_config(self.path)
        with self.assertRaisesRegex(ConfigValidationError, "配置已更新"):
            save_config(self.original, self.path, expected=self.original)
        self.assertEqual(latest, load_config(self.path))

    def test_new_explicit_subdirectory_route_wins_before_automatic_creation(self):
        notifier = self.notifier()
        changed = replace(self.config, projects=self.config.projects + (FeishuProjectConfig(str(self.child), "oc_manual"),))
        save_config(replace(self.original, notifications=NotificationConfig(feishu=changed)), self.path)
        notifier.send(self.event())
        self.creator.assert_not_called()
        self.assertEqual("oc_manual", self.channels["cli_claude"].sent[-1][0])

    def test_config_roundtrip_requires_human_owner_and_preserves_opt_out(self):
        self.assertTrue(load_config(self.path).notifications.feishu.auto_worktree_groups)
        bad = replace(self.config, allowed_operator_open_ids=())
        with self.assertRaises(ConfigValidationError):
            save_config(replace(self.original, notifications=NotificationConfig(feishu=bad)), self.path)
        config = replace(self.config, auto_worktree_groups=False)
        notifier = self.notifier(config)
        notifier.send(self.event())
        self.creator.assert_not_called()
        self.assertEqual("oc_main", self.channels["cli_claude"].sent[-1][0])


class WorktreeChatApiTests(unittest.TestCase):
    def setUp(self):
        self.config = routing_config()
        self.root = Path("/private/research/" + "长名称" * 30)
        self.marker = "Vibe Monitor worktree " + project_routing_keys(str(self.root))[0]
        self.calls = []
        self.list_data = {"items": [], "has_more": False}
        self.details = {"owner_id": "ou_owner", "chat_type": "private", "user_count": "1", "bot_count": "3"}
        self.client = Mock()
        self.client.request.side_effect = self.request

    def request(self, request):
        self.calls.append(request)
        if request.uri.endswith("/members"):
            data = {"invalid_id_list": [], "not_existed_id_list": [], "pending_approval_id_list": []}
        elif request.http_method.name == "POST":
            data = {"chat_id": "oc_created"}
        elif request.uri == "/open-apis/im/v1/chats":
            data = self.list_data
        else:
            data = self.details
        return SimpleNamespace(success=lambda: True, raw=SimpleNamespace(content=json.dumps({"code": 0, "data": data}).encode()))

    def test_create_invites_only_configured_operators_bots_and_hides_full_path(self):
        self.assertEqual("oc_created", ensure_worktree_chat(self.client, self.config, self.root))
        create = next(req for req in self.calls if req.http_method.name == "POST")
        self.assertEqual(["ou_owner"], create.body["user_id_list"])
        self.assertEqual(["cli_codex", "cli_claude"], create.body["bot_id_list"])
        self.assertEqual("private", create.body["chat_type"])
        self.assertLessEqual(len(create.body["name"]), 60)
        self.assertEqual(self.marker, create.body["description"])
        self.assertNotIn("/private", json.dumps(create.body))
        self.assertLessEqual(len(dict(create.queries)["uuid"]), 50)
        self.assertEqual("true", dict(create.queries)["set_bot_manager"])

    def test_recovery_reuses_exact_marker_without_creating_again(self):
        self.list_data["items"] = [{"chat_id": "oc_existing", "description": self.marker}]
        self.assertEqual("oc_existing", ensure_worktree_chat(self.client, self.config, self.root))
        self.assertFalse(any(req.http_method.name == "POST" and req.uri.endswith("/chats") for req in self.calls))
        self.assertEqual({"id_list": ["cli_codex", "cli_claude"]}, self.calls[-1].body)

    def test_same_name_is_not_a_group_identity(self):
        self.list_data["items"] = [{"chat_id": "oc_other", "name": self.root.name, "description": "unrelated"}]
        self.assertEqual("oc_created", ensure_worktree_chat(self.client, self.config, self.root))

    def test_ambiguous_marker_or_incomplete_membership_is_rejected(self):
        self.list_data["items"] = [{"chat_id": chat, "description": self.marker} for chat in ("oc_a", "oc_b")]
        with self.assertRaisesRegex(NotificationError, "Multiple"):
            ensure_worktree_chat(self.client, self.config, self.root)
        self.list_data["items"] = []
        for key, value in (("user_count", "0"), ("owner_id", "ou_stranger"), ("chat_type", "public")):
            before = self.details[key]
            self.details[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(NotificationError, "incomplete"):
                ensure_worktree_chat(self.client, self.config, self.root)
            self.details[key] = before

    def test_api_error_contains_code_but_not_response_secrets(self):
        self.client.request.side_effect = None
        self.client.request.return_value = SimpleNamespace(success=lambda: False, code=99991672, msg="private-token")
        with self.assertRaisesRegex(NotificationError, "99991672") as error:
            ensure_worktree_chat(self.client, self.config, self.root)
        self.assertNotIn("private-token", str(error.exception))

    def test_invalid_pagination_does_not_create_a_duplicate(self):
        self.list_data = {"items": [], "has_more": True}
        with self.assertRaisesRegex(NotificationError, "page token"):
            ensure_worktree_chat(self.client, self.config, self.root)
        self.assertEqual(1, len(self.calls))


if __name__ == "__main__":
    unittest.main()
