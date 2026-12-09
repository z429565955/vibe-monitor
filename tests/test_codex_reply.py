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
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from vibe_monitor.codex_reply import (
    CodexQueueClient, submit_codex_reply,
)
from vibe_monitor.feishu_reply import FeishuReplyBridge, ReplyError
from vibe_monitor.config import AppConfig, ConfigValidationError, FeishuProjectConfig, NotificationConfig, load_config, project_routing_keys, save_config
from vibe_monitor.model import AgentEvent, EventType
from vibe_monitor.notifiers.feishu import FeishuNotifier, _create_channel
from test_feishu_routing import routing_config
from test_feishu_notifier import _FakeChannel


THREAD_A = "01a17b09-dc12-7ec3-8eed-3bb743f78a6d"
THREAD_B = "01a17b09-bc32-70a2-93b0-81354a39ae6e"


def incoming(parent="om_a", message_id="om_in", **changes):
    value = SimpleNamespace(
        chat_id="oc_qss", chat_type="group", mentioned_bot=True,
        sender=SimpleNamespace(open_id="ou_codex_owner", sender_type="user", is_bot=False),
        raw_content_type="text", resources=[], body_text="继续检查", message_id=message_id,
        reply_to_message_id=parent, raw={},
    )
    for key, item in changes.items():
        setattr(value, key, item)
    return value


class CodexReplyTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "bindings.json"
        self.submissions = []
        self.bridge = self.make_bridge()

    def tearDown(self):
        self.directory.cleanup()

    def make_bridge(self):
        return FeishuReplyBridge(
            "/projects/qss", "oc_qss", "cli_codex", ("ou_codex_owner",), path=self.path, provider="codex",
            submit=lambda *args: self.submissions.append(args),
        )

    def test_quote_routes_two_conversations_independently_and_survives_restart(self):
        self.bridge.bind("om_a", THREAD_A)
        self.bridge.bind("om_b", THREAD_B)
        self.bridge = self.make_bridge()
        self.bridge.handle(incoming("om_b", "om_1"))
        self.bridge.handle(incoming("om_a", "om_2"))
        self.assertEqual([THREAD_B, THREAD_A], [args[0] for args in self.submissions])
        raw = self.path.read_text()
        self.assertNotIn("继续检查", raw)
        self.assertNotIn("/projects/qss", raw)
        self.assertEqual(0o600, self.path.stat().st_mode & 0o777)

    def test_only_the_explicit_group_human_and_mention_can_submit(self):
        self.bridge.bind("om_a", THREAD_A)
        for changes in (
            {"chat_id": "oc_other"}, {"chat_type": "p2p"}, {"mentioned_bot": False},
            {"sender": SimpleNamespace(open_id="ou_other", sender_type="user", is_bot=False)},
            {"sender": SimpleNamespace(open_id="ou_codex_owner", sender_type="bot", is_bot=True)},
            {"sender": SimpleNamespace(open_id="ou_codex_owner", sender_type=None, is_bot=False)},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(self.bridge.handle(incoming(**changes)))
        self.assertEqual([], self.submissions)

    def test_missing_and_unknown_quotes_are_not_guessed(self):
        self.bridge.bind("om_a", THREAD_A)
        for parent in (None, "om_other"):
            result = self.bridge.handle(incoming(parent))
            self.assertIn("没有对应会话", result[0])
        self.assertEqual([], self.submissions)

    def test_old_quotes_and_dedup_survive_new_messages_and_restart(self):
        started = 2_000_000_000
        with patch("vibe_monitor.feishu_reply.time.time", return_value=started):
            self.bridge.bind("om_a", THREAD_A)
            self.assertIsNone(self.bridge.handle(incoming(message_id="om_old_input")))
        with patch("vibe_monitor.feishu_reply.time.time", return_value=started + 3650 * 86400):
            self.bridge.bind("om_b", THREAD_B)
            self.bridge = self.make_bridge()
            self.assertIn("不会重复", self.bridge.handle(incoming(message_id="om_old_input"))[0])
            self.assertIsNone(self.bridge.handle(incoming(message_id="om_new_input")))
        self.assertEqual([THREAD_A, THREAD_A], [args[0] for args in self.submissions])
        self.assertEqual(["om_old_input", "om_new_input"], [args[3] for args in self.submissions])

    def test_large_history_keeps_old_bindings_and_dedup_across_save_and_restart(self):
        self.bridge.bind("om_a", THREAD_A)
        # Simulate an existing history larger than the old 1000-entry/512-KiB
        # limits without thousands of redundant disk writes in the fixture.
        raw = json.loads(self.path.read_text())
        raw["bindings"].update({
            f"om_{i:032x}": [THREAD_B, 2_000_000_000 + i, "oc_qss", project_routing_keys("/projects/qss")[0], "group"]
            for i in range(6000)
        })
        raw["attempted"] = {f"om_in_{i:032x}": 2_000_000_000 + i for i in range(6000)}
        self.path.write_text(json.dumps(raw))
        self.assertGreater(self.path.stat().st_size, 512 * 1024)
        self.bridge = self.make_bridge()
        self.bridge.bind("om_latest", THREAD_B)
        self.bridge = self.make_bridge()
        self.assertIn("不会重复", self.bridge.handle(incoming(message_id=f"om_in_{0:032x}"))[0])
        self.assertIsNone(self.bridge.handle(incoming()))
        self.assertIsNone(self.bridge.handle(incoming(f"om_{0:032x}", "om_new_input")))
        self.assertEqual([THREAD_A, THREAD_B], [args[0] for args in self.submissions])
        saved = json.loads(self.path.read_text())
        self.assertEqual(6002, len(saved["bindings"]))
        self.assertEqual(6002, len(saved["attempted"]))

    def test_topic_root_quote_uses_raw_parent_when_sdk_omits_reply_ref(self):
        self.bridge.bind("om_a", THREAD_A)
        self.bridge.handle(incoming(None, raw={"parent_id": "om_a", "root_id": "om_a"}))
        self.assertEqual(THREAD_A, self.submissions[0][0])

    def test_timeout_and_restart_do_not_submit_the_same_message_twice(self):
        self.bridge.bind("om_a", THREAD_A)
        self.bridge._submit = Mock(side_effect=ReplyError("提交状态未知"))
        self.assertIn("未知", self.bridge.handle(incoming())[0])
        self.bridge = self.make_bridge()
        self.assertIn("不会重复", self.bridge.handle(incoming())[0])
        self.assertEqual([], self.submissions)

    def test_unwritable_dedup_state_prevents_execution(self):
        self.bridge.bind("om_a", THREAD_A)
        with patch.object(self.bridge, "_save", side_effect=OSError("disk full")):
            self.assertIn("消息未提交", self.bridge.handle(incoming())[0])
        self.assertEqual([], self.submissions)

    def test_images_empty_and_oversized_inputs_are_rejected(self):
        self.bridge.bind("om_a", THREAD_A)
        for changes in ({"body_text": " "}, {"body_text": "a" * 4001},
                        {"raw_content_type": "image"}, {"resources": [object()]}):
            self.assertIn("只接受", self.bridge.handle(incoming(**changes))[0])
        self.assertEqual([], self.submissions)

    def test_scope_change_and_corrupt_state_cannot_reuse_bindings(self):
        self.bridge.bind("om_a", THREAD_A)
        other = FeishuReplyBridge("/projects/sda", "oc_sda", "cli_codex", ("ou_codex_owner",), path=self.path, provider="codex", submit=submit_codex_reply)
        self.assertIn("没有对应会话", other.handle(incoming(chat_id="oc_sda"))[0])
        self.assertEqual([], self.submissions)
        self.assertIn("om_a", other._bindings)  # Keep the old scope's records without accepting them.
        self.path.write_text("{broken")
        with self.assertRaises(ReplyError):
            self.make_bridge()

    def test_only_completed_events_in_the_project_are_bindable(self):
        event = AgentEvent("codex", THREAD_A, EventType.RUN_COMPLETED, project="/projects/qss/src")
        self.assertTrue(self.bridge.eligible(event, "oc_qss"))
        for changed in (replace(event, project="/projects/qss-backup"),
                        replace(event, provider="claude"), replace(event, event_type=EventType.RUN_STARTED)):
            self.assertFalse(self.bridge.eligible(changed, "oc_qss"))
        self.assertFalse(self.bridge.eligible(event, "oc_other"))

    def test_metadata_is_verified_before_queue_and_no_resume_or_turn_start(self):
        client = Mock()
        client.request.side_effect = [
            {"thread": {"id": THREAD_A, "cwd": "/projects/qss/src"}},
            {"queuedSubmission": {"id": "queued"}},
        ]
        with patch("vibe_monitor.codex_reply.CodexQueueClient") as factory:
            factory.return_value.__enter__.return_value = client
            submit_codex_reply(THREAD_A, project_routing_keys("/projects/qss")[0], "hello", "om_in")
        self.assertEqual(["thread/read", "thread/queue/add"], [c.args[0] for c in client.request.call_args_list])
        self.assertFalse(client.request.call_args_list[0].args[1]["includeTurns"])
        client.request.reset_mock()
        client.request.side_effect = [{"thread": {"id": THREAD_A, "cwd": "/projects/qss-backup"}}]
        with patch("vibe_monitor.codex_reply.CodexQueueClient") as factory:
            factory.return_value.__enter__.return_value = client
            with self.assertRaises(ReplyError):
                submit_codex_reply(THREAD_A, project_routing_keys("/projects/qss")[0], "hello", "om_in")
        self.assertEqual(1, client.request.call_count)

    def test_queue_client_cannot_call_execution_or_approval_operations(self):
        client = object.__new__(CodexQueueClient)
        for method in ("thread/resume", "turn/start", "turn/steer", "command/exec", "account/login/start"):
            with self.assertRaises(ValueError):
                client.request(method, {})

    def test_configuration_roundtrip_and_missing_identity_or_project_rejected(self):
        config = replace(routing_config(), codex_reply_project="/projects/qss",
                         codex_reply_operator_open_ids=("ou_codex_owner",))
        app = AppConfig(notifications=NotificationConfig(feishu=config))
        destination = Path(self.directory.name) / "config.toml"
        save_config(app, destination)
        self.assertEqual(app, load_config(destination, apply_environment=False))
        for changes in ({"codex_reply_operator_open_ids": ()}, {"codex_reply_project": "/wrong"}, {"bots": ()}):
            with self.assertRaises(ConfigValidationError):
                save_config(replace(app, notifications=replace(app.notifications, feishu=replace(config, **changes))), destination)

    def test_sdk_scopes_group_and_disables_text_merging(self):
        channel = _create_channel(routing_config(), reply_bridge=self.bridge)
        config = channel._config
        self.assertEqual("disabled", config.policy.dm_policy)
        self.assertEqual(["oc_qss"], config.policy.group_allowlist)
        self.assertTrue(config.policy.require_mention)
        self.assertTrue(config.inbound.include_raw)
        self.assertEqual(1, config.safety.text_batch.max_messages)
        self.assertFalse(config.safety.chat_queue.merge_while_busy)

    def test_notifications_stay_bound_and_successful_replies_send_no_receipt(self):
        class Channel(_FakeChannel):
            async def send(self, *args):
                result = await super().send(*args)
                result.message_id = "om_" + str(len(self.sent))
                return result
            async def reply(self, message, payload):
                return await self.send(message.chat_id, payload, {})
        channel = Channel()

        config = replace(routing_config(), bots=(), projects=())
        notifier = FeishuNotifier(config, channel_factory=lambda _: channel, reply_bridge=self.bridge)
        notifier.start()
        try:
            notifier._send_notification(AgentEvent("codex", THREAD_A, EventType.RUN_COMPLETED,
                                                  project="/projects/qss", summary="结论" * 300), chat_id="oc_qss")
            self.assertEqual({"om_1", "om_2"}, set(self.bridge._bindings))
            self.assertNotIn("回复此通知继续对话", json.dumps(channel.sent[-1], ensure_ascii=False))
            asyncio.run(channel.handlers["message"](incoming("om_1")))
            self.assertEqual(THREAD_A, self.submissions[0][0])
            self.assertEqual(2, len(channel.sent))
            self.assertEqual({"om_1", "om_2"}, set(self.bridge._bindings))
            self.assertIn("om_in", self.make_bridge()._attempted)
            asyncio.run(channel.handlers["message"](incoming("om_2", message_id="om_in_2")))
            self.assertEqual(2, len(self.submissions))
            self.assertEqual(2, len(channel.sent))
        finally:
            notifier.close()


    def test_quote_errors_and_submission_failures_still_send_feedback(self):
        self.bridge.bind("om_a", THREAD_A)
        channel = _FakeChannel()
        channel.reply = AsyncMock(return_value=SimpleNamespace(success=True, message_id="om_feedback"))

        notifier = FeishuNotifier(replace(routing_config(), bots=(), projects=()),
                                  channel_factory=lambda _: channel, reply_bridge=self.bridge)
        notifier.start()
        try:
            asyncio.run(channel.handlers["message"](incoming("om_unknown")))
            self.assertIn("没有对应会话", channel.reply.call_args.args[1]["text"])
            self.assertEqual([], self.submissions)
            channel.reply.reset_mock()
            self.bridge._submit = Mock(side_effect=ReplyError("提交状态未知，请先在电脑检查"))
            asyncio.run(channel.handlers["message"](incoming("om_a")))
            channel.reply.assert_awaited_once()
            self.assertIn("提交状态未知", channel.reply.call_args.args[1]["text"])
            self.assertEqual(THREAD_A, self.bridge._bindings["om_feedback"][0])
        finally:
            notifier.close()


    def test_binding_failure_does_not_turn_a_delivered_file_into_a_failed_upload(self):
        channel = _FakeChannel()

        notifier = FeishuNotifier(replace(routing_config(), bots=(), projects=()),
                                  channel_factory=lambda _: channel, reply_bridge=self.bridge)
        notifier.start()
        try:
            with patch.object(self.bridge, "bind", side_effect=OSError("disk full")), self.assertLogs(level="ERROR"):
                notifier._send_notification(AgentEvent("codex", THREAD_A, EventType.RUN_COMPLETED,
                                                      project="/projects/qss", summary="结论" * 300), chat_id="oc_qss")
            self.assertEqual(2, len(channel.sent))
            self.assertIn("file", channel.sent[0][1])
            self.assertNotIn("附件未能送达", json.dumps(channel.sent[1], ensure_ascii=False))
        finally:
            notifier.close()


class AllCodexReplyTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"VIBE_MONITOR_STATE_DIR": str(self.folder)}))
        self.config = replace(routing_config(), codex_reply_all_projects=True,
                              codex_reply_project="/projects/qss",
                              codex_reply_operator_open_ids=("ou_codex_owner",))

        self.submissions = []
        self.channels = {}
        self.notifier = self.make_notifier()

    def tearDown(self):
        self.notifier.close()


    def make_notifier(self):
        class Channel(_FakeChannel):
            def __init__(self):
                super().__init__()
                self.results = []
                self.replies = []

            async def send(self, recipient, payload, options):
                result = await super().send(recipient, payload, options)
                result.message_id = "om_" + uuid4().hex
                chat = recipient if options.get("receive_id_type") == "chat_id" else "oc_dm"
                result.raw = {"data": {"chat_id": chat}}
                self.results.append((result.message_id, chat, payload))
                return result

            async def reply(self, message, payload):
                self.replies.append(payload)
                return await self.send(message.chat_id, payload, {"receive_id_type": "chat_id"})

        def factory(config):
            channel = Channel()
            self.channels[config.app_id] = channel
            return channel

        notifier = FeishuNotifier(self.config, channel_factory=factory)
        for owner in (notifier, notifier._provider_notifiers["codex"]):
            owner._reply_bridges["codex"]._submit = lambda *args: self.submissions.append(args)
        notifier.start()
        return notifier

    def restart(self):
        self.notifier.close()
        self.notifier = self.make_notifier()

    def message(self, parent, chat="oc_qss", message_id="om_input", **changes):
        private = chat == "oc_dm"
        return incoming(parent, message_id, chat_id=chat,
                        chat_type="p2p" if private else "group", mentioned_bot=not private,
                        sender=SimpleNamespace(open_id="ou_owner" if private else "ou_codex_owner",
                                               sender_type="user", is_bot=False), **changes)

    def test_all_projects_setting_roundtrips_and_requires_both_app_identities(self):
        app = AppConfig(notifications=NotificationConfig(feishu=self.config))
        path = self.folder / "settings.toml"
        save_config(app, path)
        self.assertEqual(app, load_config(path, apply_environment=False))
        self.assertFalse(routing_config().codex_reply_all_projects)
        for changes in ({"allowed_operator_open_ids": ()}, {"codex_reply_operator_open_ids": ()},
                        {"allowed_operator_open_ids": ("not_an_open_id",)}):
            with self.subTest(changes=changes), self.assertRaises(ConfigValidationError):
                save_config(replace(app, notifications=replace(app.notifications,
                            feishu=replace(self.config, **changes))), path)

    def test_concurrent_group_and_default_replies_keep_exact_threads_after_restart(self):
        events = [AgentEvent("codex", str(uuid4()), EventType.RUN_COMPLETED, project=project)
                  for _ in range(4) for project in
                  ("/projects/qss", "/projects/sda", "/projects/qss/research", "/other/new-project")]
        events = [replace(event, summary=event.session_id) for event in events]
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            list(pool.map(self.notifier.send, events))
        expected = {event.session_id: project_routing_keys(event.project)[0] for event in events}
        inputs = []
        for app in ("cli_codex", "cli_test"):
            channel = self.channels[app]
            for mid, chat, payload in channel.results:
                tid = next(tid for tid in expected if tid in json.dumps(payload))
                inputs.append((app, self.message(mid, chat, "om_input_" + tid)))
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda item: asyncio.run(self.channels[item[0]].handlers["message"](item[1])), inputs))
        self.assertEqual(expected, {args[0]: args[1] for args in self.submissions})
        self.assertEqual(16, len(self.submissions))
        self.assertTrue(all(not channel.replies for channel in self.channels.values()))
        self.restart()
        self.assertEqual(12, len(self.notifier._provider_notifiers["codex"]._reply_bridges["codex"]._bindings))
        self.assertEqual(4, len(self.notifier._reply_bridges["codex"]._bindings))
        app, message = inputs[0]
        asyncio.run(self.channels[app].handlers["message"](message))
        self.assertEqual(16, len(self.submissions))
        self.assertIn("不会重复", self.channels[app].replies[-1]["text"])
        for file in self.folder.glob("*bindings.json"):
            self.assertEqual(0o600, file.stat().st_mode & 0o777)
            self.assertNotIn("/projects", file.read_text())
            self.assertNotIn("/other", file.read_text())
            self.assertNotIn("继续检查", file.read_text())

    def test_cross_chat_cross_bot_wrong_operator_and_unquoted_input_never_submit(self):
        self.notifier.send(AgentEvent("codex", THREAD_A, EventType.RUN_COMPLETED, project="/projects/qss"))
        mid = self.channels["cli_codex"].results[-1][0]
        group = self.notifier._provider_notifiers["codex"]._reply_bridges["codex"]
        default = self.notifier._reply_bridges["codex"]
        self.assertIn("没有对应会话", group.handle(self.message(mid, "oc_sda"))[0])
        self.assertIn("没有对应会话", default.handle(self.message(mid, "oc_dm"))[0])
        self.assertIn("没有对应会话", group.handle(self.message(None))[0])
        self.assertIsNone(group.handle(incoming(mid, mentioned_bot=False)))
        self.assertIsNone(group.handle(incoming(mid, sender=SimpleNamespace(
            open_id="ou_owner", sender_type="user", is_bot=False))))
        self.notifier.send(AgentEvent("codex", THREAD_B, EventType.RUN_COMPLETED, project="/other/project"))
        dm_mid = self.channels["cli_test"].results[-1][0]
        self.assertIn("没有对应会话", default.handle(incoming(dm_mid, chat_id="oc_wrong_dm", chat_type="p2p",
                      sender=SimpleNamespace(open_id="ou_owner", sender_type="user", is_bot=False)))[0])
        self.notifier.send(AgentEvent("claude", THREAD_A, EventType.RUN_COMPLETED, project="/other/project"))
        claude_mid = self.channels["cli_test"].results[-1][0]
        self.assertIn("没有对应会话", default.handle(self.message(claude_mid, "oc_dm"))[0])
        self.assertEqual([], self.submissions)

    def test_legacy_project_quotes_and_dedup_are_preserved_when_enabling_all(self):
        self.notifier.close()
        key = project_routing_keys("/projects/qss")[0]
        path = self.folder / "codex-reply-bindings.json"
        path.write_text(json.dumps({"scope": ["cli_codex", "oc_qss", key],
                                  "bindings": {"om_legacy": [THREAD_A, 1]},
                                  "attempted": {"om_old_input": 1}}))
        self.notifier = self.make_notifier()
        bridge = self.notifier._provider_notifiers["codex"]._reply_bridges["codex"]
        self.assertIn("不会重复", bridge.handle(self.message("om_legacy", message_id="om_old_input"))[0])
        self.assertIsNone(bridge.handle(self.message("om_legacy")))
        self.restart()
        self.assertIsNone(self.notifier._provider_notifiers["codex"]._reply_bridges["codex"].handle(
            self.message("om_legacy", message_id="om_after_restart")))
        self.assertEqual([THREAD_A, THREAD_A], [args[0] for args in self.submissions])
        self.assertEqual(["cli_codex"], json.loads(path.read_text())["scope"])

    def test_feedback_in_default_dm_keeps_its_original_project_and_thread(self):
        self.notifier.send(AgentEvent("codex", THREAD_A, EventType.RUN_COMPLETED, project="/other/first"))
        mid = self.channels["cli_test"].results[-1][0]
        self.notifier._reply_bridges["codex"]._submit = Mock(side_effect=ReplyError("提交状态未知"))
        asyncio.run(self.channels["cli_test"].handlers["message"](self.message(mid, "oc_dm")))
        feedback = self.channels["cli_test"].results[-1][0]
        self.restart()
        asyncio.run(self.channels["cli_test"].handlers["message"](
            self.message(feedback, "oc_dm", "om_followup")))
        self.assertEqual(THREAD_A, self.submissions[0][0])
        self.assertEqual(project_routing_keys("/other/first")[0], self.submissions[0][1])
        self.assertEqual([], self.channels["cli_test"].replies)

    def test_sdk_keeps_bot_specific_groups_operators_and_private_message_policy(self):
        bridges = (self.notifier._reply_bridges["codex"], self.notifier._provider_notifiers["codex"]._reply_bridges["codex"])
        for bridge in bridges:
            channel = _create_channel(self.config, reply_bridge=bridge)
            policy = channel._config.policy
            self.assertEqual(list(bridge.operators), policy.allow_from)
            self.assertEqual(list(bridge.chat_ids), policy.group_allowlist)
            self.assertEqual("allowlist" if bridge.allow_dm else "disabled", policy.dm_policy)
            self.assertTrue(policy.require_mention)
            self.assertEqual(1, channel._config.safety.text_batch.max_messages)
            self.assertFalse(channel._config.safety.chat_queue.merge_while_busy)
            channel.stop()

    def test_default_group_destination_can_reply_without_enabling_private_messages(self):
        self.config = replace(self.config, receive_id_type="chat_id", receive_id="oc_default_group")
        self.restart()
        self.notifier.send(AgentEvent("codex", THREAD_A, EventType.RUN_COMPLETED, project="/other/new"))
        mid = self.channels["cli_test"].results[-1][0]
        message = incoming(mid, chat_id="oc_default_group", sender=SimpleNamespace(
            open_id="ou_owner", sender_type="user", is_bot=False))
        asyncio.run(self.channels["cli_test"].handlers["message"](message))
        self.assertEqual(THREAD_A, self.submissions[0][0])
        self.assertFalse(self.notifier._reply_bridges["codex"].allow_dm)

    def test_adding_a_project_group_preserves_old_private_quotes_and_routes_new_results(self):
        event = AgentEvent("codex", THREAD_A, EventType.RUN_COMPLETED, project="/other/new")
        self.notifier.send(event)
        old_mid = self.channels["cli_test"].results[-1][0]
        self.config = replace(self.config, projects=self.config.projects + (
            FeishuProjectConfig("/other/new", "oc_new"),))
        self.restart()
        asyncio.run(self.channels["cli_test"].handlers["message"](self.message(old_mid, "oc_dm")))
        self.notifier.send(event)
        new_mid, chat, _ = self.channels["cli_codex"].results[-1]
        self.assertEqual("oc_new", chat)
        asyncio.run(self.channels["cli_codex"].handlers["message"](
            self.message(new_mid, "oc_new", "om_new_group_input")))
        self.assertEqual([THREAD_A, THREAD_A], [args[0] for args in self.submissions])

    def test_missing_private_chat_id_does_not_guess_a_target_or_resend(self):
        channel = self.channels["cli_test"]
        original_send = channel.send
        async def send_without_chat(*args):
            result = await original_send(*args)
            result.raw = None
            return result
        channel.send = send_without_chat
        with self.assertLogs(level="ERROR") as logged:
            self.notifier.send(AgentEvent("codex", THREAD_A, EventType.RUN_COMPLETED, project="/other/new"))
        self.assertIn("reply binding failed", " ".join(logged.output))
        self.assertEqual(1, len(channel.sent))
        self.assertEqual({}, self.notifier._reply_bridges["codex"]._bindings)


if __name__ == "__main__":
    unittest.main()
