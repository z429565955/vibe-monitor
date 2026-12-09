from __future__ import annotations

import time
import threading
import unittest

from vibe_monitor.daemon import NotificationDispatcher
from vibe_monitor.model import AgentEvent, EventType


class _RecordingNotifier:
    def __init__(self) -> None:
        self.events: list[AgentEvent] = []

    def send(self, event: AgentEvent) -> None:
        self.events.append(event)


class NotificationDispatcherTests(unittest.TestCase):
    def test_new_work_cancels_pending_completion(self) -> None:
        notifier = _RecordingNotifier()
        dispatcher = NotificationDispatcher((notifier,), completion_delay_seconds=0.05)
        dispatcher.start()
        try:
            dispatcher.observe(
                AgentEvent("codex", "s1", EventType.RUN_COMPLETED, turn_id="t1"),
                notification_required=True,
            )
            dispatcher.observe(
                AgentEvent("codex", "s1", EventType.RUN_STARTED, turn_id="t2"),
                notification_required=False,
            )
            time.sleep(0.1)
            self.assertEqual([], notifier.events)
        finally:
            dispatcher.close()

    def test_attention_is_delivered_without_completion_delay(self) -> None:
        notifier = _RecordingNotifier()
        dispatcher = NotificationDispatcher((notifier,), completion_delay_seconds=10)
        dispatcher.start()
        try:
            event = AgentEvent("claude", "s1", EventType.USER_ACTION_REQUIRED)
            dispatcher.observe(event, notification_required=True)
            deadline = time.monotonic() + 1
            while not notifier.events and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual([event], notifier.events)
        finally:
            dispatcher.close()

    def test_session_end_does_not_cancel_pending_completion(self) -> None:
        notifier = _RecordingNotifier()
        dispatcher = NotificationDispatcher((notifier,), completion_delay_seconds=0.03)
        dispatcher.start()
        try:
            completed = AgentEvent("hermes", "s1", EventType.RUN_COMPLETED)
            dispatcher.observe(completed, notification_required=True)
            dispatcher.observe(
                AgentEvent("hermes", "s1", EventType.SESSION_IDLE),
                notification_required=False,
            )
            deadline = time.monotonic() + 1
            while not notifier.events and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual([completed], notifier.events)
        finally:
            dispatcher.close()

    def test_session_end_does_not_drop_queued_failure(self) -> None:
        class BlockingNotifier:
            def __init__(self) -> None:
                self.entered = threading.Event()
                self.release = threading.Event()
                self.events: list[AgentEvent] = []

            def send(self, event: AgentEvent) -> None:
                if event.session_id == "blocker":
                    self.entered.set()
                    self.release.wait(timeout=1)
                self.events.append(event)

        notifier = BlockingNotifier()
        dispatcher = NotificationDispatcher((notifier,), completion_delay_seconds=0)
        dispatcher.start()
        try:
            dispatcher.observe(
                AgentEvent("claude", "blocker", EventType.USER_ACTION_REQUIRED),
                notification_required=True,
            )
            self.assertTrue(notifier.entered.wait(timeout=1))
            failed = AgentEvent("claude", "target", EventType.RUN_FAILED)
            dispatcher.observe(failed, notification_required=True)
            dispatcher.observe(
                AgentEvent("claude", "target", EventType.SESSION_IDLE),
                notification_required=False,
            )
            notifier.release.set()
            deadline = time.monotonic() + 1
            while len(notifier.events) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(
                ["blocker", "target"],
                [event.session_id for event in notifier.events],
            )
            self.assertIs(EventType.RUN_FAILED, notifier.events[-1].event_type)
        finally:
            notifier.release.set()
            dispatcher.close()

    def test_bounded_queue_prefers_failure_over_completion(self) -> None:
        class BlockingNotifier:
            def __init__(self) -> None:
                self.entered = threading.Event()
                self.release = threading.Event()
                self.events: list[AgentEvent] = []

            def send(self, event: AgentEvent) -> None:
                if event.session_id == "blocker":
                    self.entered.set()
                    self.release.wait(timeout=1)
                self.events.append(event)

        notifier = BlockingNotifier()
        dispatcher = NotificationDispatcher(
            (notifier,),
            completion_delay_seconds=0,
            max_pending_per_channel=1,
        )
        dispatcher.start()
        try:
            dispatcher.observe(
                AgentEvent("codex", "blocker", EventType.USER_ACTION_REQUIRED),
                notification_required=True,
            )
            self.assertTrue(notifier.entered.wait(timeout=1))
            dispatcher.observe(
                AgentEvent("codex", "completed", EventType.RUN_COMPLETED),
                notification_required=True,
            )
            dispatcher.observe(
                AgentEvent("codex", "failed", EventType.RUN_FAILED),
                notification_required=True,
            )
            notifier.release.set()
            deadline = time.monotonic() + 1
            while len(notifier.events) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(
                ["blocker", "failed"],
                [event.session_id for event in notifier.events],
            )
        finally:
            notifier.release.set()
            dispatcher.close()

    def test_retryable_failure_is_retried_without_blocking_other_channel(self) -> None:
        class FlakyNotifier:
            def __init__(self) -> None:
                self.attempts = 0
                self.events: list[AgentEvent] = []

            def send(self, event: AgentEvent) -> None:
                self.attempts += 1
                if self.attempts == 1:
                    raise RuntimeError("temporary outage")
                self.events.append(event)

        flaky = FlakyNotifier()
        healthy = _RecordingNotifier()
        dispatcher = NotificationDispatcher(
            (flaky, healthy),
            completion_delay_seconds=0,
            retry_delays=(0.02,),
        )
        dispatcher.start()
        try:
            event = AgentEvent("claude", "s1", EventType.USER_ACTION_REQUIRED)
            dispatcher.observe(event, notification_required=True)
            deadline = time.monotonic() + 1
            while (not flaky.events or not healthy.events) and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual([event], healthy.events)
            self.assertEqual([event], flaky.events)
            self.assertEqual(2, flaky.attempts)
        finally:
            dispatcher.close()

    def test_queued_completion_is_dropped_after_new_work(self) -> None:
        class BlockingNotifier:
            def __init__(self) -> None:
                self.entered = threading.Event()
                self.release = threading.Event()
                self.events: list[AgentEvent] = []

            def send(self, event: AgentEvent) -> None:
                if event.session_id == "blocker":
                    self.entered.set()
                    self.release.wait(timeout=1)
                self.events.append(event)

        notifier = BlockingNotifier()
        dispatcher = NotificationDispatcher((notifier,), completion_delay_seconds=0)
        dispatcher.start()
        try:
            dispatcher.observe(
                AgentEvent("codex", "blocker", EventType.USER_ACTION_REQUIRED),
                notification_required=True,
            )
            self.assertTrue(notifier.entered.wait(timeout=1))
            dispatcher.observe(
                AgentEvent("codex", "target", EventType.RUN_COMPLETED),
                notification_required=True,
            )
            dispatcher.observe(
                AgentEvent("codex", "target", EventType.RUN_STARTED),
                notification_required=False,
            )
            notifier.release.set()
            deadline = time.monotonic() + 1
            while len(notifier.events) < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.03)
            self.assertEqual(["blocker"], [event.session_id for event in notifier.events])
        finally:
            notifier.release.set()
            dispatcher.close()

    def test_idle_invalidates_retrying_attention_but_preserves_completion(self) -> None:
        class AlwaysFailingNotifier:
            def __init__(self) -> None:
                self.attempts = 0

            def send(self, _event: AgentEvent) -> None:
                self.attempts += 1
                raise RuntimeError("offline")

        notifier = AlwaysFailingNotifier()
        dispatcher = NotificationDispatcher(
            (notifier,), completion_delay_seconds=0, retry_delays=(0.05,)
        )
        dispatcher.start()
        try:
            dispatcher.observe(
                AgentEvent("claude", "s1", EventType.USER_ACTION_REQUIRED),
                notification_required=True,
            )
            deadline = time.monotonic() + 1
            while notifier.attempts < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            dispatcher.observe(
                AgentEvent("claude", "s1", EventType.SESSION_IDLE),
                notification_required=False,
            )
            time.sleep(0.1)
            self.assertEqual(1, notifier.attempts)
        finally:
            dispatcher.close()


if __name__ == "__main__":
    unittest.main()
