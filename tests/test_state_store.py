from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vibe_monitor.model import AgentEvent, EventType, MonitorState
from vibe_monitor.state import StateEngine
from vibe_monitor.state_store import JsonStateStore


class JsonStateStoreTests(unittest.TestCase):
    def test_restores_yellow_state_after_same_boot_restart(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state" / "state.json"
            engine = StateEngine()
            engine.apply(
                AgentEvent(
                    "claude",
                    "session-1",
                    EventType.USER_ACTION_REQUIRED,
                    request_id="approval-1",
                )
            )
            store = JsonStateStore(path, boot_id="boot-a")
            store.save(engine.snapshot())

            restored_engine = StateEngine()
            restored = store.load()
            assert restored is not None
            self.assertEqual(1, restored_engine.restore(restored))
            self.assertEqual(MonitorState.NEEDS_ACTION, restored_engine.aggregate_state())

    def test_persists_only_minimal_fields_and_project_basename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            engine = StateEngine()
            engine.apply(
                AgentEvent(
                    "claude",
                    "session-1",
                    EventType.USER_ACTION_REQUIRED,
                    project="/home/user/private/demo",
                    summary="secret assistant output",
                    turn_id="private-turn",
                    metadata={"token": "secret-token"},
                )
            )
            JsonStateStore(path, boot_id="boot-a").save(engine.snapshot())

            session = json.loads(path.read_text(encoding="utf-8"))["snapshot"][
                "sessions"
            ][0]
            self.assertEqual(
                {
                    "provider",
                    "session_id",
                    "state",
                    "updated_at",
                    "last_event",
                    "project",
                },
                set(session),
            )
            self.assertEqual("demo", session["project"])
            rendered = json.dumps(session)
            self.assertNotIn("secret assistant output", rendered)
            self.assertNotIn("private-turn", rendered)
            self.assertNotIn("/home/user/private", rendered)
            self.assertNotIn("secret-token", rendered)

    def test_state_from_another_boot_is_not_restored(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            first = JsonStateStore(path, boot_id="boot-a")
            first.save({"sessions": []})
            second = JsonStateStore(path, boot_id="boot-b")
            self.assertIsNone(second.load())
            self.assertFalse(path.exists())

    def test_expired_state_is_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
            store = JsonStateStore(path, boot_id="boot-a", max_age_seconds=60)
            store.save(
                {
                    "sessions": [
                        {
                            "provider": "codex",
                            "session_id": "old",
                            "state": "working",
                            "updated_at": old,
                            "last_event": "run_started",
                            "summary": "must disappear",
                        }
                    ]
                }
            )

            self.assertIsNone(store.load())
            self.assertFalse(path.exists())

    def test_corrupt_state_is_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text("{not-json", encoding="utf-8")

            self.assertIsNone(JsonStateStore(path, boot_id="boot-a").load())
            self.assertFalse(path.exists())

    def test_legacy_state_is_sanitized_during_restore(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            timestamp = datetime.now(timezone.utc).isoformat()
            path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "boot_id": "boot-a",
                        "snapshot": {
                            "sessions": [
                                {
                                    "key": "claude:s1",
                                    "provider": "claude",
                                    "session_id": "s1",
                                    "state": "needs_action",
                                    "updated_at": timestamp,
                                    "last_event": "user_action_required",
                                    "project": "/private/work/demo",
                                    "summary": "legacy secret",
                                    "turn_id": "legacy-turn",
                                }
                            ]
                        },
                    }
                ),
                encoding="utf-8",
            )
            store = JsonStateStore(path, boot_id="boot-a")

            restored = store.load()
            assert restored is not None
            self.assertEqual("demo", restored["sessions"][0]["project"])
            rewritten = path.read_text(encoding="utf-8")
            self.assertNotIn("legacy secret", rewritten)
            self.assertNotIn("legacy-turn", rewritten)
            self.assertNotIn("/private/work", rewritten)


if __name__ == "__main__":
    unittest.main()
