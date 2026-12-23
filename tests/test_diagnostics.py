from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from vibe_monitor import diagnostics
from vibe_monitor.cli import _handle_hook
from vibe_monitor.daemon import MonitorService
from vibe_monitor.indicator import IndicatorController
from vibe_monitor.model import AgentEvent, EventType, MonitorState


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ, {"VIBE_MONITOR_STATE_DIR": self.temp.name})
        env.start()
        self.addCleanup(env.stop)
        warned = patch.object(diagnostics, "_WARNED", False)
        warned.start()
        self.addCleanup(warned.stop)

    def entries(self):
        return [json.loads(line) for line in diagnostics.log_path().read_text().splitlines()]

    def controller(self, snapshot):
        controller = object.__new__(IndicatorController)
        controller._indicator = Mock()
        controller._status_item = Mock()
        controller._details_item = Mock()
        controller._update_session_menu = Mock()
        controller._demo_state_provider = Mock(return_value=None)
        controller._snapshot_provider = Mock(return_value=snapshot)
        controller._set_demo_state = Mock()
        controller._codex_usage = Mock()
        controller._antigravity_usage = Mock()
        return controller

    def test_hook_daemon_and_display_are_correlated_without_private_content(self):
        secret = "PRIVATE-ACCOUNT-TOKEN-PROMPT"
        payload = {"conversationId": secret, "workspacePaths": [f"/private/{secret}"],
                   "lastUserInput": secret, "toolCall": {"name": "run_command", "args": secret},
                   "invocationNum": 7, "stepIdx": 12}
        service = MonitorService()
        self.addCleanup(service.close)
        out = io.StringIO()
        with patch("sys.stdin", io.StringIO(json.dumps(payload))), redirect_stdout(out), \
             patch("vibe_monitor.cli.send_event", side_effect=lambda event, **kw:
                   service.handle({"op": "event", "event": event})):
            result = _handle_hook("antigravity", strict=True, event_name="PreToolUse")
        snapshot = service.handle({"op": "snapshot"})["snapshot"]
        self.controller(snapshot).poll_once()
        rows = self.entries()
        self.assertEqual(0, result)
        self.assertEqual("", out.getvalue())
        self.assertNotIn(secret, diagnostics.log_path().read_text())
        self.assertEqual(1, len({row["session"] for row in rows if "session" in row}))
        applied = next(row for row in rows if row["action"] == "event_applied")
        self.assertTrue(applied["accepted"])
        self.assertEqual("working", applied["current_state"])
        self.assertEqual("working", rows[-1]["display_state"])
        self.assertEqual(["antigravity"], rows[-1]["providers"])
        self.assertEqual(8 * 3600, datetime.fromisoformat(rows[-1]["time"]).utcoffset().total_seconds())

    def test_allowlist_excludes_payload_summary_errors_and_unknown_text(self):
        secret = "SECRET-MUST-NOT-BE-LOGGED"
        event = AgentEvent(secret, secret, EventType.RUN_STARTED, project=secret,
                           summary=secret, metadata={"source_event": secret, "token": secret})
        diagnostics.record("daemon", "event_applied", event=event, error=ValueError(secret),
                           payload=secret, summary=secret, termination_reason=secret,
                           snapshot={"aggregate_state": secret, "counts": {secret: 1},
                                     "sessions": [{"provider": secret, "state": secret}]})
        self.assertNotIn(secret, diagnostics.log_path().read_text())
        self.assertEqual("ValueError", self.entries()[0]["error_type"])

    def test_rotation_is_bounded_and_files_are_private(self):
        with patch.object(diagnostics, "MAX_BYTES", 700):
            for index in range(60):
                diagnostics.record("hook", "received", invocation=index)
        paths = list(diagnostics.log_path().parent.glob("status.log*"))
        self.assertEqual(4, len(paths))
        for path in paths:
            self.assertLessEqual(path.stat().st_size, 700)
            self.assertEqual(0o600, path.stat().st_mode & 0o777)
            for line in path.read_text().splitlines():
                json.loads(line)
        self.assertEqual(0o700, diagnostics.log_path().parent.stat().st_mode & 0o777)
        self.assertEqual(59, self.entries()[-1]["invocation"])

    def test_concurrent_processes_keep_complete_records_during_rotation(self):
        script = ("from vibe_monitor import diagnostics as d; d.MAX_BYTES=12000; "
                  "[d.record('hook','received',invocation=i) for i in range(40)]")
        processes = [subprocess.Popen([sys.executable, "-c", script],
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(4)]
        for process in processes:
            out, err = process.communicate(timeout=10)
            self.assertEqual((0, b"", b""), (process.returncode, out, err))
        rows = [json.loads(line) for path in diagnostics.log_path().parent.glob("status.log*")
                for line in path.read_text().splitlines()]
        self.assertEqual(160, len(rows))
        self.assertEqual(160, len({(row["pid"], row["invocation"]) for row in rows}))

    def test_write_failure_preserves_hook_delivery_and_warns_without_content(self):
        output = io.StringIO()
        with patch("vibe_monitor.diagnostics._append", side_effect=OSError("PRIVATE")), \
             patch("sys.stdin", io.StringIO('{"conversationId":"s"}')), \
             patch("vibe_monitor.cli.send_event", return_value={"accepted": True}) as send, \
             redirect_stdout(output), self.assertLogs("vibe_monitor.diagnostics", "WARNING") as captured:
            result = _handle_hook("antigravity", strict=True, event_name="PreInvocation")
        self.assertEqual(0, result)
        send.assert_called_once()
        self.assertEqual("", output.getvalue())
        self.assertEqual(1, len(captured.output))
        self.assertNotIn("PRIVATE", captured.output[0])

    def test_busy_log_lock_cannot_stall_a_hook(self):
        import fcntl
        diagnostics.record("hook", "started")
        with (diagnostics.log_path().parent / ".lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            started = time.monotonic()
            with self.assertLogs("vibe_monitor.diagnostics", "WARNING"):
                diagnostics.record("hook", "received")
            self.assertLess(time.monotonic() - started, 0.3)
        self.assertEqual(1, len(self.entries()))

    def test_log_symlink_is_not_followed(self):
        target = Path(self.temp.name) / "private.txt"
        target.write_text("untouched")
        path = diagnostics.log_path()
        path.parent.mkdir()
        path.symlink_to(target)
        with self.assertLogs("vibe_monitor.diagnostics", "WARNING"):
            diagnostics.record("hook", "started")
        self.assertEqual("untouched", target.read_text())

    def test_codex_memory_filter_logs_reason_without_paths_or_session_id(self):
        home = Path(self.temp.name) / "PRIVATE"
        payload = {"hook_event_name": "PostToolUse", "session_id": "PRIVATE-session",
                   "cwd": str(home / "memories"), "transcript_path": None}
        with patch.dict(os.environ, {"CODEX_HOME": str(home)}), \
             patch("sys.stdin", io.StringIO(json.dumps(payload))), \
             patch("vibe_monitor.cli._linux_codex_hook_is_app_server", return_value=False), \
             patch("vibe_monitor.cli.send_event") as send:
            self.assertEqual(0, _handle_hook("codex", strict=True))
        send.assert_not_called()
        entry = self.entries()[-1]
        self.assertEqual(("ignored", "codex_memory"), (entry["action"], entry["reason"]))
        self.assertNotIn("PRIVATE", diagnostics.log_path().read_text())

    def test_delivery_failure_and_ignored_stop_are_visible(self):
        with patch("sys.stdin", io.StringIO('{"conversationId":"s"}')), \
             patch("vibe_monitor.cli.send_event", side_effect=TimeoutError("PRIVATE")), \
             redirect_stderr(io.StringIO()):
            self.assertEqual(0, _handle_hook("antigravity", strict=False, event_name="PreInvocation"))
        self.assertEqual("TimeoutError", self.entries()[-1]["error_type"])
        self.assertEqual("failed", self.entries()[-1]["action"])
        with patch("sys.stdin", io.StringIO('{"conversationId":"s"}')):
            self.assertEqual(0, _handle_hook("antigravity", strict=True, event_name="Stop"))
        self.assertEqual(0, self.entries()[-1]["events"])
        self.assertNotIn("PRIVATE", diagnostics.log_path().read_text())

    def test_rejected_events_explain_why_state_did_not_change(self):
        service = MonitorService()
        self.addCleanup(service.close)
        def emit(kind, when):
            event = AgentEvent("antigravity", "s", kind, occurred_at=when)
            return service.handle({"op": "event", "event": event.to_dict()})
        emit(EventType.RUN_STARTED, "2026-12-09T07:00:00Z")
        emit(EventType.RUN_STARTED, "2026-12-09T07:00:00Z")
        emit(EventType.SESSION_IDLE, "2026-12-09T06:00:00Z")
        emit(EventType.RUN_FAILED, "2026-12-09T07:01:00Z")
        emit(EventType.SESSION_IDLE, "2026-12-09T07:02:00Z")
        self.assertEqual(["duplicate_event", "older_event", "sticky_error"],
                         [row["reason"] for row in self.entries() if not row["accepted"]])
        service.handle({"op": "clear_errors"})
        service.handle({"op": "clear_errors"})
        self.assertEqual([1, 0], [row["cleared"] for row in self.entries() if "cleared" in row])

    def test_display_heartbeat_manual_refresh_and_clear_capture_unchanged_state(self):
        controller = self.controller({"aggregate_state": "working", "counts": {"working": 1}})
        with patch("vibe_monitor.indicator.time.monotonic", return_value=100):
            controller.poll_once()
            controller.poll_once()
            self.assertEqual(1, len(self.entries()))
        with patch("vibe_monitor.indicator.time.monotonic", return_value=161):
            controller.poll_once()
            self.assertEqual(2, len(self.entries()))
            controller._on_refresh(None)
            self.assertEqual(["manual_refresh", "display_requested"],
                             [row["action"] for row in self.entries()[-2:]])
            self.assertNotEqual(self.entries()[-3]["alternate_icon"], self.entries()[-1]["alternate_icon"])
            refreshed_icon = self.entries()[-1]["alternate_icon"]
            with patch("vibe_monitor.indicator._clear_error_state"):
                controller._on_clear_errors(None)
            self.assertEqual(["manual_clear_errors", "display_requested"],
                             [row["action"] for row in self.entries()[-2:]])
            self.assertEqual(refreshed_icon, self.entries()[-1]["alternate_icon"])

    def test_display_tracks_error_recovery_and_demo_separately(self):
        controller = self.controller({"aggregate_state": "working"})
        controller._snapshot_provider.side_effect = ConnectionError("PRIVATE")
        controller.poll_once()
        controller._snapshot_provider.side_effect = None
        controller.poll_once()
        controller._demo_state_provider.return_value = MonitorState.IDLE
        controller.poll_once()
        self.assertEqual(["unavailable", "live", "demo"], [row["mode"] for row in self.entries()])
        self.assertNotIn("PRIVATE", diagnostics.log_path().read_text())


if __name__ == "__main__":
    unittest.main()
