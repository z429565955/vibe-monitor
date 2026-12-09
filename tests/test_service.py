from __future__ import annotations

import threading
import time
import signal
import unittest
from unittest.mock import patch

from vibe_monitor.config import (
    AppConfig,
    DesktopNotificationConfig,
    FeishuConfig,
    NotificationConfig,
    WeComConfig,
)
from vibe_monitor.daemon import (
    MonitorService,
    _build_notifiers,
    _install_termination_handlers,
    serve,
)
from vibe_monitor.model import AgentEvent, EventType


class _SlowStateStore:
    enabled = True

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.snapshots: list[object] = []

    def save(self, snapshot: object) -> None:
        self.entered.set()
        self.release.wait(timeout=1)
        self.snapshots.append(snapshot)


class MonitorServiceTests(unittest.TestCase):
    def test_feishu_and_wecom_can_be_enabled_together(self) -> None:
        config = AppConfig(
            notifications=NotificationConfig(
                desktop=DesktopNotificationConfig(enabled=False),
                wecom=WeComConfig(
                    enabled=True,
                    webhook_url=(
                        "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=test-key"
                    ),
                ),
                feishu=FeishuConfig(
                    enabled=True,
                    app_id="cli_test",
                    app_secret="secret",
                    receive_id="ou_target",
                ),
            )
        )


        notifiers = _build_notifiers(config)

        self.assertEqual(
            {"WeComNotifier", "FeishuNotifier"},
            {type(notifier).__name__ for notifier in notifiers},
        )


    def test_state_fsync_is_off_the_request_thread(self) -> None:
        store = _SlowStateStore()
        service = MonitorService(state_store=store)  # type: ignore[arg-type]
        try:
            event = AgentEvent("codex", "s1", EventType.RUN_STARTED)
            started = time.monotonic()
            response = service.handle({"op": "event", "event": event.to_dict()})
            elapsed = time.monotonic() - started

            self.assertTrue(response["ok"])
            self.assertLess(elapsed, 0.5)
            self.assertTrue(store.entered.wait(timeout=1))
        finally:
            store.release.set()
            service.close()
        self.assertEqual(1, len(store.snapshots))

    def test_clear_errors_acknowledges_sticky_failure(self) -> None:
        service = MonitorService()
        failed = AgentEvent("claude", "s1", EventType.RUN_FAILED)
        service.handle({"op": "event", "event": failed.to_dict()})

        response = service.handle({"op": "clear_errors"})

        self.assertEqual(1, response["cleared"])
        self.assertEqual("idle", response["aggregate_state"])

    def test_closed_service_rejects_new_requests(self) -> None:
        service = MonitorService()
        self.assertTrue(service.close())

        with self.assertRaisesRegex(RuntimeError, "shutting down"):
            service.handle({"op": "ping"})

    def test_sigterm_requests_orderly_server_shutdown(self) -> None:
        class FakeServer:
            def __init__(self) -> None:
                self.shutdown_called = threading.Event()

            def shutdown(self) -> None:
                self.shutdown_called.set()

        server = FakeServer()
        previous = signal.getsignal(signal.SIGTERM)
        restore = _install_termination_handlers(server)  # type: ignore[arg-type]
        try:
            handler = signal.getsignal(signal.SIGTERM)
            self.assertTrue(callable(handler))
            handler(signal.SIGTERM, None)  # type: ignore[operator]
            self.assertTrue(server.shutdown_called.wait(timeout=1))
        finally:
            restore()
        self.assertIs(previous, signal.getsignal(signal.SIGTERM))

    def test_server_build_failure_stops_persistence_thread(self) -> None:
        class EnabledStore:
            enabled = True

            def load(self) -> None:
                return None

            def save(self, _snapshot: object) -> None:
                return None

        with (
            patch("vibe_monitor.daemon.JsonStateStore", return_value=EnabledStore()),
            patch("vibe_monitor.daemon._build_notifiers", return_value=[]),
            patch(
                "vibe_monitor.daemon._build_server",
                side_effect=RuntimeError("address already in use"),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "address already in use"):
                serve(config=AppConfig())

        self.assertFalse(
            any(
                thread.name == "vibe-monitor-state-writer" and thread.is_alive()
                for thread in threading.enumerate()
            )
        )


if __name__ == "__main__":
    unittest.main()
