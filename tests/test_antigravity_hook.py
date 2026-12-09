from __future__ import annotations

import io
import json
import os
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from vibe_monitor.cli import main
from vibe_monitor.integration_setup import detect_tools, install_detected_integrations, inspect_integration_statuses
from vibe_monitor.integrations import normalize_hook
from vibe_monitor.integrations.antigravity import recover_orca_stop_reply, recover_stop_reply
from vibe_monitor.model import EventType


class AntigravityHookTests(unittest.TestCase):
    def payload(self, event, **fields):
        return dict(conversationId="conversation-a", workspacePaths=["/workspace/project"],
                    hook_event_name=event, **fields)

    def test_session_and_invocation_lifecycle(self):
        for hook, expected in (("SessionStart", EventType.SESSION_IDLE),
                               ("PreInvocation", EventType.RUN_STARTED)):
            event, = normalize_hook("antigravity", self.payload(hook))
            self.assertEqual(expected, event.event_type)
            self.assertEqual("conversation-a", event.session_id)
            self.assertEqual("/workspace/project", event.project)

    def test_native_questions_need_action_then_resume(self):
        for name in ("ask_question", "ask_permission"):
            for hook, expected in (("PreToolUse", EventType.USER_ACTION_REQUIRED),
                                   ("PostToolUse", EventType.RUN_STARTED)):
                with self.subTest(name=name, hook=hook):
                    event, = normalize_hook("antigravity", self.payload(hook, toolCall={"name": name}))
                    self.assertEqual(expected, event.event_type)

    def test_tool_errors_do_not_report_turn_failure(self):
        for hook in ("PreToolUse", "PostToolUse"):
            event, = normalize_hook("antigravity", self.payload(
                hook, toolCall={"name": "run_command"}, error="failed command"))
            self.assertEqual(EventType.RUN_STARTED, event.event_type)

    def test_stop_only_completes_when_fully_idle(self):
        for idle, expected in ((False, EventType.RUN_STARTED), (True, EventType.RUN_COMPLETED)):
            event, = normalize_hook("antigravity", self.payload(
                "Stop", fullyIdle=idle, terminationReason="model_stop"))
            self.assertEqual(expected, event.event_type)
        for value in (None, "true", 1, [], {}):
            self.assertEqual([], normalize_hook("antigravity", self.payload(
                "Stop", fullyIdle=value, terminationReason="model_stop")))

    def test_native_stop_reaches_notification_only_for_a_finished_turn(self):
        from vibe_monitor.state import StateEngine

        for idle, kind, notify in ((True, EventType.RUN_COMPLETED, True),
                                   (False, EventType.RUN_STARTED, False)):
            for reason in ("NO_TOOL_CALL", "model_stop"):
                with self.subTest(idle=idle, reason=reason):
                    engine = StateEngine()
                    start, = normalize_hook("antigravity", self.payload("PreInvocation"))
                    engine.apply(start)
                    event, = normalize_hook("antigravity", self.payload(
                        "Stop", fullyIdle=idle, terminationReason=reason, finalModelOutput="本轮执行结果", lastUserInput="PRIVATE"))
                    self.assertEqual(kind, event.event_type)
                    self.assertEqual(notify, engine.apply(event).notification_required)
                    self.assertEqual(notify, event.summary == "本轮执行结果")
                    self.assertNotIn("PRIVATE", repr(event))
        self.assertEqual([], normalize_hook("antigravity", self.payload("Stop", terminationReason="NO_TOOL_CALL")))

    def test_stop_error_and_limits_are_failures(self):
        for fields in ({"terminationReason": "ERROR"}, {"terminationReason": "MAX_INVOCATIONS"},
                       {"terminationReason": "MAX_FORCED_INVOCATIONS"}, {"terminationReason": "MAX_TOKEN_BUDGET_EXCEEDED"},
                       {"terminationReason": "error"}, {"terminationReason": "max_steps_exceeded"},
                       {"terminationReason": "model_stop", "error": "private failure"}):
            event, = normalize_hook("antigravity", self.payload("Stop", fullyIdle=True, **fields))
            self.assertEqual(EventType.RUN_FAILED, event.event_type)
            self.assertNotIn("private failure", repr(event))

    def test_cancelled_or_unknown_stop_is_not_completion(self):
        for reason in ("USER_CANCELED", "TERMINAL_STEP_TYPE", "TERMINAL_CUSTOM_HOOK", "INJECTED_RESPONSE",
                       "cancelled", "new_reason", None, []):
            event, = normalize_hook("antigravity", self.payload("Stop", fullyIdle=True, terminationReason=reason))
            self.assertEqual(EventType.SESSION_IDLE, event.event_type)

    def test_invalid_identity_and_unknown_hooks_are_ignored(self):
        for identity in (None, "", " ", 12, [], {}):
            payload = self.payload("PreInvocation")
            payload["conversationId"] = identity
            self.assertEqual([], normalize_hook("antigravity", payload))
        for hook in (None, {}, "PostInvocation", "new_hook"):
            self.assertEqual([], normalize_hook("antigravity", self.payload(hook)))

    def test_only_absolute_workspace_is_used(self):
        for roots, expected in ((["relative", {}, "/worktree/a", "/worktree/b"], "/worktree/a"),
                                ("/wrong/type", None), ([], None)):
            payload = self.payload("PreInvocation")
            payload["workspacePaths"] = roots
            event, = normalize_hook("antigravity", payload)
            self.assertEqual(expected, event.project)

    def test_private_content_and_forged_common_fields_are_discarded(self):
        private = "PRIVATE-MARKER"
        for hook in ("PreToolUse", "PostToolUse", "Stop"):
            payload = self.payload(hook, toolCall={"name": "ask_question", "args": {"question": private}},
                                   lastUserInput=private, transcriptPath=private, artifactDirectoryPath=private,
                                   modelName=private, error=private, reason=private, status=private,
                                   session_id=private, cwd=private, fullyIdle=True, terminationReason="error")
            event, = normalize_hook("antigravity", payload)
            self.assertNotIn(private, json.dumps(event.to_dict()))
            self.assertEqual({"source_event": hook}, event.metadata)

    def test_hook_stdout_stays_empty_even_when_daemon_is_offline(self):
        for offline in (False, True):
            for strict in (False, True):
                output, errors = io.StringIO(), io.StringIO()
                payload = self.payload("forged", toolCall={"name": "ask_permission"})
                with patch("sys.stdin", io.StringIO(json.dumps(payload))), redirect_stdout(output), \
                        redirect_stderr(errors), patch("vibe_monitor.cli.send_event", side_effect=OSError("offline") if offline else None) as send:
                    result = main(["hook", "antigravity", "--event", "PreToolUse"] + (["--strict"] if strict else []))
                self.assertEqual(int(offline and strict), result)
                self.assertEqual("", output.getvalue())
                self.assertEqual("user_action_required", send.call_args.args[0]["event_type"])
                self.assertLessEqual(send.call_args.kwargs["timeout"], 1)

    def test_cli_requires_explicit_event(self):
        with patch("sys.stdin", io.StringIO(json.dumps(self.payload("Stop")))), \
                redirect_stderr(io.StringIO()), patch("vibe_monitor.cli.send_event") as send:
            self.assertEqual(1, main(["hook", "antigravity", "--strict"]))
            send.assert_not_called()


class AntigravityTranscriptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.path = self.home / ".gemini/antigravity-cli/brain/session/.system_generated/logs/transcript.jsonl"
        self.path.parent.mkdir(parents=True)
        self.record = dict(step_index=7, source="MODEL", type="PLANNER_RESPONSE",
                           status="DONE", content="最终回复", thinking="PRIVATE")

    def stop(self, **fields):
        payload = dict(hook_event_name="Stop", fullyIdle=True, terminationReason="NO_TOOL_CALL",
                       conversationId="session", transcriptPath=str(self.path))
        event, = normalize_hook("antigravity", {**payload, **fields})
        return event

    def test_reads_only_current_visible_answer_from_large_history(self):
        self.path.write_bytes(b"x" * (2 * 1024 * 1024) + b"\n" + json.dumps(self.record).encode() + b"\n")
        event = self.stop()
        self.assertEqual("最终回复", event.summary)
        self.assertNotIn("PRIVATE", repr(event))
        self.assertIsNone(self.stop(conversationId="other").summary)
        self.assertNotEqual("最终回复", self.stop(fullyIdle=False).summary)
        self.assertNotEqual("最终回复", self.stop(terminationReason="USER_CANCELED").summary)

    def test_does_not_send_previous_answer_or_unfinished_step(self):
        old = json.dumps(self.record) + "\n"
        for last in (dict(source="USER_EXPLICIT", type="USER_INPUT"), dict(type="GENERIC"),
                     dict(tool_calls=[{"name": "test"}]), dict(status="RUNNING"), dict(content=None)):
            self.path.write_text(old + json.dumps({**self.record, **last}))
            self.assertIsNone(self.stop().summary)
        self.path.write_text(old + '{"incomplete"')
        self.assertIsNone(self.stop().summary)

    def test_truncated_content_requires_matching_full_step(self):
        self.path.write_text(json.dumps({**self.record, "truncated_fields": ["content"]}))
        full = self.path.with_name("transcript_full.jsonl")
        self.assertIsNone(self.stop().summary)
        full.write_text(json.dumps({**self.record, "step_index": 8}))
        self.assertIsNone(self.stop().summary)
        text = "长回复。\n" * 2000
        full.write_text(json.dumps({**self.record, "content": text}))
        self.assertEqual(text.strip(), self.stop().summary)

    def test_missing_unrelated_and_symlinked_files_are_ignored(self):
        outside = self.home / "transcript.jsonl"
        outside.write_text(json.dumps(self.record))
        self.assertIsNone(self.stop().summary)
        self.assertIsNone(self.stop(transcriptPath=str(outside)).summary)
        self.path.symlink_to(outside)
        self.assertIsNone(self.stop().summary)


    def test_native_visible_stop_field_and_local_transcript_hints(self):
        self.path.write_text(json.dumps(self.record))
        for hint in ({"transcriptPath": self.path.as_uri()},
                     {"transcriptPath": None, "transcript_path": str(self.path)},
                     {"transcriptPath": str(self.path.with_name("transcript_full.jsonl"))}):
            self.assertEqual("最终回复", self.stop(**hint).summary)
        self.assertEqual("原生最终回复", self.stop(transcriptPath=None, last_assistant_message="原生最终回复").summary)
        for field in ("finalModelOutput", "final_model_output"):
            self.assertEqual("准确的最终正文", self.stop(transcriptPath=None, **{field: "准确的最终正文"}).summary)
            self.assertIsNone(self.stop(transcriptPath=None, **{field: {"thinking": "private"}}).summary)
            self.assertNotIn("准确的最终正文", repr(self.stop(terminationReason="ERROR", **{field: "准确的最终正文"})))
        self.assertIsNone(self.stop(transcriptPath=None, last_assistant_message={"thinking": "private"}).summary)
        self.assertNotIn("原生最终回复", repr(self.stop(fullyIdle=False, last_assistant_message="原生最终回复")))
        self.assertIsNone(self.stop(transcriptPath="file://other" + str(self.path)).summary)
        os.utime(self.path, (100, 100))
        self.assertIsNone(self.stop().summary)

    def setup_recovery(self):
        session = "955620bd-a1c3-4407-af47-31a028636bf1"
        path = Path(str(self.path).replace("/session/", f"/{session}/"))
        path.parent.mkdir(parents=True)
        stop = datetime(2026, 12, 2, 1, 19, 23, 738964, timezone.utc)
        event = replace(self.stop(conversationId=session, transcriptPath=None), occurred_at=stop.isoformat())
        record = dict(self.record, created_at="2026-12-02T01:18:42Z",
                      truncated_fields=["content"], content="截断的回复")
        text = "本轮完整的测试结果。\n" * 150 + "最后一行。"
        def write(path, record, offset=-0.134):
            path.write_text(json.dumps(record))
            stamp = stop.timestamp() + offset
            os.utime(path, (stamp, stamp))
        write(path, record)
        write(path.with_name("transcript_full.jsonl"), dict(record, truncated_fields=[], content=text))
        return event, path, record, text, write

    def test_recovery_uses_only_current_session_step_and_log_write(self):
        event, path, record, text, write = self.setup_recovery()
        self.assertEqual(text, recover_stop_reply(event))
        other = Path(str(path).replace("antigravity-cli", "antigravity-ide"))
        other.parent.mkdir(parents=True)
        self.assertIsNone(recover_stop_reply(event))
        other.parent.rmdir()
        self.assertIsNone(recover_stop_reply(replace(event, session_id="../session")))
        self.assertIsNone(recover_stop_reply(replace(event, session_id="955620bd-a1c3-4407-af47-31a028636bf2")))
        for bad, offset in ((record, -60), (dict(record, created_at="2026-12-02T01:19:24Z"), 1),
                            (dict(record, type="USER_INPUT"), 0), (dict(record, step_index=8), 0)):
            write(path, bad, offset)
            self.assertIsNone(recover_stop_reply(event))
        path.unlink()
        path.symlink_to(path.with_name("transcript_full.jsonl"))
        self.assertIsNone(recover_stop_reply(event))

    def test_missing_hook_summary_recovers_html_in_feishu_delivery(self):
        from vibe_monitor.notifiers.feishu import FeishuNotifier
        from vibe_monitor.notifiers.html_summary import format_html_summary_attachment
        from test_feishu_notifier import _FakeChannel, _config, _card_text
        event, path, record, text, write = self.setup_recovery()
        path.unlink()
        channel = _FakeChannel()
        notifier = FeishuNotifier(replace(_config(), include_summary=True), channel_factory=lambda _: channel)
        notifier.start()
        self.addCleanup(notifier.close)
        with patch.object(notifier, "_antigravity_icon", return_value="img_test"), patch(
                "vibe_monitor.notifiers.feishu.time.sleep", side_effect=lambda _: write(path, record)) as delay:
            notifier.send(event)
        delay.assert_called_once()
        file, notice = (item[1] for item in channel.sent)
        self.assertEqual(format_html_summary_attachment(replace(event, summary=text)).content, file["file"]["source"])
        self.assertIn("完整任务摘要", _card_text(notice["card"]))

    def test_orca_fallback_requires_the_same_identified_host_turn(self):
        event, _, _, _, _ = self.setup_recovery()
        end = round(datetime.fromisoformat(event.occurred_at).timestamp() * 1000) - 85
        status = {
            "source": "antigravity", "providerSession": {"id": event.session_id},
            "payload": {"agentType": "antigravity", "state": "done", "lastAssistantMessage": "当前结果"},
            "turnEndDisposition": "identified", "turnStartedAt": end - 5000, "turnEndedAt": end,
            "hostTurn": {"owner": event.session_key, "currentTurnKey": "t",
                         "completed": {"turnKey": "t", "endedAt": end}},
        }
        db_path = self.home / ".config/orca/agent-hooks/last-status.db"
        self.assertIsNone(recover_orca_stop_reply(event))
        db_path.parent.mkdir(parents=True)
        db = sqlite3.connect(db_path)
        self.addCleanup(db.close)
        db.execute("CREATE TABLE rows (value TEXT)")
        def store(*values):
            with db:
                db.execute("DELETE FROM rows")
                db.executemany("INSERT INTO rows VALUES (?)", [(json.dumps(v),) for v in values])
        store(status)
        self.assertEqual("当前结果", recover_orca_stop_reply(event))
        for change in ({"source": "other"}, {"providerSession": {"id": "other"}},
                       {"turnEndDisposition": "unknown"}, {"turnEndedAt": end - 5000},
                       {"hostTurn": dict(status["hostTurn"], currentTurnKey="next")},
                       {"payload": dict(status["payload"], state="working")},
                       {"payload": dict(status["payload"], lastAssistantMessageIsToolOutput=True)},
                       {"payload": dict(status["payload"], mainAgent={"outcome": "failure"})}):
            store(dict(status, **change))
            self.assertIsNone(recover_orca_stop_reply(event))
        store(status, status)
        self.assertIsNone(recover_orca_stop_reply(event))
        store(status)
        self.assertIsNone(recover_orca_stop_reply(replace(event, occurred_at="2026-12-02T01:20:23+00:00")))

    def test_only_enabled_native_completion_attempts_recovery_and_explains_missing_reply(self):
        from vibe_monitor.notifiers.feishu import FeishuNotifier
        from test_feishu_notifier import _FakeChannel, _config, _card_text
        channel = _FakeChannel()
        notifier = FeishuNotifier(_config(), channel_factory=lambda _: channel)
        notifier.start()
        self.addCleanup(notifier.close)
        event = self.stop(transcriptPath=None)
        with patch.object(notifier, "_antigravity_icon"), patch(
                "vibe_monitor.notifiers.feishu.recover_stop_reply", return_value=None) as recover, patch(
                "vibe_monitor.notifiers.feishu.time.sleep"):
            notifier.send(event)
            notifier._config = replace(notifier._config, include_summary=True)
            notifier.send(replace(event, metadata={}))
            notifier.send(replace(event, event_type=EventType.RUN_FAILED))
            notifier.send(replace(event, summary="本轮回复"))
            recover.assert_not_called()
            with self.assertLogs("vibe_monitor.notifiers.feishu", level="WARNING") as log:
                notifier.send(event)
            self.assertIn("hook=no_transcript_hint summary=missing", log.output[0])
            self.assertEqual(3, recover.call_count)
            self.assertIn("未能读取", _card_text(channel.sent[-1][1]["card"]))


class AntigravitySetupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.path = self.home / ".gemini/config/hooks.json"
        self.path.parent.mkdir(parents=True)

    def install(self):
        return next(r for r in install_detected_integrations(
            home=self.home, executable="/usr/bin/vibe-monitor", detections={"antigravity": True})
                    if r.provider == "antigravity")

    def test_native_group_merge_preserves_orca_and_is_idempotent(self):
        original = {"orca-status": {"enabled": True, "PreInvocation": [{"type": "command", "command": "orca-hook"}]}}
        self.path.write_text(json.dumps(original))
        self.path.chmod(0o640)
        result = self.install()
        document = json.loads(self.path.read_text())
        self.assertTrue(result.changed)
        self.assertTrue(result.configured)
        self.assertEqual(original["orca-status"], document["orca-status"])
        self.assertEqual(0o640, self.path.stat().st_mode & 0o777)
        group = document["vibe-monitor"]
        self.assertTrue(group["enabled"])
        for event in ("SessionStart", "PreInvocation", "Stop", "PreToolUse", "PostToolUse"):
            entry = group[event][0]
            if event in ("PreToolUse", "PostToolUse"):
                self.assertEqual("*", entry["matcher"])
                entry = entry["hooks"][0]
            self.assertEqual("command", entry["type"])
            self.assertEqual(f"/usr/bin/vibe-monitor hook antigravity --event {event}", entry["command"])
            self.assertEqual(5, entry["timeout"])
        self.assertFalse(self.install().changed)
        status = next(s for s in inspect_integration_statuses(home=self.home, detections={"antigravity": True})
                      if s.key == "antigravity")
        self.assertEqual("ready", status.state)

    def test_disabled_group_is_not_reenabled(self):
        original = '{"vibe-monitor": {"enabled": false}}'
        self.path.write_text(original)
        result = self.install()
        self.assertFalse(result.changed)
        self.assertFalse(result.configured)
        self.assertEqual(original, self.path.read_text())

    def test_wrong_event_command_does_not_count_as_configured(self):
        self.install()
        document = json.loads(self.path.read_text())
        document["vibe-monitor"]["Stop"][0]["command"] = "/usr/bin/vibe-monitor hook antigravity --event PreInvocation"
        self.path.write_text(json.dumps(document))
        self.assertTrue(self.install().changed)
        self.assertTrue(self.install().configured)

    def test_malformed_config_and_symlink_are_not_overwritten(self):
        for original in ('{bad', '{"vibe-monitor": []}', '{"vibe-monitor": {"enabled": "false"}}',
                         '{"vibe-monitor": {"Stop": {}}}'):
            self.path.write_text(original)
            self.assertIsNotNone(self.install().error)
            self.assertEqual(original, self.path.read_text())
        self.path.unlink()
        external = self.home / "external.json"
        external.write_text("{}")
        self.path.symlink_to(external)
        self.assertIsNotNone(self.install().error)
        self.assertEqual("{}", external.read_text())

    def test_detection_does_not_confuse_gemini_cli_with_antigravity(self):
        self.assertFalse(detect_tools(home=self.home, command_finder=lambda _: None)["antigravity"])
        self.assertTrue(detect_tools(home=self.home, command_finder=lambda c: "/bin/agy" if c == "agy" else None)["antigravity"])
        (self.home / ".gemini/antigravity-cli").mkdir()
        self.assertTrue(detect_tools(home=self.home, command_finder=lambda _: None)["antigravity"])
