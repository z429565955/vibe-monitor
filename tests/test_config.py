from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vibe_monitor.config import (
    AppConfig,
    ConfigValidationError,
    DesktopNotificationConfig,
    FeishuConfig,
    NotificationConfig,
    WeComConfig,
    example_config,
    load_config,
    save_config,
)


class ConfigTests(unittest.TestCase):
    def test_defaults_are_local_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = load_config(Path(directory) / "missing.toml")
        self.assertTrue(config.notifications.desktop.enabled)
        self.assertFalse(config.notifications.wecom.enabled)
        self.assertIsNone(config.notifications.wecom.webhook_url)
        self.assertFalse(config.notifications.feishu.enabled)

    def test_environment_can_enable_wecom(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {"VIBE_MONITOR_WECOM_WEBHOOK": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=secret"},
        ):
            config = load_config(Path(directory) / "missing.toml")
        self.assertTrue(config.notifications.wecom.enabled)
        self.assertIn("key=secret", config.notifications.wecom.webhook_url or "")

    def test_graphical_load_does_not_copy_environment_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {
                "VIBE_MONITOR_WECOM_WEBHOOK": (
                    "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=secret"
                ),
                "VIBE_MONITOR_FEISHU_APP_SECRET": "secret",
            },
        ):
            config = load_config(
                Path(directory) / "missing.toml",
                apply_environment=False,
            )

        self.assertIsNone(config.notifications.wecom.webhook_url)
        self.assertIsNone(config.notifications.feishu.app_secret)

    def test_generated_example_is_valid_toml(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text(example_config(), encoding="utf-8")
            config = load_config(path)
        self.assertEqual(5.0, config.notifications.completion_delay_seconds)
        self.assertEqual(30.0, config.notifications.feishu.timeout_seconds)

    def test_feishu_default_allows_file_upload_and_message_delivery(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            config = load_config(path, apply_environment=False)
            self.assertEqual(30.0, config.notifications.feishu.timeout_seconds)
            self.assertEqual(30.0, FeishuConfig().timeout_seconds)
            path.write_text("[notifications.feishu]\ntimeout_seconds = 1\n")
            path.chmod(0o600)
            config = load_config(path, apply_environment=False)
            self.assertEqual(1.0, config.notifications.feishu.timeout_seconds)

    def test_environment_can_enable_feishu_notifications(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {
                "VIBE_MONITOR_FEISHU_APP_ID": "cli_test",
                "VIBE_MONITOR_FEISHU_APP_SECRET": "secret",
                "VIBE_MONITOR_FEISHU_RECEIVE_ID": "ou_target",
            },
        ):
            config = load_config(Path(directory) / "missing.toml")
        self.assertTrue(config.notifications.feishu.enabled)
        self.assertEqual("cli_test", config.notifications.feishu.app_id)

    def test_graphical_settings_round_trip_and_use_private_permissions(self) -> None:
        expected = AppConfig(
            notifications=NotificationConfig(
                completion_delay_seconds=2.5,
                desktop=DesktopNotificationConfig(
                    enabled=False,
                    include_summary=True,
                ),
                wecom=WeComConfig(
                    enabled=True,
                    webhook_url=(
                        "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=test-key"
                    ),
                    mention_user_ids=("alice", "bob"),
                    timeout_seconds=7.5,
                    include_summary=True,
                ),
                feishu=FeishuConfig(
                    enabled=True,
                    app_id="cli_test",
                    app_secret='secret-with-"quote"',
                    receive_id="ou_target",
                    receive_id_type="open_id",
                    allowed_operator_open_ids=("ou_alice",),
                    timeout_seconds=8.5,
                    include_summary=True,


                    domain="https://open.larksuite.com",
                ),
            )
        )
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {}, clear=True
        ):
            path = Path(directory) / "nested" / "config.toml"
            self.assertEqual(path, save_config(expected, path))
            actual = load_config(path)
            mode = path.stat().st_mode & 0o777

        self.assertEqual(expected, actual)
        if os.name != "nt":
            self.assertEqual(0o600, mode)

    def test_graphical_settings_reject_invalid_enabled_channels(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            with self.assertRaisesRegex(ConfigValidationError, "Webhook"):
                save_config(
                    AppConfig(
                        notifications=NotificationConfig(
                            wecom=WeComConfig(
                                enabled=True,
                                webhook_url="https://example.com/not-wecom",
                            )
                        )
                    ),
                    path,
                )
            self.assertFalse(path.exists())

    @unittest.skipIf(os.name == "nt", "symbolic-link semantics differ on Windows")
    def test_graphical_settings_refuse_symbolic_link_destination(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "target.toml"
            target.write_text("original", encoding="utf-8")
            link = root / "config.toml"
            link.symlink_to(target)

            with self.assertRaisesRegex(OSError, "symbolic-link"):
                save_config(AppConfig(), link)

            self.assertEqual("original", target.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
