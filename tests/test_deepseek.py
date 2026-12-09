import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ruamel.yaml import YAML

from vibe_monitor.cli import main
from vibe_monitor.integration_setup import detect_tools, inspect_integration_statuses, install_detected_integrations
from vibe_monitor.model import AgentEvent
from vibe_monitor.state import StateEngine


class DeepSeekTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.profile = self.home / ".dsh/profiles/desktop"
        self.profile.mkdir(parents=True)
        self.patch = self.profile / "cordis.patch.yml"
        self.module = self.profile / "vibe-monitor-observer.mjs"

    def install(self, executable="/usr/bin/vibe-monitor"):
        return next(r for r in install_detected_integrations(
            home=self.home, executable=executable, detections={"deepseek": True}
        ) if r.provider == "deepseek")

    def test_detection_and_selected_profile(self):
        marker = self.home / ".config/DSH NEXT/home/desktop-next-last-home.json"
        marker.parent.mkdir(parents=True)
        selected = self.home / "custom home"
        (selected / "profiles/desktop").mkdir(parents=True)
        marker.write_text(json.dumps({"home": str(selected)}))
        self.assertTrue(detect_tools(home=self.home, command_finder=lambda _: None)["deepseek"])
        self.assertTrue(self.install().configured)
        self.assertTrue((selected / "profiles/desktop/cordis.patch.yml").is_file())
        self.assertFalse(self.patch.exists())
        marker.write_text("broken")
        self.assertTrue(self.install().error)
        self.assertFalse(self.patch.exists())

    def test_merge_idempotence_and_explicit_disable(self):
        self.patch.write_text("# keep this\n- {id: other, disabled: false}\n")
        self.patch.chmod(0o640)
        self.assertTrue(self.install().changed)
        rows = YAML().load(self.patch)
        self.assertEqual({"id": "other", "disabled": False}, rows[0])
        self.assertIn("# keep this", self.patch.read_text())
        self.assertEqual(0o640, self.patch.stat().st_mode & 0o777)
        entry, = rows[1]["insert"]
        self.assertEqual(self.module.as_uri(), entry["name"])
        self.assertFalse(self.install().changed)
        statuses = inspect_integration_statuses(home=self.home, detections={"deepseek": True},
                                               proc_root=self.home / "proc")
        self.assertEqual("ready", next(s.state for s in statuses if s.key == "deepseek"))
        entry["disabled"] = True
        YAML().dump(rows, self.patch)
        before = self.patch.read_bytes()
        self.assertFalse(self.install().configured)
        self.assertEqual(before, self.patch.read_bytes())

    def test_malformed_or_conflicting_files_preserved(self):
        for content in ("{bad", "rules: []", "- insert: invalid", "- insert: [{id: vibe-monitor-observer, name: other}]"):
            self.patch.write_text(content)
            self.assertTrue(self.install().error)
            self.assertEqual(content, self.patch.read_text())
            self.assertFalse(self.module.exists())
        self.patch.unlink()
        self.module.symlink_to(self.home / "missing")
        self.assertTrue(self.install().error)
        self.assertFalse(self.patch.exists())

    @unittest.skipUnless(shutil.which("node") and os.name == "posix", "requires Node and a POSIX command")
    def test_observer_lifecycle_through_emit(self):
        sink = self.home / "capture"
        sink.write_text('#!/usr/bin/python3\nimport json,sys\nfrom pathlib import Path\n'
                        'with Path(__file__).with_suffix(".jsonl").open("a") as f: print(json.dumps(sys.argv[1:]), file=f)\n')
        sink.chmod(0o700)
        self.assertTrue(self.install(str(sink)).configured)
        fixture = Path(__file__).parent / "fixtures/deepseek_observer.mjs"
        result = subprocess.run(["node", fixture, self.module, sink], capture_output=True, timeout=15, check=True)
        self.assertEqual(b"", result.stdout)
        engine = StateEngine()
        accepted = []
        def receive(payload):
            event = AgentEvent.from_dict(payload)
            if engine.apply(event).accepted:
                accepted.append(event.event_type.value)
            self.assertEqual("main", event.session_id)
            self.assertEqual("/project with spaces", event.project)
            self.assertNotIn("PRIVATE", str(payload))
            return {"ok": True}

        with patch("vibe_monitor.cli.send_event", side_effect=receive), patch("builtins.print"):
            for line in sink.with_suffix(".jsonl").read_text().splitlines():
                self.assertEqual(0, main(json.loads(line)))
        self.assertEqual(["run_started", "user_action_required", "user_action_required", "run_started",
                          "run_completed", "run_started", "run_failed", "run_started", "session_idle",
                          "run_started", "run_failed"], accepted)
