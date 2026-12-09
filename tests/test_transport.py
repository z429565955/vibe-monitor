from __future__ import annotations

import threading
import unittest

from vibe_monitor.daemon import MonitorService, _build_server
from vibe_monitor.model import AgentEvent, EventType
from vibe_monitor.transport import (
    Endpoint,
    parse_endpoint,
    request_snapshot,
    send_event,
    send_request,
)


class TransportTests(unittest.TestCase):
    def setUp(self) -> None:

        self.service = MonitorService(
        )
        self.server = _build_server(
            Endpoint(kind="tcp", host="127.0.0.1", port=0),
            self.service,
        )
        host, port = self.server.server_address
        self.endpoint = Endpoint(kind="tcp", host=host, port=port)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.service.close()

    def test_event_round_trip(self) -> None:
        event = AgentEvent("claude", "session-1", EventType.RUN_STARTED, turn_id="turn-1")
        response = send_event(event.to_dict(), endpoint=self.endpoint)
        self.assertTrue(response["accepted"])
        snapshot = request_snapshot(endpoint=self.endpoint)
        self.assertEqual("working", snapshot["aggregate_state"])
        self.assertEqual("claude", snapshot["sessions"][0]["provider"])

    def test_relative_unix_endpoint_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            parse_endpoint("unix://relative.sock")

    def test_retired_control_operations_are_rejected_over_socket(self):
        for operation in ("approval_create", "approval_wait", "approval_cancel",
                          "codex_question_finish", "mobile_takeover_set"):
            with self.subTest(operation=operation), self.assertRaisesRegex(RuntimeError, "unknown operation"):
                send_request({"op": operation, "enabled": True, "approval_id": "old"}, endpoint=self.endpoint)
        snapshot = request_snapshot(endpoint=self.endpoint)
        self.assertNotIn("mobile_takeover", snapshot)


if __name__ == "__main__":
    unittest.main()
