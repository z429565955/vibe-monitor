from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from vibe_monitor.config import load_config
from vibe_monitor.daemon import MonitorService, NotificationDispatcher
from vibe_monitor.indicator import IndicatorController, format_session_rows
from vibe_monitor.model import AgentEvent, EventType, REPLY_EVENTS
from vibe_monitor.orca_notifications import is_internal_reply


TERMINAL = "term_12345678-1234-4567-8901-123456789012"
POINTER = f"You have 1 orchestration message. Run `orca-ide orchestration check --terminal {TERMINAL}`."
TASK = "task_0123456789ab"
BRIEF = ("You are working inside Orca, a multi-agent IDE. You are a dispatched worker.\n"
         f"Your coordinator receives mail you send with no recipient.\nYour task ID is: {TASK}\n\n")
STOP = datetime(2026, 12, 23, 1, 20, tzinfo=timezone.utc)
EVENT = AgentEvent("codex", "agent", EventType.RUN_COMPLETED, occurred_at=STOP.isoformat(),
                   turn_id="one", metadata={"source_event": "Stop"})


class OrcaReplyTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=root))
        orca = root / ".config/orca"
        (orca / "agent-hooks").mkdir(parents=True)
        self.status = sqlite3.connect(orca / "agent-hooks/last-status.db", isolation_level=None)
        self.addCleanup(self.status.close)
        self.mail = sqlite3.connect(orca / "orchestration.db", isolation_level=None)
        self.addCleanup(self.mail.close)
        self.status.execute("CREATE TABLE rows(value)")
        self.mail.executescript("""
            CREATE TABLE messages(id,sequence,run_id,from_handle,to_handle,sender_pane_key,type,
                                  created_at,delivered_at,read,reply_to,payload);
            CREATE TABLE runs(id,coordinator_handle,coordinator_pane_key);
            CREATE TABLE dispatch_contexts(id,task_id,run_id,assignee_handle,assignee_pane_key,status);
            INSERT INTO runs VALUES('r','boss','chief');
        """)
        self.mail.execute("""INSERT INTO messages VALUES
            ('in',1,'r','boss',?,'chief','question','2026-12-23T01:18:59Z','2026-12-23T01:19:00Z',1,NULL,NULL),
            ('out',2,'r',?,'boss','agent-pane','status','2026-12-23T01:19:56Z',NULL,0,NULL,NULL)""",
                          (TERMINAL, TERMINAL))
        self.completion()

    def completion(self, prompt=POINTER, **changes):
        stop = int(STOP.timestamp() * 1000)
        row = dict(source="codex", providerSession={"id": "agent"}, paneKey="agent-pane",
                   turnStartedAt=stop-60000, turnEndedAt=stop, turnEndDisposition="identified",
                   payload={"prompt": prompt, "state": "done"},
                   hostTurn={"owner": "codex:agent", "currentTurnKey": "turn:one",
                             "completed": {"turnKey": "turn:one", "endedAt": stop}})
        self.status.execute("DELETE FROM rows")
        self.status.execute("INSERT INTO rows VALUES(?)", (json.dumps({**row, **changes}),))

    def test_direct_reply_and_verified_return_to_coordinator(self):
        for kind in REPLY_EVENTS:
            self.assertTrue(is_internal_reply(replace(EVENT, event_type=kind)))
        self.mail.execute("UPDATE messages SET to_handle='run:r' WHERE id='out'")
        self.assertTrue(is_internal_reply(EVENT))
        self.mail.execute("UPDATE runs SET coordinator_pane_key='other'")
        self.assertFalse(is_internal_reply(EVENT))

    def test_explicit_reply_requires_exact_parent_and_recipient(self):
        self.mail.execute("UPDATE messages SET reply_to='in',sender_pane_key=NULL WHERE id='out'")
        self.assertTrue(is_internal_reply(EVENT))
        self.mail.execute("UPDATE messages SET reply_to='other' WHERE id='out'")
        self.assertFalse(is_internal_reply(EVENT))

    def test_human_prompt_coordinator_mixed_input_and_unanswered_wake_stay_visible(self):
        for prompt in ("human", "Please inspect " + POINTER, POINTER + " more",
                       POINTER.replace("--terminal", "--run run_r --terminal")):
            self.completion(prompt)
            self.assertFalse(is_internal_reply(EVENT))
        self.completion()
        self.mail.execute("UPDATE runs SET coordinator_pane_key='agent-pane'")
        self.assertFalse(is_internal_reply(EVENT))
        self.mail.execute("UPDATE runs SET coordinator_pane_key='chief'")
        self.mail.execute("DELETE FROM messages WHERE id='out'")
        self.assertFalse(is_internal_reply(EVENT))

    def test_unrelated_mail_or_wrong_turn_does_not_silence(self):
        for changes in ({"session_id": "other"}, {"turn_id": "two"}, {"provider": "claude"},
                        {"metadata": {"source_event": "Stop", "session_id_inferred": True}},
                        {"metadata": {}}, {"occurred_at": "2026-12-23T01:19:45Z"},
                        {"occurred_at": "bad"}, {"event_type": EventType.RUN_FAILED},
                        {"event_type": EventType.USER_ACTION_REQUIRED}):
            self.assertFalse(is_internal_reply(replace(EVENT, **changes)))
        for field, value in (("type", "question"), ("type", "escalation"), ("to_handle", "wrong"),
                             ("from_handle", "other"), ("sender_pane_key", "another"),
                             ("created_at", "2026-12-23T01:17:00Z"), ("run_id", "different")):
            previous = self.mail.execute(f"SELECT {field} FROM messages WHERE id='out'").fetchone()
            self.mail.execute(f"UPDATE messages SET {field}=? WHERE id='out'", (value,))
            self.assertFalse(is_internal_reply(EVENT), (field, value))
            self.mail.execute(f"UPDATE messages SET {field}=? WHERE id='out'", previous)

    def test_ambiguous_missing_and_incompatible_evidence_keeps_notifications(self):
        self.status.execute("INSERT INTO rows SELECT * FROM rows")
        self.assertFalse(is_internal_reply(EVENT))
        self.completion(turnEndDisposition="unknown")
        self.assertFalse(is_internal_reply(EVENT))
        self.completion()
        self.mail.execute("DROP TABLE messages")
        with self.assertLogs("vibe_monitor.orca_notifications", "WARNING"):
            self.assertFalse(is_internal_reply(EVENT))
        with patch.object(Path, "is_file", return_value=False):
            self.assertFalse(is_internal_reply(EVENT))

    def test_worker_done_needs_matching_dispatch_task_and_success(self):
        self.completion(BRIEF)
        self.assertFalse(is_internal_reply(EVENT))
        self.mail.execute("INSERT INTO dispatch_contexts VALUES('d',?,'r',?,'agent-pane','completed')",
                          (TASK, TERMINAL))
        payload = {"dispatchId": "d", "taskId": TASK, "outcome": "succeeded"}
        self.mail.execute("UPDATE messages SET type='worker_done',to_handle='run:r',payload=? WHERE id='out'",
                          (json.dumps(payload),))
        self.assertTrue(is_internal_reply(EVENT))
        self.completion(BRIEF.replace(TASK, "task_0123456789ac"))
        self.assertFalse(is_internal_reply(EVENT))
        self.completion()
        self.assertTrue(is_internal_reply(EVENT))
        for field, value in (("outcome", "failed"), ("taskId", "another"), ("dispatchId", "other")):
            self.mail.execute("UPDATE messages SET payload=? WHERE id='out'", (json.dumps({**payload, field: value}),))
            self.assertFalse(is_internal_reply(EVENT))


class NotificationModeTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "config.toml"
        self.enterContext(patch.dict(os.environ, {"VIBE_MONITOR_CONFIG": str(self.path),
                                                   "VIBE_MONITOR_STATE_DIR": directory}))

    def test_panel_changes_only_mode_and_reloads_running_service(self):
        self.path.write_text("[notifications]\ncompletion_delay_seconds=12\n[notifications.desktop]\nenabled=false\n")
        self.path.chmod(0o600)
        previous = load_config()
        self.assertFalse(previous.notifications.smart_notifications)
        panel = object.__new__(IndicatorController)
        panel.poll_once = Mock()
        service = MonitorService()
        self.addCleanup(service.close)
        with patch("vibe_monitor.transport.send_request", side_effect=lambda req, **kw: service.handle(req)), \
             patch.dict(os.environ, VIBE_MONITOR_FEISHU_APP_SECRET="environment-only"):
            for smart in (True, False):
                panel._on_notification_mode(None, smart)
                self.assertEqual(smart, service.handle({"op": "snapshot"})["snapshot"]["smart_notifications"])
                saved = load_config(apply_environment=False).notifications
                self.assertEqual(replace(previous.notifications, smart_notifications=smart), saved)
                self.assertNotIn("environment-only", self.path.read_text())

    def test_background_decision_is_shared_and_preserves_state_errors_and_attention(self):
        results = [[], []]
        finished = [threading.Event(), threading.Event()]
        def target(index):
            def send(event):
                results[index].append(event)
                if event.session_id == "end":
                    finished[index].set()
            return Mock(send=send)
        dispatcher = NotificationDispatcher([target(0), target(1)], completion_delay_seconds=0,
                                            smart_notifications=True)
        service = MonitorService(dispatcher=dispatcher)
        self.addCleanup(service.close)
        self.addCleanup(dispatcher.close)
        dispatcher.start()
        caller = threading.get_ident()
        threads = []
        def check(event):
            threads.append(threading.get_ident())
            return event.session_id == "agent"
        with patch("vibe_monitor.daemon.is_internal_reply", side_effect=check):
            events = [EVENT, replace(EVENT, session_id="error", event_type=EventType.RUN_FAILED),
                      replace(EVENT, session_id="pending", event_type=EventType.USER_ACTION_REQUIRED),
                      replace(EVENT, session_id="end")]
            for event in events:
                service.handle({"op": "event", "event": event.to_dict()})
            self.assertTrue(all(done.wait(2) for done in finished))
        self.assertNotIn(caller, threads)
        self.assertEqual(len(threads), 2)
        for seen in results:
            self.assertEqual(events[1:], seen)
        self.assertEqual(4, len(service.handle({"op": "snapshot"})["snapshot"]["sessions"]))

    def test_all_mode_never_inspects_orca(self):
        sent = threading.Event()
        dispatcher = NotificationDispatcher([Mock(send=lambda e: sent.set())], completion_delay_seconds=0)
        self.addCleanup(dispatcher.close)
        dispatcher.start()
        with patch("vibe_monitor.daemon.is_internal_reply") as lookup:
            dispatcher.submit(EVENT)
            self.assertTrue(sent.wait(2))
            lookup.assert_not_called()

    def test_menu_rows_use_activity_not_private_text_or_full_paths(self):
        session = {"provider": "codex", "state": "idle", "project": "/private/work/Project",
                   "summary": "private", "session_id": "private", "updated_at": STOP.isoformat()}
        rows = format_session_rows({"sessions": [{**session, "state": "needs_action"}] + [session]*20})
        self.assertEqual(8, len(rows))
        self.assertIn("需要判断 · Codex · Project", rows[0])
        self.assertNotIn("private", str(rows))
        self.assertEqual(["尚无会话"], format_session_rows({}))
