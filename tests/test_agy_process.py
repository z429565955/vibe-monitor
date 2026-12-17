from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from vibe_monitor import agy_process
from vibe_monitor.cli import _handle_hook
from vibe_monitor.daemon import MonitorService
from vibe_monitor.model import AgentEvent, EventType
from vibe_monitor.state import StateEngine
from vibe_monitor.state_store import JsonStateStore


class AgyProcessTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(directory)
        self.enterContext(patch.dict(os.environ, {"VIBE_MONITOR_STATE_DIR": directory}))

    def test_hook_follows_command_shell_but_never_uses_a_payload_pid(self):
        payload = json.dumps({"conversationId": "session", "agy_owner": [44, 55]})
        for name, expected in (("agy", (12, 123)), ("antigravity", None), ("python", None)):
            with self.subTest(exe=name), patch("sys.platform", "linux"), \
                 patch("os.getppid", return_value=13), patch("os.getuid", return_value=20, create=True), \
                 patch("pathlib.Path.stat", return_value=Mock(st_uid=20)), \
                 patch("pathlib.Path.readlink", side_effect=[Path("/bin/dash"), Path("/bin") / name]), \
                 patch("vibe_monitor.agy_process._stat", side_effect=[(b"S", 12, 456), (b"S", 1, 123)]), \
                 patch("sys.stdin", io.StringIO(payload)), patch("vibe_monitor.cli.record_diagnostic"), \
                 patch("vibe_monitor.cli.send_event") as send:
                self.assertEqual(0, _handle_hook("antigravity", event_name="PreInvocation", strict=True))
                wire = send.call_args.args[0]
                self.assertEqual(expected, wire.get("agy_owner"))
                self.assertNotIn("agy_owner", wire["metadata"])

    def test_exit_requires_missing_process_zombie_or_different_start_time(self):
        for state, start, exited in (("S", 777, False), ("Z", 777, True), ("R", 888, True)):
            stat = f"28 (weird ) name) {state} 12 " + "0 " * 17 + str(start)
            with patch.object(Path, "read_bytes", return_value=stat.encode()):
                self.assertEqual(exited, agy_process.has_exited((28, 777)))
        for error, proc_available, exited in (
            (FileNotFoundError(), True, True), (FileNotFoundError(), False, False),
            (PermissionError(), True, False), (ValueError(), True, False),
        ):
            with patch("vibe_monitor.agy_process._stat", side_effect=error), \
                 patch.object(Path, "is_file", return_value=proc_available):
                self.assertEqual(exited, agy_process.has_exited((28, 777)))

    def test_only_exited_active_sessions_idle_without_completion_or_private_metadata(self):
        dispatcher = Mock()
        service = MonitorService(dispatcher=dispatcher)
        self.addCleanup(service.close)
        started = EventType.RUN_STARTED
        for provider, session, kind, owner in (
            ("antigravity", "closed", started, [11, 88]),
            ("antigravity", "waiting", EventType.USER_ACTION_REQUIRED, [11, 88]),
            ("antigravity", "live", started, [12, 99]),
            ("antigravity", "unknown", started, None),
            ("antigravity", "bad", started, [True, "x"]),
            ("antigravity", "failed", EventType.RUN_FAILED, [11, 88]),
            ("codex", "other", started, [11, 88]),
        ):
            event = AgentEvent(provider, session, kind).to_dict()
            service.handle({"op": "event", "event": dict(event, agy_owner=owner)})
        dispatcher.reset_mock()
        with patch("vibe_monitor.agy_process.has_exited", side_effect=lambda o: o == (11, 88)):
            service.check_agy_processes()
            service.check_agy_processes()
        snapshot = service.handle({"op": "snapshot"})["snapshot"]
        self.assertNotIn("agy_owner", repr(snapshot))
        self.assertEqual({s["session_id"]: s["state"] for s in snapshot["sessions"]}, {
            "closed": "idle", "waiting": "idle", "live": "working", "unknown": "working",
            "bad": "working", "failed": "error", "other": "working",
        })
        dispatcher.observe.assert_not_called()
        dispatcher.invalidate_sessions.assert_called_once()
        self.assertEqual(set(dispatcher.invalidate_sessions.call_args.args[0]),
                         {"antigravity:closed", "antigravity:waiting"})
        log = (self.root / "diagnostics/status.log").read_text()
        self.assertEqual(2, log.count("agy_process_exited"))
        self.assertNotIn("agy_owner", log)

    def test_same_boot_restart_preserves_latest_owner_of_long_running_task(self):
        store = JsonStateStore(self.root / "state.json", boot_id="boot")
        service = MonitorService(state_store=store)
        start = datetime.now(timezone.utc) - timedelta(days=3)
        try:
            for offset, pid in ((0, 10), (2, 20), (1, 10)):
                event = AgentEvent("antigravity", "s", EventType.RUN_STARTED,
                                   occurred_at=(start + timedelta(seconds=offset)).isoformat())
                service.handle({"op": "event", "event": dict(event.to_dict(), agy_owner=[pid, 99])})
        finally:
            service.close()
        restored = store.load()
        self.assertEqual([20, 99], restored["sessions"][0]["agy_owner"])
        engine = StateEngine()
        engine.restore(restored)
        with patch("vibe_monitor.agy_process.has_exited", return_value=True) as check:
            self.assertEqual(1, len(engine.idle_exited_agy()))
            check.assert_called_once_with((20, 99))
        delayed = AgentEvent("antigravity", "s", EventType.RUN_COMPLETED,
                             occurred_at=(start + timedelta(seconds=3)).isoformat())
        self.assertTrue(engine.apply(delayed).notification_required)

    def test_new_activity_without_a_known_owner_detaches_previous_pid(self):
        engine = StateEngine()
        engine.apply(AgentEvent("antigravity", "s", EventType.RUN_STARTED), agy_owner=(20, 99))
        engine.apply(AgentEvent("antigravity", "s", EventType.RUN_STARTED))
        with patch("vibe_monitor.agy_process.has_exited", return_value=True) as check:
            self.assertFalse(engine.idle_exited_agy())
            check.assert_not_called()
        self.assertEqual("working", engine.snapshot()["aggregate_state"])
