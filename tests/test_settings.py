from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from vibe_monitor.cli import build_parser
from vibe_monitor.config import (
    AppConfig,
    ConfigValidationError,
    FeishuConfig,
    NotificationConfig,
    WeComConfig,
)
from vibe_monitor.demo import read_demo_state, set_demo_state
from vibe_monitor.model import MonitorState
from vibe_monitor.settings import (
    SettingsWindow,
    _parse_identifier_list,
    configured_environment_overrides,
    restart_daemon_service,
    settings_version_text,
    validate_settings_config,
)


class SettingsTests(unittest.TestCase):
    def test_manual_refresh_queries_both_quota_sources(self) -> None:
        window = object.__new__(SettingsWindow)
        window._codex_usage, window._antigravity_usage = Mock(), Mock()
        window._refresh_usage()
        window._codex_usage.refresh.assert_called_once_with()
        window._antigravity_usage.refresh_now.assert_called_once_with()

    def test_settings_show_application_version(self) -> None:
        self.assertEqual("当前版本：0.44.0", settings_version_text())

    def test_status_demo_override_is_private_transient_and_clearable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "runtime" / "indicator-demo-state"

            self.assertIsNone(read_demo_state(path))
            set_demo_state(MonitorState.NEEDS_ACTION, path)

            self.assertEqual(MonitorState.NEEDS_ACTION, read_demo_state(path))
            self.assertEqual(0o600, path.stat().st_mode & 0o777)

            set_demo_state(None, path)
            self.assertIsNone(read_demo_state(path))
            self.assertFalse(path.exists())

    def test_settings_demo_control_uses_shared_indicator_override(self) -> None:
        class Label:
            def __init__(self) -> None:
                self.text = ""

            def set_text(self, text: str) -> None:
                self.text = text

        window = object.__new__(SettingsWindow)
        changes: list[MonitorState | None] = []
        window._demo_state_setter = changes.append
        window._demo_status_label = Label()

        window._on_demo_state(None, MonitorState.ERROR)
        self.assertEqual([MonitorState.ERROR], changes)
        self.assertEqual("当前演示：发生错误", window._demo_status_label.text)

        window._on_demo_state(None, None)
        self.assertEqual([MonitorState.ERROR, None], changes)
        self.assertEqual("当前显示：实时状态", window._demo_status_label.text)

    def test_identifier_lists_are_split_and_deduplicated(self) -> None:
        self.assertEqual(
            ("ou_alice", "ou_bob", "ou_carol"),
            _parse_identifier_list("ou_alice, ou_bob\nou_alice;ou_carol"),
        )

    def test_environment_override_inspection_never_returns_secret_values(self) -> None:
        secret = "should-not-be-returned"
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {"VIBE_MONITOR_WECOM_WEBHOOK": secret},
            clear=True,
        ):
            environment = Path(directory) / "environment"
            environment.write_text(
                f'VIBE_MONITOR_FEISHU_APP_SECRET="{secret}"\n',
                encoding="utf-8",
            )
            result = configured_environment_overrides(environment)

        self.assertEqual(("企业微信 Webhook", "飞书 App Secret"), result)
        self.assertNotIn(secret, result)

    def test_cli_exposes_graphical_settings_command(self) -> None:
        args = build_parser().parse_args(["settings"])
        self.assertEqual("settings", args.command)


    def test_required_credentials_may_come_from_environment_file(self) -> None:
        config = AppConfig(
            notifications=NotificationConfig(
                wecom=WeComConfig(enabled=True),
                feishu=FeishuConfig(enabled=True),
            )
        )
        with self.assertRaisesRegex(ConfigValidationError, "Webhook"):
            validate_settings_config(config)

        validate_settings_config(
            config,
            (
                "企业微信 Webhook",
                "飞书 App ID",
                "飞书 App Secret",
                "飞书接收者 ID",
            ),
        )

    def test_open_id_fields_reject_other_identifier_types_before_save(self) -> None:
        config = AppConfig(
            notifications=NotificationConfig(
                feishu=FeishuConfig(
                    enabled=True,
                    app_id="cli_test",
                    app_secret="secret",
                    receive_id="user@example.com",
                    receive_id_type="open_id",
                )
            )
        )
        with self.assertRaisesRegex(ConfigValidationError, "ou_ 开头"):
            validate_settings_config(config)

        config = AppConfig(
            notifications=NotificationConfig(
                feishu=FeishuConfig(
                    enabled=True,
                    app_id="cli_test",
                    app_secret="secret",
                    receive_id="ou_receiver",
                    receive_id_type="open_id",

                    claude_reply_default_enabled=True,
                    allowed_operator_open_ids=("operator-name",),
                )
            )
        )
        with self.assertRaisesRegex(ConfigValidationError, "操作人 Open ID"):
            validate_settings_config(config)

    @unittest.skipIf(os.name == "nt", "systemctl is only used on Linux")
    @patch("vibe_monitor.settings.subprocess.run")
    def test_restart_uses_user_daemon_service(self, run: Mock) -> None:
        run.return_value.returncode = 0

        self.assertTrue(restart_daemon_service())

        command = run.call_args.args[0]
        self.assertEqual(
            ["systemctl", "--user", "restart", "vibe-monitor-daemon.service"],
            command,
        )
        self.assertEqual(15, run.call_args.kwargs["timeout"])


if __name__ == "__main__":
    unittest.main()
