from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from vibe_monitor.daemon import NotificationDispatcher
from vibe_monitor.integrations import normalize_hook
from vibe_monitor.model import AgentEvent, EventType, MonitorState
from vibe_monitor.notifiers.base import format_event, format_summary_attachment, needs_summary_attachment
from vibe_monitor.notifiers.feishu import _notification_card
from vibe_monitor.state import StateEngine
from vibe_monitor.state_store import JsonStateStore


def claude_reply(**fields):
    return normalize_hook("claude", {
        "hook_event_name": "Stop", "session_id": "reply-test",
        "last_assistant_message": "阶段汇报，后台仍在运行", **fields,
    })[0]


class ReplyLifecycleTests(unittest.TestCase):
    def test_background_work_is_not_completion_and_keeps_green(self):
        event = claude_reply(background_tasks=[{
            "id": "job", "type": "shell", "status": "running",
            "command": "private-command", "description": "private-description",
        }], session_crons=[{"id": "wake", "prompt": "private-prompt"}])
        engine = StateEngine()
        result = engine.apply(event)
        self.assertEqual(EventType.RUN_PROGRESS, event.event_type)
        self.assertEqual(MonitorState.WORKING, result.current_state)
        self.assertTrue(result.notification_required)
        self.assertNotIn("private-", json.dumps(event.to_dict()))
        card = _notification_card(event, summary=event.summary)
        self.assertEqual("🟧 Claude · 📣 进度汇报", card["header"]["title"]["content"])
        self.assertNotIn("完成时间", json.dumps(card, ensure_ascii=False))

    def test_only_scheduled_wakeup_is_waiting_without_a_busy_or_attention_light(self):
        for recurring in (False, True):
            with self.subTest(recurring=recurring):
                event = claude_reply(background_tasks=[], session_crons=[{
                    "id": "wake", "recurring": recurring, "schedule": "* * * * *",
                }])
                result = StateEngine().apply(event)
                self.assertEqual(EventType.RUN_WAITING, event.event_type)
                self.assertEqual(MonitorState.IDLE, result.current_state)
                self.assertTrue(result.notification_required)
                self.assertEqual("🟧 Claude · ⏳ 等待后续", _notification_card(
                    event, summary=None,
                )["header"]["title"]["content"])

    def test_empty_registries_end_only_the_turn_even_after_a_stop_continuation(self):
        event = claude_reply(background_tasks=[], session_crons=[], stop_hook_active=True)
        self.assertEqual(EventType.RUN_COMPLETED, event.event_type)
        self.assertEqual("claude · Turn ended", format_event(event).title)

    def test_missing_or_malformed_registry_is_a_neutral_reply(self):
        for fields in ({}, {"background_tasks": []}, {"session_crons": []},
                       {"background_tasks": None, "session_crons": []},
                       {"background_tasks": "running", "session_crons": []},
                       {"background_tasks": [None], "session_crons": []},
                       {"background_tasks": [], "session_crons": ["bad"]}):
            with self.subTest(fields=fields):
                event = claude_reply(**fields)
                self.assertEqual(EventType.REPLY_RECEIVED, event.event_type)
                self.assertEqual("claude · New reply", format_event(event).title)

    def test_summary_words_do_not_decide_background_state(self):
        event = claude_reply(background_tasks=[{"id": "job", "status": "running"}],
                            session_crons=[], last_assistant_message="全部完成。")
        self.assertEqual(EventType.RUN_PROGRESS, event.event_type)
        self.assertEqual(EventType.RUN_COMPLETED, claude_reply(
            background_tasks=[], session_crons=[], last_assistant_message="以后继续。",
        ).event_type)

    def test_all_claude_replies_keep_full_attachment_with_matching_title(self):
        summary = "完整的阶段汇报" * 100
        for fields, label in (
            ({"background_tasks": [{"id": "job"}]}, "Progress update"),
            ({"background_tasks": [], "session_crons": [{"id": "wake"}]}, "Waiting for follow-up"),
            ({"background_tasks": [], "session_crons": []}, "Turn ended"),
            ({}, "New reply"),
        ):
            with self.subTest(label=label):
                event = claude_reply(last_assistant_message=summary, **fields)
                self.assertEqual(summary, event.summary)
                self.assertTrue(needs_summary_attachment(event, summary))
                attachment = format_summary_attachment(event)
                self.assertTrue(attachment.filename.startswith("Claude-"))
                self.assertTrue(attachment.content.decode().startswith(f"# Claude · {label}\n"))
                self.assertIn(summary, attachment.content.decode())

    def test_codex_commentary_is_ignored_and_completion_surfaces_are_turn_scoped(self):
        self.assertEqual([], normalize_hook("codex", {
            "method": "item/completed", "params": {"threadId": "s", "item": {
                "type": "agentMessage", "phase": "commentary", "text": "进度汇报",
            }},
        }))
        for payload in (
            {"hook_event_name": "Stop", "session_id": "s"},
            {"type": "agent-turn-complete", "thread-id": "s"},
            {"method": "turn/completed", "params": {"threadId": "s", "turn": {"status": "completed"}}},
        ):
            event = normalize_hook("codex", payload)[0]
            self.assertEqual(EventType.RUN_COMPLETED, event.event_type)
            self.assertEqual("codex · Turn ended", format_event(event).title)
            self.assertEqual("🟦 Codex · ✅ 本轮结束", _notification_card(
                event, summary=None,
            )["header"]["title"]["content"])

    def test_repeated_same_turn_reports_are_not_deduplicated_and_restore_safely(self):
        engine = StateEngine()
        for second in (1, 2):
            event = claude_reply(background_tasks=[{"id": "job"}], turn_id="same-turn",
                                 occurred_at=f"2026-10-02T04:27:0{second}+00:00")
            self.assertTrue(engine.apply(event).notification_required)
        restored = StateEngine()
        with tempfile.TemporaryDirectory() as directory:
            store = JsonStateStore(Path(directory)/"state.json", boot_id="test", max_age_seconds=10**10)
            store.save(engine.snapshot())
            self.assertNotIn("阶段汇报", store.path.read_text())
            restored.restore(store.load())
        self.assertEqual(MonitorState.WORKING, restored.aggregate_state())
        self.assertFalse(engine.apply(event).accepted)

    def test_one_ended_turn_does_not_clear_another_background_session(self):
        engine = StateEngine()
        engine.apply(claude_reply(background_tasks=[{"id": "job"}]))
        engine.apply(AgentEvent("codex", "other", EventType.RUN_COMPLETED))
        self.assertEqual(MonitorState.WORKING, engine.aggregate_state())
        engine.apply(claude_reply(background_tasks=[], session_crons=[]))
        self.assertEqual(MonitorState.IDLE, engine.aggregate_state())

    def test_reply_notifications_survive_session_end_and_resume_cancels_pending_reply(self):
        class Recorder:
            def __init__(self):
                self.sent = []
                self.ready = threading.Event()

            def send(self, event):
                self.sent.append(event)
                self.ready.set()

        for kind in (EventType.RUN_PROGRESS, EventType.RUN_WAITING, EventType.REPLY_RECEIVED):
            for resume in (False, True):
                with self.subTest(kind=kind, resume=resume):
                    recorder = Recorder()
                    dispatcher = NotificationDispatcher((recorder,), completion_delay_seconds=.03)
                    dispatcher.start()
                    try:
                        event = AgentEvent("claude", "s", kind)
                        dispatcher.observe(event, notification_required=True)
                        dispatcher.observe(AgentEvent("claude", "s", (
                            EventType.RUN_STARTED if resume else EventType.SESSION_IDLE
                        )), notification_required=False)
                        if resume:
                            self.assertFalse(recorder.ready.wait(.1))
                        else:
                            self.assertTrue(recorder.ready.wait(1))
                            self.assertEqual([event], recorder.sent)
                    finally:
                        dispatcher.close()
