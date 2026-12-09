from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from ruamel.yaml import YAML

from vibe_monitor.integration_setup import (
    detect_tools,
    format_status_line,
    inspect_integration_statuses,
    install_detected_integrations,
)


class IntegrationSetupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.home = Path(self.temporary.name)
        self.detections = {
            "codex": True,
            "codex_cli": True,
            "claude": False,
            "hermes": False,
        }

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_codex_merge_preserves_existing_hooks_and_is_idempotent(self) -> None:
        path = self.home / ".codex" / "hooks.json"
        path.parent.mkdir()
        original_group = {
            "matcher": "custom",
            "hooks": [{"type": "command", "command": "custom-audit"}],
        }
        path.write_text(
            json.dumps(
                {
                    "description": "keep me",
                    "custom": {"enabled": True},
                    "hooks": {"Stop": [original_group]},
                }
            ),
            encoding="utf-8",
        )
        path.chmod(0o640)

        first = install_detected_integrations(
            home=self.home,
            executable="/usr/bin/vibe-monitor",
            detections=self.detections,
        )
        first_document = json.loads(path.read_text(encoding="utf-8"))
        second = install_detected_integrations(
            home=self.home,
            executable="/usr/bin/vibe-monitor",
            detections=self.detections,
        )

        self.assertTrue(first[0].changed)
        self.assertTrue(first[0].configured)
        self.assertFalse(second[0].changed)
        self.assertEqual("keep me", first_document["description"])
        self.assertEqual({"enabled": True}, first_document["custom"])
        self.assertIn(original_group, first_document["hooks"]["Stop"])
        pre = first_document["hooks"]["PreToolUse"]
        self.assertEqual("^request_user_input$", pre[0]["matcher"])
        self.assertEqual(5, pre[0]["hooks"][0]["timeout"])
        for event in ("Interrupt", "SessionEnd"):
            self.assertEqual(3, first_document["hooks"][event][0]["hooks"][0]["timeout"])
        self.assertEqual(0o640, path.stat().st_mode & 0o777)
        statuses = inspect_integration_statuses(
            home=self.home,
            detections=self.detections,
            proc_root=self.home / "missing-proc",
        )
        self.assertEqual("ready", statuses[0].state)
        self.assertEqual("Codex：已接入", format_status_line(statuses[0]))

    def test_codex_permission_definition_preserves_native_hook_trust(self) -> None:
        path = self.home / ".codex" / "hooks.json"
        path.parent.mkdir()
        existing = {
            "matcher": "",
            "hooks": [
                {
                    "type": "command",
                    "command": "/usr/bin/vibe-monitor hook codex",
                    "timeout": 620,
                },
                {"type": "command", "command": "custom-permission", "timeout": 9},
            ],
        }
        path.write_text(
            json.dumps({"hooks": {"PermissionRequest": [existing]}}),
            encoding="utf-8",
        )

        result = install_detected_integrations(
            home=self.home,
            executable="/usr/bin/vibe-monitor",
            detections=self.detections,
        )[0]
        document = json.loads(path.read_text(encoding="utf-8"))
        hooks = document["hooks"]["PermissionRequest"][0]["hooks"]

        self.assertTrue(result.changed)
        self.assertEqual(existing["hooks"], hooks)
        self.assertEqual(9, hooks[1]["timeout"])

    def test_claude_merge_preserves_unrelated_settings(self) -> None:
        path = self.home / ".claude" / "settings.json"
        path.parent.mkdir()
        path.write_text(
            json.dumps({"env": {"EXAMPLE": "local"}, "permissions": {"allow": []}}),
            encoding="utf-8",
        )
        detections = dict(self.detections, codex=False, codex_cli=False, claude=True)

        results = install_detected_integrations(
            home=self.home,
            executable="/usr/bin/vibe-monitor",
            detections=detections,
        )
        document = json.loads(path.read_text(encoding="utf-8"))

        self.assertTrue(results[1].configured)
        self.assertEqual({"EXAMPLE": "local"}, document["env"])
        self.assertEqual({"allow": []}, document["permissions"])
        self.assertIn("StopFailure", document["hooks"])
        self.assertEqual(
            "AskUserQuestion|ExitPlanMode",
            document["hooks"]["PreToolUse"][0]["matcher"],
        )
        self.assertEqual(
            5,
            document["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"],
        )
        notification = document["hooks"]["Notification"][0]
        self.assertEqual("agent_needs_input", notification["matcher"])

    def test_claude_wrong_pretool_matcher_does_not_count_as_configured(self) -> None:
        path = self.home / ".claude" / "settings.json"
        path.parent.mkdir()
        path.write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "Bash",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": "/usr/bin/vibe-monitor hook claude",
                                        "timeout": 5,
                                    }
                                ],
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        detections = dict(self.detections, codex=False, codex_cli=False, claude=True)

        install_detected_integrations(
            home=self.home,
            executable="/usr/bin/vibe-monitor",
            detections=detections,
        )
        document = json.loads(path.read_text(encoding="utf-8"))
        matchers = [group["matcher"] for group in document["hooks"]["PreToolUse"]]

        self.assertEqual(["Bash", "AskUserQuestion|ExitPlanMode"], matchers)

    def test_former_mobile_question_timeout_is_shortened(self) -> None:
        path = self.home / ".claude" / "settings.json"
        path.parent.mkdir()
        existing = {
            "matcher": "AskUserQuestion|ExitPlanMode",
            "hooks": [
                {
                    "type": "command",
                    "command": "/usr/bin/vibe-monitor hook claude",
                    "timeout": 620,
                }
            ],
        }
        path.write_text(
            json.dumps({"hooks": {"PreToolUse": [existing]}}),
            encoding="utf-8",
        )
        detections = dict(self.detections, codex=False, codex_cli=False, claude=True)

        install_detected_integrations(
            home=self.home,
            executable="/usr/bin/vibe-monitor",
            detections=detections,
        )
        document = json.loads(path.read_text(encoding="utf-8"))
        pre_tool = document["hooks"]["PreToolUse"][0]["hooks"][0]

        self.assertEqual(5, pre_tool["timeout"])

    def test_hermes_merge_preserves_comments_mode_and_requires_consent(self) -> None:
        path = self.home / ".hermes" / "config.yaml"
        path.parent.mkdir()
        path.write_text(
            "# Keep this operator note\n"
            "model:\n"
            "  provider: openrouter\n"
            "custom_setting: true\n",
            encoding="utf-8",
        )
        path.chmod(0o600)
        detections = dict(self.detections, codex=False, codex_cli=False, hermes=True)

        first = install_detected_integrations(
            home=self.home,
            executable="/usr/bin/vibe-monitor",
            detections=detections,
        )
        second = install_detected_integrations(
            home=self.home,
            executable="/usr/bin/vibe-monitor",
            detections=detections,
        )
        document = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
        result = next(item for item in first if item.provider == "hermes")
        repeated = next(item for item in second if item.provider == "hermes")

        self.assertTrue(result.changed)
        self.assertTrue(result.configured)
        self.assertFalse(repeated.changed)
        self.assertIn("# Keep this operator note", path.read_text(encoding="utf-8"))
        self.assertEqual("openrouter", document["model"]["provider"])
        self.assertIs(True, document["custom_setting"])
        self.assertEqual(0o600, path.stat().st_mode & 0o777)
        self.assertEqual(
            {
                "pre_llm_call",
                "post_llm_call",
                "pre_approval_request",
                "post_approval_response",
                "on_session_end",
            },
            set(document["hooks"]),
        )
        for entries in document["hooks"].values():
            self.assertEqual("/usr/bin/vibe-monitor hook hermes", entries[-1]["command"])

        statuses = inspect_integration_statuses(
            home=self.home,
            detections=detections,
            proc_root=self.home / "missing-proc",
        )
        hermes = next(item for item in statuses if item.key == "hermes")
        self.assertEqual("approval_required", hermes.state)
        self.assertEqual("需在 Hermes 中确认 Hook", hermes.detail)

    def test_approved_hermes_hooks_report_gateway_restart(self) -> None:
        detections = dict(self.detections, codex=False, codex_cli=False, hermes=True)
        install_detected_integrations(
            home=self.home,
            executable="/usr/bin/vibe-monitor",
            detections=detections,
        )
        events = (
            "pre_llm_call",
            "post_llm_call",
            "pre_approval_request",
            "post_approval_response",
            "on_session_end",
        )
        allowlist = self.home / ".hermes" / "shell-hooks-allowlist.json"
        allowlist.write_text(
            json.dumps(
                {
                    "approvals": [
                        {
                            "event": event,
                            "command": "/usr/bin/vibe-monitor hook hermes",
                        }
                        for event in events
                    ]
                }
            ),
            encoding="utf-8",
        )

        proc_root = self.home / "proc"
        process = proc_root / "789"
        process.mkdir(parents=True)
        (proc_root / "uptime").write_text("1000.0 0.0\n", encoding="ascii")
        (process / "cmdline").write_bytes(
            b"python\0-m\0hermes_cli.main\0gateway\0run\0"
        )
        ticks = os.sysconf("SC_CLK_TCK")
        fields = ["S", *(["0"] * 18), str(10 * ticks)]
        (process / "stat").write_text(
            f"789 (python) {' '.join(fields)}\n", encoding="ascii"
        )

        statuses = inspect_integration_statuses(
            home=self.home,
            detections=detections,
            proc_root=proc_root,
        )
        hermes = next(item for item in statuses if item.key == "hermes")

        self.assertEqual("restart_required", hermes.state)
        self.assertEqual("重启 Hermes 后生效", hermes.detail)

    def test_invalid_hermes_yaml_is_not_replaced(self) -> None:
        path = self.home / ".hermes" / "config.yaml"
        path.parent.mkdir()
        invalid = b"model: [unterminated\n"
        path.write_bytes(invalid)
        detections = dict(self.detections, codex=False, codex_cli=False, hermes=True)

        result = next(
            item
            for item in install_detected_integrations(
                home=self.home,
                executable="/usr/bin/vibe-monitor",
                detections=detections,
            )
            if item.provider == "hermes"
        )

        self.assertFalse(result.configured)
        self.assertIn("不是有效 YAML", result.error or "")
        self.assertEqual(invalid, path.read_bytes())

    def test_invalid_json_is_reported_without_replacing_file(self) -> None:
        path = self.home / ".codex" / "hooks.json"
        path.parent.mkdir()
        invalid = b'{"hooks": '
        path.write_bytes(invalid)

        result = install_detected_integrations(
            home=self.home,
            executable="/usr/bin/vibe-monitor",
            detections=self.detections,
        )[0]

        self.assertFalse(result.configured)
        self.assertIn("不是有效 JSON", result.error or "")
        self.assertEqual(invalid, path.read_bytes())

    def test_symlink_is_rejected_without_touching_target(self) -> None:
        external = self.home / "external.json"
        external.write_text('{"untouched": true}\n', encoding="utf-8")
        path = self.home / ".codex" / "hooks.json"
        path.parent.mkdir()
        path.symlink_to(external)

        result = install_detected_integrations(
            home=self.home,
            executable="/usr/bin/vibe-monitor",
            detections=self.detections,
        )[0]

        self.assertFalse(result.configured)
        self.assertIn("符号链接", result.error or "")
        self.assertEqual('{"untouched": true}\n', external.read_text(encoding="utf-8"))

    def test_undetected_tools_do_not_create_configuration(self) -> None:
        results = install_detected_integrations(
            home=self.home,
            executable="/usr/bin/vibe-monitor",
            detections={
                "codex": False,
                "codex_cli": False,
                "claude": False,
            },
        )

        self.assertFalse(any(result.changed for result in results))
        self.assertFalse((self.home / ".codex").exists())
        self.assertFalse((self.home / ".claude").exists())
        self.assertFalse((self.home / ".devin").exists())


    def test_devin_returns_while_legacy_cascade_and_project_hooks_stay_untouched(self) -> None:
        paths = [self.home / relative for relative in (
            ".devin/hooks.v1.json", ".config/devin/config.json", ".codeium/windsurf/hooks.json",
        )]
        original = '{"hooks": {"Stop": [{"command": "custom-hook"}]}, "custom": true}\n'
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(original, encoding="utf-8")
        detections = detect_tools(
            home=self.home,
            command_finder=lambda name: "/usr/bin/" + name
            if name in {"devin", "devin-desktop", "windsurf"} else None,
        )
        self.assertTrue(detections["devin"])
        self.assertFalse(any(v for k, v in detections.items() if k != "devin"))
        detections.update(devin=True, devin_desktop=True, cascade=True)
        results = install_detected_integrations(home=self.home, detections=detections)
        self.assertEqual({"codex", "claude", "cursor", "hermes", "devin", "antigravity", "deepseek"}, {r.provider for r in results})
        self.assertEqual(["devin"], [r.provider for r in results if r.changed])
        statuses = inspect_integration_statuses(home=self.home, detections=detections)
        self.assertEqual({"codex_cli", "claude_cli", "cursor", "hermes", "devin", "antigravity", "deepseek"}, {s.key for s in statuses})
        for path in (paths[0], paths[2]):
            self.assertEqual(original, path.read_text(encoding="utf-8"))
        updated = json.loads(paths[1].read_text())
        self.assertTrue(updated["custom"])
        self.assertEqual({"command": "custom-hook"}, updated["hooks"]["Stop"][0])
        self.assertFalse((self.home / ".codex").exists())

    def test_cursor_merge_preserves_existing_hooks_and_uses_native_schema(self) -> None:
        path = self.home / ".cursor" / "hooks.json"
        path.parent.mkdir(parents=True)
        existing = {
            "command": "/home/user/.orca/cursor-hook.sh",
            "timeout": 10,
        }
        path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "custom": {"keep": True},
                    "hooks": {"beforeSubmitPrompt": [existing]},
                }
            ),
            encoding="utf-8",
        )
        path.chmod(0o640)
        detections = dict(self.detections, cursor=True)

        first = install_detected_integrations(
            home=self.home,
            executable="/usr/bin/vibe-monitor",
            detections=detections,
        )
        document = json.loads(path.read_text(encoding="utf-8"))
        second = install_detected_integrations(
            home=self.home,
            executable="/usr/bin/vibe-monitor",
            detections=detections,
        )
        result = next(item for item in first if item.provider == "cursor")
        repeated = next(item for item in second if item.provider == "cursor")

        self.assertTrue(result.changed)
        self.assertTrue(result.configured)
        self.assertFalse(repeated.changed)
        self.assertEqual(1, document["version"])
        self.assertEqual({"keep": True}, document["custom"])
        self.assertIn(existing, document["hooks"]["beforeSubmitPrompt"])
        self.assertEqual(
            {
                "sessionStart",
                "beforeSubmitPrompt",
                "preToolUse",
                "postToolUse",
                "postToolUseFailure",
                "afterAgentResponse",
                "stop",
                "sessionEnd",
            },
            set(document["hooks"]),
        )
        for entries in document["hooks"].values():
            monitor = [
                entry
                for entry in entries
                if entry.get("command") == "/usr/bin/vibe-monitor hook cursor"
            ]
            self.assertEqual(1, len(monitor))
            self.assertEqual(5, monitor[0]["timeout"])
            self.assertNotIn("hooks", monitor[0])
        self.assertEqual(0o640, path.stat().st_mode & 0o777)

        statuses = inspect_integration_statuses(
            home=self.home,
            detections=detections,
            proc_root=self.home / "missing-proc",
        )
        cursor = next(item for item in statuses if item.key == "cursor")
        self.assertEqual("ready", cursor.state)

    def test_cursor_unknown_hook_schema_is_not_modified(self) -> None:
        path = self.home / ".cursor" / "hooks.json"
        path.parent.mkdir(parents=True)
        original = b'{"version":2,"hooks":{}}\n'
        path.write_bytes(original)

        result = next(
            item
            for item in install_detected_integrations(
                home=self.home,
                executable="/usr/bin/vibe-monitor",
                detections=dict(self.detections, cursor=True),
            )
            if item.provider == "cursor"
        )

        self.assertFalse(result.configured)
        self.assertIn("不支持的 Cursor Hook 版本", result.error or "")
        self.assertEqual(original, path.read_bytes())


if __name__ == "__main__":
    unittest.main()
