from __future__ import annotations

import unittest

from vibe_monitor.model import AgentEvent, EventType, MonitorState
from vibe_monitor.state import StateEngine


class StateEngineTests(unittest.TestCase):
    def test_four_state_lifecycle(self) -> None:
        engine = StateEngine()

        started = AgentEvent("codex", "s1", EventType.RUN_STARTED, turn_id="t1")
        result = engine.apply(started)
        self.assertTrue(result.accepted)
        self.assertEqual(MonitorState.WORKING, engine.aggregate_state())

        attention = AgentEvent(
            "codex",
            "s1",
            EventType.USER_ACTION_REQUIRED,
            turn_id="t1",
            request_id="r1",
        )
        result = engine.apply(attention)
        self.assertTrue(result.notification_required)
        self.assertEqual(MonitorState.NEEDS_ACTION, engine.aggregate_state())

        resumed = AgentEvent("codex", "s1", EventType.RUN_STARTED, turn_id="t1", request_id="r2")
        engine.apply(resumed)
        self.assertEqual(MonitorState.WORKING, engine.aggregate_state())

        completed = AgentEvent("codex", "s1", EventType.RUN_COMPLETED, turn_id="t1")
        result = engine.apply(completed)
        self.assertTrue(result.notification_required)
        self.assertEqual(MonitorState.IDLE, engine.aggregate_state())

    def test_aggregate_priority(self) -> None:
        engine = StateEngine()
        engine.apply(AgentEvent("claude", "a", EventType.RUN_STARTED))
        engine.apply(AgentEvent("hermes", "b", EventType.USER_ACTION_REQUIRED))
        engine.apply(AgentEvent("codex", "c", EventType.RUN_FAILED))
        self.assertEqual(MonitorState.ERROR, engine.aggregate_state())

    def test_session_end_does_not_erase_failure_before_acknowledgement(self) -> None:
        engine = StateEngine()
        engine.apply(AgentEvent("claude", "failed", EventType.RUN_FAILED))

        ended = engine.apply(
            AgentEvent("claude", "failed", EventType.SESSION_IDLE)
        )

        self.assertFalse(ended.accepted)
        self.assertEqual(MonitorState.ERROR, engine.aggregate_state())

    def test_clear_errors_removes_only_failed_sessions(self) -> None:
        engine = StateEngine()
        engine.apply(AgentEvent("codex", "failed", EventType.RUN_FAILED))
        engine.apply(AgentEvent("claude", "working", EventType.RUN_STARTED))

        self.assertEqual(("codex:failed",), engine.clear_errors())
        self.assertEqual(MonitorState.WORKING, engine.aggregate_state())
        keys = {session["key"] for session in engine.snapshot()["sessions"]}
        self.assertEqual({"claude:working"}, keys)

    def test_duplicate_event_is_ignored(self) -> None:
        engine = StateEngine()
        event = AgentEvent(
            "claude",
            "s1",
            EventType.USER_ACTION_REQUIRED,
            request_id="permission-1",
        )
        self.assertTrue(engine.apply(event).accepted)
        duplicate = engine.apply(event)
        self.assertFalse(duplicate.accepted)
        self.assertFalse(duplicate.notification_required)

    def test_same_turn_can_resume_after_permission(self) -> None:
        engine = StateEngine()
        engine.apply(
            AgentEvent(
                "codex",
                "s1",
                EventType.RUN_STARTED,
                turn_id="t1",
                occurred_at="2026-07-18T01:00:00+00:00",
            )
        )
        engine.apply(
            AgentEvent(
                "codex",
                "s1",
                EventType.USER_ACTION_REQUIRED,
                turn_id="t1",
                request_id="approval-1",
                occurred_at="2026-07-18T01:00:30+00:00",
            )
        )
        resumed = engine.apply(
            AgentEvent(
                "codex",
                "s1",
                EventType.RUN_STARTED,
                turn_id="t1",
                occurred_at="2026-07-18T01:01:00+00:00",
            )
        )
        self.assertTrue(resumed.accepted)
        self.assertEqual(MonitorState.WORKING, engine.aggregate_state())

    def test_blocked_stop_hook_can_complete_again_in_same_turn(self) -> None:
        engine = StateEngine()
        first_stop = AgentEvent(
            "codex",
            "s1",
            EventType.RUN_COMPLETED,
            turn_id="t1",
            occurred_at="2026-07-18T01:00:00+00:00",
        )
        self.assertTrue(engine.apply(first_stop).accepted)
        engine.apply(
            AgentEvent(
                "codex",
                "s1",
                EventType.RUN_STARTED,
                turn_id="t1",
                occurred_at="2026-07-18T01:00:01+00:00",
            )
        )
        final_stop = AgentEvent(
            "codex",
            "s1",
            EventType.RUN_COMPLETED,
            turn_id="t1",
            occurred_at="2026-07-18T01:00:02+00:00",
        )
        self.assertTrue(engine.apply(final_stop).accepted)
        self.assertEqual(MonitorState.IDLE, engine.aggregate_state())

    def test_out_of_order_event_cannot_regress_newer_state(self) -> None:
        engine = StateEngine()
        engine.apply(
            AgentEvent(
                "hermes",
                "s1",
                EventType.USER_ACTION_REQUIRED,
                request_id="new",
                occurred_at="2026-07-18T02:00:00+00:00",
            )
        )
        stale = engine.apply(
            AgentEvent(
                "hermes",
                "s1",
                EventType.RUN_STARTED,
                request_id="old",
                occurred_at="2026-07-18T01:00:00+00:00",
            )
        )
        self.assertFalse(stale.accepted)
        self.assertEqual(MonitorState.NEEDS_ACTION, engine.aggregate_state())

    def test_session_capacity_evicts_oldest_idle_session_first(self) -> None:
        engine = StateEngine(session_capacity=2)
        engine.apply(
            AgentEvent(
                "codex",
                "old-idle",
                EventType.SESSION_IDLE,
                occurred_at="2026-07-18T01:00:00+00:00",
            )
        )
        engine.apply(
            AgentEvent(
                "claude",
                "working",
                EventType.RUN_STARTED,
                occurred_at="2026-07-18T02:00:00+00:00",
            )
        )
        engine.apply(
            AgentEvent(
                "hermes",
                "new-idle",
                EventType.SESSION_IDLE,
                occurred_at="2026-07-18T03:00:00+00:00",
            )
        )
        keys = {session["key"] for session in engine.snapshot()["sessions"]}
        self.assertEqual({"claude:working", "hermes:new-idle"}, keys)


if __name__ == "__main__":
    unittest.main()
