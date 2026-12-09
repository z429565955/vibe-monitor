from __future__ import annotations

import asyncio
import concurrent.futures
import json
import time
import unittest
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

from vibe_monitor.config import FeishuConfig, project_routing_keys
from vibe_monitor.integrations import normalize_hook
from vibe_monitor.model import AgentEvent, EventType
from vibe_monitor.notifiers.base import NotificationError
from vibe_monitor.notifiers.feishu import FeishuNotifier


class _FakeChannel:
    def __init__(self) -> None:
        self.ready = True
        self.handlers = {}
        self.sent = []
        self.updated = []
        self.stopped = False

    def on(self, name, handler):  # type: ignore[no-untyped-def]
        self.handlers[name] = handler

    def start(self) -> None:
        return None

    def stop(self, **_kwargs) -> None:  # type: ignore[no-untyped-def]
        self.stopped = True

    @property
    def is_ready(self) -> bool:
        return self.ready

    def connection_snapshot(self):  # type: ignore[no-untyped-def]
        return SimpleNamespace(ready=self.ready)

    async def send(self, receive_id, payload, options):  # type: ignore[no-untyped-def]
        self.sent.append((receive_id, payload, options))
        return SimpleNamespace(success=True, message_id="message-1")

    async def update_card(self, message_id, card):  # type: ignore[no-untyped-def]
        self.updated.append((message_id, card))

    def schedule(self, coroutine):  # type: ignore[no-untyped-def]
        future = concurrent.futures.Future()
        try:
            future.set_result(asyncio.run(coroutine))
        except Exception as error:
            future.set_exception(error)
        return future


def _config() -> FeishuConfig:
    return FeishuConfig(
        enabled=True,
        app_id="cli_test",
        app_secret="secret",
        receive_id="ou_target",
        allowed_operator_open_ids=("ou_owner",),
    )


def _card_text(card):
    return "\n".join(
        element.get("content", element.get("text", {}).get("content", ""))
        for element in card["body"]["elements"]
    )


class FeishuNotifierTests(unittest.TestCase):
    def test_antigravity_summary_and_logo_reach_card_and_long_attachment(self):
        self.notifier._config = replace(self.notifier._config, include_summary=True)
        self.channel.upload_media = AsyncMock(return_value="img_test")
        event = AgentEvent("antigravity", "session", EventType.RUN_COMPLETED, summary="实际回复")
        self.notifier.send(event)
        card = self.channel.sent[-1][1]["card"]
        self.assertEqual({"tag": "custom_icon", "img_key": "img_test"}, card["header"]["icon"])
        self.assertIn("实际回复", _card_text(card))
        long = "完整回复" * 600
        self.notifier.send(replace(event, summary=long))
        self.assertIn(long, self.channel.sent[-2][1]["file"]["source"].decode())
        self.assertEqual("img_test", self.channel.sent[-1][1]["card"]["header"]["icon"]["img_key"])
        self.channel.upload_media.assert_awaited_once()
        image = self.channel.upload_media.await_args.args[0].buffer
        self.assertTrue(image.startswith(b"\x89PNG"))

    def test_antigravity_icon_failure_still_delivers_status_without_dummy_summary(self):
        self.channel.upload_media = AsyncMock(side_effect=OSError("offline"))
        event = AgentEvent("antigravity", "session", EventType.RUN_COMPLETED)
        self.notifier.send(event)
        card = self.channel.sent[-1][1]["card"]
        self.assertNotIn("icon", card["header"])
        self.assertNotIn("任务摘要", _card_text(card))
        self.assertIn("本轮结束", card["header"]["title"]["content"])

    def test_hermes_hook_final_text_reaches_card_or_complete_attachment(self) -> None:
        self.notifier._config = replace(self.notifier._config, include_summary=True)
        for summary in ("任务结束，检查通过。", "完整的 Hermes 任务结果。\n" * 100):
            with self.subTest(length=len(summary)):
                self.channel.sent.clear()
                event = normalize_hook("hermes", {
                    "hook_event_name": "post_llm_call", "session_id": "session",
                    "extra": {"assistant_response": summary},
                })[0]
                self.notifier.send(event)
                if len(summary) < 500:
                    self.assertEqual(1, len(self.channel.sent))
                    self.assertIn(summary, _card_text(self.channel.sent[0][1]["card"]))
                else:
                    self.assertEqual(2, len(self.channel.sent))
                    document = self.channel.sent[0][1]["file"]["source"].decode()
                    self.assertIn(summary.strip(), document)
                    self.assertIn("完整任务摘要", _card_text(self.channel.sent[1][1]["card"]))

    def test_hermes_hook_final_text_respects_disabled_summary(self) -> None:
        for summary in ("private-final", "private-final" * 100):
            self.channel.sent.clear()
            event = normalize_hook("hermes", {
                "hook_event_name": "post_llm_call", "session_id": "session",
                "extra": {"assistant_response": summary},
            })[0]
            self.notifier.send(event)
            self.assertEqual(1, len(self.channel.sent))
            self.assertNotIn("private-final", json.dumps(self.channel.sent))
            self.assertIn("card", self.channel.sent[0][1])

    def test_claude_report_attachments_keep_full_text_and_status(self) -> None:
        self.notifier._config = replace(self.notifier._config, include_summary=True)
        summary = "阶段汇报" * 140
        for kind, label, heading in (
            (EventType.RUN_PROGRESS, "📣 进度汇报", "Progress update"),
            (EventType.RUN_WAITING, "⏳ 等待后续", "Waiting for follow-up"),
            (EventType.REPLY_RECEIVED, "💬 新回复", "New reply"),
        ):
            with self.subTest(kind=kind):
                self.channel.sent.clear()
                self.notifier.send(AgentEvent("claude", "s", kind, summary=summary))
                self.assertEqual(2, len(self.channel.sent))
                document = self.channel.sent[0][1]["file"]["source"].decode()
                self.assertIn(f"<h1>Claude · {heading}</h1>", document)
                self.assertIn(summary, document)
                card = self.channel.sent[1][1]["card"]
                self.assertEqual(f"🟧 Claude · {label}", card["header"]["title"]["content"])

    def test_claude_reports_respect_disabled_summary(self) -> None:
        for kind in (EventType.RUN_PROGRESS, EventType.RUN_WAITING, EventType.REPLY_RECEIVED):
            self.channel.sent.clear()
            self.notifier.send(AgentEvent("claude", "s", kind, summary="private-report" * 100))
            self.assertEqual(1, len(self.channel.sent))
            self.assertNotIn("private-report", json.dumps(self.channel.sent))
            self.assertIn("card", self.channel.sent[0][1])

    def setUp(self) -> None:
        self.channel = _FakeChannel()

        self.notifier = FeishuNotifier(
            _config(),
            channel_factory=lambda _config: self.channel,
        )
        self.notifier.start()
        deadline = time.monotonic() + 1
        while self.notifier._thread and self.notifier._thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.001)

    def tearDown(self) -> None:
        self.notifier.close()


    def test_each_provider_keeps_its_color_across_all_event_states(self) -> None:
        styles = {
            "codex": ("🟦 Codex", "blue"), "claude": ("🟧 Claude", "orange"),
            "cursor": ("🟪 Cursor", "purple"), "hermes": ("🟩 Hermes", "green"),
        }
        states = {
            EventType.RUN_STARTED: "⏳ 进行中", EventType.RUN_COMPLETED: "✅ 已完成",
            EventType.RUN_FAILED: "❌ 失败", EventType.USER_ACTION_REQUIRED: "🙋 待处理",
            EventType.SESSION_IDLE: "💤 空闲",
        }
        for provider, (label, color) in styles.items():
            for state, status in states.items():
                with self.subTest(provider=provider, state=state):
                    self.notifier.send(AgentEvent(provider, "same-session", state))
                    header = self.channel.sent[-1][1]["card"]["header"]
                    self.assertEqual(color, header["template"])
                    expected = "✅ 本轮结束" if state is EventType.RUN_COMPLETED and provider in {"codex", "claude"} else status
                    self.assertEqual(f"{label} · {expected}", header["title"]["content"])
        self.assertEqual(20, len(self.channel.sent))

    def test_card_contains_project_local_time_and_literal_summary(self) -> None:
        self.notifier._config = replace(self.notifier._config, include_summary=True)
        summary = '<at id="all"></at> **final answer**'
        occurred_at = "2026-09-10T08:09:10+00:00"
        for project in ("/home/user/private/demo/", "C:\\private\\demo\\"):
            self.notifier.send(AgentEvent(
                "codex", "s1", EventType.RUN_COMPLETED,
                project=project, occurred_at=occurred_at, summary=summary,
            ))
            card = self.channel.sent[-1][1]["card"]
            text = _card_text(card)
            self.assertIn("项目　demo", text)
            local_time = datetime.fromisoformat(occurred_at).astimezone().strftime("%Y-%m-%d %H:%M:%S")
            self.assertIn(f"回复时间　{local_time}", text)
            self.assertNotIn("private", text)
            self.assertEqual("plain_text", card["body"]["elements"][-1]["text"]["tag"])
            self.assertEqual(summary, card["body"]["elements"][-1]["text"]["content"])

    def test_disabled_summary_sends_only_private_card_without_file(self) -> None:
        self.notifier.send(AgentEvent(
            "cursor", "s1", EventType.RUN_COMPLETED,
            project="/private/demo", summary="sensitive" * 200,
            metadata={"secret": "metadata-must-stay-local"},
        ))
        self.assertEqual(1, len(self.channel.sent))
        serialized = json.dumps(self.channel.sent[0][1], ensure_ascii=False)
        self.assertNotIn("sensitive", serialized)
        self.assertNotIn("/private", serialized)
        self.assertNotIn("metadata-must-stay-local", serialized)
        self.assertNotIn("任务摘要", serialized)
        self.assertIn("card", self.channel.sent[0][1])

    def test_custom_provider_uses_neutral_card_and_preserves_invalid_time(self) -> None:
        self.notifier.send(AgentEvent(
            "custom", "s1", EventType.RUN_COMPLETED, occurred_at="unknown-time",
        ))
        card = self.channel.sent[0][1]["card"]
        self.assertEqual("grey", card["header"]["template"])
        self.assertEqual("⬜ CUSTOM · ✅ 已完成", card["header"]["title"]["content"])
        self.assertIn("unknown-time", _card_text(card))


    def test_legacy_remote_flag_cannot_suppress_attention(self) -> None:
        event = AgentEvent(
            "codex",
            "s1",
            EventType.USER_ACTION_REQUIRED,
            metadata={"remote_approval_routed": True},
        )

        self.notifier.send(event)

        self.assertEqual(1, len(self.channel.sent))
        card = self.channel.sent[0][1]["card"]
        self.assertIn("待处理", card["header"]["title"]["content"])
        self.assertIn("原 AI 客户端", _card_text(card))

    def test_attention_is_a_notice_without_answer_buttons_or_timeout(self):
        for provider in ("codex", "claude"):
            with self.subTest(provider=provider):
                self.notifier.send(AgentEvent(provider, "original-session", EventType.USER_ACTION_REQUIRED,
                                             project="/private/worktree"))
                card = self.channel.sent[-1][1]["card"]
                rendered = json.dumps(card, ensure_ascii=False)
                self.assertIn("worktree", rendered)
                self.assertIn("原 AI 客户端", rendered)
                for forbidden in ("button", "approval_id", "question_option", "600", "倒计时", "/private"):
                    self.assertNotIn(forbidden, rendered)

    def test_legacy_card_clicks_only_show_retirement_notice(self):
        for action in ("approve", "reject", "local", "question_option", "question_submit"):
            with self.subTest(action=action):
                asyncio.run(self.notifier._handle_card_action(SimpleNamespace(
                    operator=SimpleNamespace(open_id="ou_owner"), message_id="old-card",
                    action=SimpleNamespace(value={"approval_id": "old-request", "action": action,
                        "question_id": "q0", "option_id": "q0o1"}))))
                message_id, card = self.channel.updated[-1]
                self.assertEqual("old-card", message_id)
                self.assertIn("不再接受选择或审批", _card_text(card))
                self.assertNotIn("button", json.dumps(card))
                self.assertEqual([], self.channel.sent)

    def test_legacy_card_update_ignores_other_users_and_unrelated_actions(self):
        for operator, value in (("ou_other", {"approval_id": "old"}), ("ou_owner", {"other": "data"})):
            asyncio.run(self.notifier._handle_card_action(SimpleNamespace(
                operator=SimpleNamespace(open_id=operator), message_id="old-card",
                action=SimpleNamespace(value=value))))
        self.assertEqual([], self.channel.updated)

    def test_long_completion_is_sent_as_html_attachment(self) -> None:
        self.notifier._config = replace(self.notifier._config, include_summary=True)
        summary = "完整结论" * 126

        self.notifier.send(
            AgentEvent(
                "codex",
                "s1",
                EventType.RUN_COMPLETED,
                occurred_at="2026-07-22T08:09:10+00:00",
                project="/home/user/private/demo",
                summary=summary,
            )
        )

        self.assertEqual(2, len(self.channel.sent))
        attachment = self.channel.sent[0][1]["file"]
        notice = _card_text(self.channel.sent[1][1]["card"])
        self.assertIn("已作为 HTML 附件发送", notice)
        self.assertNotIn(summary, notice)
        self.assertEqual(
            "Codex-20260722080910.html",
            attachment["file_name"],
        )
        self.assertIn(summary.encode("utf-8"), attachment["source"])
        self.assertIn("<h1>Codex · Turn ended</h1>", attachment["source"].decode("utf-8"))
        self.assertNotIn(b"/home/user/private", attachment["source"])

    def test_long_markdown_table_is_rendered_in_the_file_payload(self) -> None:
        self.notifier._config = replace(self.notifier._config, include_summary=True)
        summary = "详细说明" * 130 + "\n\n| 项目 | 结果 |\n| --- | --- |\n| **检查** | `通过` |"
        self.notifier.send(AgentEvent("claude", "report", EventType.RUN_PROGRESS, summary=summary))
        file = self.channel.sent[0][1]["file"]
        self.assertTrue(file["file_name"].endswith(".html"))
        html = file["source"].decode()
        self.assertIn("<table>", html)
        self.assertIn("<td><strong>检查</strong></td>", html)
        self.assertIn("<td><code>通过</code></td>", html)
        self.assertIn("HTML 附件", _card_text(self.channel.sent[1][1]["card"]))

    def test_file_failure_falls_back_to_one_truncated_preview(self) -> None:
        self.notifier._config = replace(self.notifier._config, include_summary=True)
        summary = "x" * 1200

        async def fail_file(receive_id, payload, options):  # type: ignore[no-untyped-def]
            self.channel.sent.append((receive_id, payload, options))
            if "file" in payload:
                return SimpleNamespace(success=False, error="file upload denied")
            return SimpleNamespace(success=True, message_id="message-1")

        self.channel.send = fail_file
        with self.assertLogs("vibe_monitor.notifiers.feishu", level="WARNING"):
            self.notifier.send(
                AgentEvent(
                    "codex",
                    "s1",
                    EventType.RUN_COMPLETED,
                    summary=summary,
                )
            )

        self.assertEqual(2, len(self.channel.sent))
        fallback = _card_text(self.channel.sent[1][1]["card"])
        self.assertNotIn("已作为 HTML 附件发送", fallback)
        self.assertIn("HTML 附件未能送达", fallback)
        self.assertNotIn(summary, fallback)
        self.assertIn("摘要预览", fallback)
        self.assertIn("x" * 499 + "…", fallback)
        self.assertLess(len(fallback), 650)

    def test_default_timeout_delivers_attachment_taking_over_one_second(self) -> None:
        self.notifier._config = replace(self.notifier._config, include_summary=True)
        original_send = self.channel.send

        async def slow_file(receive_id, payload, options):
            if "file" in payload:
                await asyncio.sleep(1.1)
            return await original_send(receive_id, payload, options)

        self.channel.send = slow_file
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            self.channel.schedule = lambda coroutine: executor.submit(asyncio.run, coroutine)
            self.notifier.send(AgentEvent(
                "codex", "slow-upload", EventType.RUN_COMPLETED, summary="x" * 501,
            ))

        self.assertEqual(2, len(self.channel.sent))
        self.assertIn("file", self.channel.sent[0][1])
        self.assertIn("已作为 HTML 附件发送", _card_text(self.channel.sent[1][1]["card"]))

    def test_notice_failure_does_not_resend_a_delivered_attachment(self) -> None:
        self.notifier._config = replace(self.notifier._config, include_summary=True)
        summary = "x" * 501

        async def fail_notice(receive_id, payload, options):  # type: ignore[no-untyped-def]
            self.channel.sent.append((receive_id, payload, options))
            if "card" in payload:
                return SimpleNamespace(success=False, error="card rejected")
            return SimpleNamespace(success=True, message_id="message-file")

        self.channel.send = fail_notice
        with self.assertLogs("vibe_monitor.notifiers.feishu", level="WARNING"):
            self.notifier.send(
                AgentEvent(
                    "codex",
                    "s1",
                    EventType.RUN_COMPLETED,
                    summary=summary,
                )
            )

        self.assertEqual(2, len(self.channel.sent))
        self.assertIn("file", self.channel.sent[0][1])
        self.assertIn("card", self.channel.sent[1][1])


    def test_schedule_failure_closes_unscheduled_coroutine(self) -> None:
        async def send(_receive_id, _payload, _options):  # type: ignore[no-untyped-def]
            return SimpleNamespace(success=True)

        self.channel.send = send
        self.channel.schedule = lambda _coroutine: (_ for _ in ()).throw(
            RuntimeError("loop stopped")
        )

        with self.assertRaisesRegex(NotificationError, "loop stopped"):
            self.notifier.send(AgentEvent("claude", "s1", EventType.RUN_COMPLETED))


if __name__ == "__main__":
    unittest.main()
