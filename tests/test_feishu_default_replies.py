from __future__ import annotations

import asyncio
import concurrent.futures
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from vibe_monitor.claude_channel import PENDING_REPLY_MESSAGE
from vibe_monitor.config import (
    AppConfig, ConfigValidationError, FeishuProjectConfig, NotificationConfig,
    load_config, project_routing_keys, save_config,
)
from vibe_monitor.feishu_reply import ReplyError
from vibe_monitor.model import AgentEvent, EventType, REPLY_EVENTS
from vibe_monitor.notifiers.feishu import FeishuNotifier, _create_channel
from test_codex_reply import THREAD_A, THREAD_B, incoming
from test_feishu_notifier import _FakeChannel
from test_feishu_routing import routing_config


class DefaultReplyTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"VIBE_MONITOR_STATE_DIR": str(self.folder)}))
        self.codex = self.enterContext(patch("vibe_monitor.notifiers.feishu.submit_codex_reply"))
        self.claude = self.enterContext(patch("vibe_monitor.notifiers.feishu.submit_claude_reply"))
        self.config = replace(
            routing_config(), codex_reply_all_projects=True,
            codex_reply_operator_open_ids=("ou_codex_owner",),
            claude_reply_all_project_groups=True,
            claude_reply_operator_open_ids=("ou_claude_owner",),
            claude_reply_default_enabled=True,
        )

        self.channels = {}
        self.notifier = self.make_notifier()

    def tearDown(self):
        self.notifier.close()


    def make_notifier(self):
        class Channel(_FakeChannel):
            async def send(self, recipient, payload, options):
                result = await super().send(recipient, payload, options)
                result.message_id = "om_" + uuid4().hex
                result.raw = {"data": {"chat_id": recipient if options.get("receive_id_type") == "chat_id" else "oc_dm"}}
                self.last_id = result.message_id
                return result

            async def reply(self, message, payload):
                return await self.send(message.chat_id, payload, {"receive_id_type": "chat_id"})

        def factory(config):
            self.channels[config.app_id] = Channel()
            return self.channels[config.app_id]

        notifier = FeishuNotifier(self.config, channel_factory=factory)
        notifier.start()
        return notifier

    def restart(self):
        self.notifier.close()
        self.notifier = self.make_notifier()

    def notify(self, provider="claude", thread=THREAD_A, project="/research/new", **kwargs):
        self.notifier.send(AgentEvent(provider, thread, EventType.RUN_COMPLETED, project=project, **kwargs))
        return self.channels["cli_test"].last_id

    def message(self, parent, **kwargs):
        fields = dict(chat_id="oc_dm", chat_type="p2p", mentioned_bot=False,
                      sender=SimpleNamespace(open_id="ou_owner", sender_type="user", is_bot=False))
        fields.update(kwargs)
        return incoming(parent, "om_" + uuid4().hex, **fields)

    def receive(self, message, app="cli_test"):
        asyncio.run(self.channels[app].handlers["message"](message))

    def test_default_option_is_separate_opt_in_and_needs_default_app_operator(self):
        self.assertFalse(routing_config().claude_reply_default_enabled)
        config = replace(self.config, bots=(), projects=(), codex_reply_all_projects=False,
                         codex_reply_operator_open_ids=(), claude_reply_all_project_groups=False,
                         claude_reply_operator_open_ids=())
        app = AppConfig(notifications=NotificationConfig(feishu=config))
        path = self.folder / "settings.toml"
        save_config(app, path)
        self.assertEqual(app, load_config(path, apply_environment=False))
        for operators in ((), ("bad",)):
            with self.assertRaisesRegex(ConfigValidationError, "默认机器人"):
                save_config(replace(app, notifications=replace(app.notifications,
                            feishu=replace(config, allowed_operator_open_ids=operators))), path)

    def test_interleaved_providers_keep_exact_sessions_dedup_and_existing_codex_state(self):
        inputs = []
        for provider in ("codex", "claude"):
            for thread in (THREAD_A, THREAD_B):
                mid = self.notify(provider, thread)
                inputs.append(self.message(mid))
        saved = json.loads((self.folder / "codex-default-reply-bindings.json").read_text())
        self.restart()
        self.assertEqual(saved, json.loads((self.folder / "codex-default-reply-bindings.json").read_text()))
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            list(pool.map(self.receive, inputs))
        for submit in (self.codex, self.claude):
            self.assertCountEqual([THREAD_A, THREAD_B], [c.args[0] for c in submit.call_args_list])
        self.assertEqual([], self.channels["cli_test"].sent)  # Success is silent.
        self.restart()
        for message in inputs:
            self.receive(message)
        self.assertEqual(2, self.codex.call_count)
        self.assertEqual(2, self.claude.call_count)
        for path in self.folder.glob('*bindings.json'):
            self.assertEqual(0o600, path.stat().st_mode & 0o777)
            for private in ("继续检查", "/research/new", "secret"):
                self.assertNotIn(private, path.read_text())

    def test_claude_attachment_and_card_bind_for_every_reply_lifecycle(self):
        for event_type in REPLY_EVENTS:
            self.notifier.send(AgentEvent("claude", THREAD_A, event_type,
                                         project="/research/new", summary="结果" * 300))
        bridge = self.notifier._reply_bridges["claude"]
        self.assertEqual(2 * len(REPLY_EVENTS), len(bridge._bindings))
        for mid in tuple(bridge._bindings):
            self.receive(self.message(mid))
        self.assertEqual(2 * len(REPLY_EVENTS), self.claude.call_count)
        before = len(bridge._bindings)
        for kind in (EventType.USER_ACTION_REQUIRED, EventType.RUN_FAILED):
            self.notifier.send(AgentEvent("claude", THREAD_A, kind, project="/research/new"))
        self.assertEqual(before, len(bridge._bindings))
        self.codex.assert_not_called()

    def test_wrong_chat_bot_operator_and_unsupported_text_cannot_submit(self):
        mid = self.notify()
        invalid = [
            self.message(mid, chat_id="oc_other"),
            self.message(mid, sender=SimpleNamespace(open_id="ou_claude_owner", sender_type="user", is_bot=False)),
            self.message(mid, sender=SimpleNamespace(open_id="ou_owner", sender_type="app", is_bot=True)),
            self.message(mid, resources=[object()]), self.message(mid, body_text="x" * 4001),
            self.message(mid, raw_content_type="image"),
        ]
        for message in invalid:
            self.receive(message)
        self.receive(incoming(mid, sender=SimpleNamespace(open_id="ou_claude_owner", sender_type="user", is_bot=False)), "cli_claude")
        self.codex.assert_not_called()
        self.claude.assert_not_called()

    def test_unknown_quotes_give_one_multi_provider_error_without_guessing(self):
        self.notify()
        channel = self.channels["cli_test"]
        for parent in (None, "om_old_unbound"):
            before = len(channel.sent)
            self.receive(self.message(parent))
            self.assertEqual(before + 1, len(channel.sent))
            self.assertIn("Codex 或 Claude", channel.sent[-1][1]["text"])
        self.codex.assert_not_called()
        self.claude.assert_not_called()

    def test_pending_claude_never_falls_back_to_codex_or_replays_and_feedback_stays_bound(self):
        mid = self.notify()
        self.claude.side_effect = ReplyError(PENDING_REPLY_MESSAGE)
        blocked = self.message(mid, body_text="同意，继续")
        self.receive(blocked)
        channel = self.channels["cli_test"]
        self.assertEqual(PENDING_REPLY_MESSAGE, channel.sent[-1][1]["text"])
        feedback = channel.last_id
        self.codex.assert_not_called()
        self.claude.side_effect = None
        self.restart()
        self.assertEqual(1, self.claude.call_count)
        self.receive(blocked)
        self.assertEqual(1, self.claude.call_count)
        self.receive(self.message(self.notify("codex", THREAD_B)))
        self.codex.assert_called_once()
        self.receive(self.message(feedback, body_text="重新发送的新指令"))
        self.assertEqual(2, self.claude.call_count)
        self.assertEqual((THREAD_A, project_routing_keys("/research/new")[0], "重新发送的新指令"),
                         self.claude.call_args.args[:3])

    def test_new_group_preserves_old_default_quotes_and_uses_claude_group_identity(self):
        old_mid = self.notify()
        self.config = replace(self.config, projects=self.config.projects + (FeishuProjectConfig("/research/new", "oc_new"),))
        self.restart()
        self.receive(self.message(old_mid))
        self.notifier.send(AgentEvent("claude", THREAD_A, EventType.RUN_COMPLETED, project="/research/new"))
        channel = self.channels["cli_claude"]
        self.assertEqual("oc_new", channel.sent[-1][0])
        self.receive(incoming(channel.last_id, chat_id="oc_new", sender=SimpleNamespace(
            open_id="ou_claude_owner", sender_type="user", is_bot=False)), "cli_claude")
        self.assertEqual(2, self.claude.call_count)
        self.codex.assert_not_called()

    def test_claude_default_alone_keeps_single_connection_and_sdk_quote_metadata(self):
        self.config = replace(self.config, bots=(), projects=(), codex_reply_all_projects=False,
                              claude_reply_all_project_groups=False)
        self.channels.clear()
        self.restart()
        self.assertEqual(["cli_test"], list(self.channels))
        bridge = self.notifier._reply_bridges["claude"]
        channel = _create_channel(self.config, reply_bridge=bridge)
        self.addCleanup(channel.stop)
        self.assertEqual(["ou_owner"], channel._config.policy.allow_from)
        self.assertEqual("allowlist", channel._config.policy.dm_policy)
        self.assertTrue(channel._config.inbound.include_raw)
        self.assertEqual(1, channel._config.safety.text_batch.max_messages)
        self.assertFalse(channel._config.safety.chat_queue.merge_while_busy)
        mid = self.notify()
        self.receive(self.message(None, raw={"parent_id": mid, "root_id": mid}))
        self.claude.assert_called_once()

    def test_default_group_requires_mention_and_never_accepts_private_reply(self):
        self.config = replace(self.config, receive_id_type="chat_id", receive_id="oc_default")
        self.restart()
        mid = self.notify()
        self.receive(self.message(mid))
        self.receive(self.message(mid, chat_id="oc_default", chat_type="group"))
        self.claude.assert_not_called()
        self.receive(self.message(mid, chat_id="oc_default", chat_type="group", mentioned_bot=True))
        self.claude.assert_called_once()

    def test_ambiguous_provider_binding_fails_closed(self):
        mid = self.notify()
        self.notifier._reply_bridges["codex"].bind(mid, THREAD_B, chat_id="oc_dm",
            project_key=project_routing_keys("/research/new")[0], chat_type="p2p")
        self.receive(self.message(mid))
        self.assertIn("多个 AI", self.channels["cli_test"].sent[-1][1]["text"])
        self.codex.assert_not_called()
        self.claude.assert_not_called()


if __name__ == "__main__":
    unittest.main()
