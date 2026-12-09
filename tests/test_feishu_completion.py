from __future__ import annotations

from dataclasses import replace
import tempfile
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock, patch

from vibe_monitor.config import (
    AppConfig, ConfigValidationError, FeishuProjectConfig, NotificationConfig,
    load_config, project_routing_keys, save_config,
)
from vibe_monitor.daemon import NotificationDispatcher
from vibe_monitor.model import AgentEvent, EventType, REPLY_EVENTS
from vibe_monitor.notifiers.feishu import FeishuNotifier
from test_feishu_notifier import _FakeChannel, _config


class FeishuCompletionTests(unittest.TestCase):
    def make_notifier(self, config):
        channel = _FakeChannel()
        notifier = FeishuNotifier(config, channel_factory=lambda _: channel)
        notifier.start()
        self.addCleanup(notifier.close)
        return notifier, channel

    def test_old_config_defaults_and_roundtrip_preserve_all_three_project_choices(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            path.write_text('[notifications.feishu]\n[[notifications.feishu.projects]]\n'
                            'path = "/projects/qss"\nchat_id = "oc_qss"\n')
            path.chmod(0o600)
            old = load_config(path, apply_environment=False)
            self.assertTrue(old.notifications.feishu.completion_notifications)
            self.assertIsNone(old.notifications.feishu.projects[0].completion_notifications)
            config = replace(old, notifications=NotificationConfig(feishu=replace(
                old.notifications.feishu, completion_notifications=False,
                projects=old.notifications.feishu.projects + (
                    FeishuProjectConfig("/projects/a", "oc_a", True),
                    FeishuProjectConfig("/projects/b", "oc_b", False),
                ),
            )))
            save_config(config, path)
            self.assertEqual(config, load_config(path, apply_environment=False))

    def test_invalid_switch_values_fail_instead_of_sending_unexpected_notifications(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            for value in ('"false"', '1', '[]'):
                for table in ('', '[[notifications.feishu.projects]]\n'
                              'path = "/projects/qss"\nchat_id = "oc_qss"\n'):
                    path.write_text('[notifications.feishu]\n' + table
                                    + 'completion_notifications = ' + value + '\n')
                    path.chmod(0o600)
                    with self.assertRaises(ConfigValidationError):
                        load_config(path, apply_environment=False)

    def test_nearest_explicit_directory_override_and_default(self):
        config = replace(_config(), completion_notifications=False, projects=(
            FeishuProjectConfig("/projects/qss", "oc_qss", True),
            FeishuProjectConfig("/projects/qss/research", "oc_research"),
            FeishuProjectConfig("/projects/qss/research/quiet", "oc_quiet", False),
        ))
        for path, enabled in (("/projects/qss/src", True),
                              ("/projects/qss/research/src", True),
                              ("/projects/qss/research/quiet/src", False),
                              ("/projects/qss-copy", False), (None, False)):
            with self.subTest(path=path):
                self.assertEqual(enabled, config.completion_enabled_from_keys(project_routing_keys(path)))

    def test_muted_completion_never_creates_groups_or_uploads_attachments_for_any_ai(self):
        notifier, channel = self.make_notifier(replace(_config(), completion_notifications=False,
                                                       include_summary=True, auto_worktree_groups=True))
        with patch.object(notifier, "_project_chat") as route:
            for provider in ("codex", "claude", "cursor", "devin", "hermes"):
                for kind in REPLY_EVENTS:
                    notifier.send(AgentEvent(provider, "s", kind, project="/projects/qss",
                                             summary="private summary" * 100))
            route.assert_not_called()
        self.assertEqual([], channel.sent)

    def test_project_off_keeps_other_projects_and_pending_or_failure_notifications(self):
        notifier, channel = self.make_notifier(replace(_config(), projects=(
            FeishuProjectConfig("/projects/qss", "oc_qss", False),
            FeishuProjectConfig("/projects/sda", "oc_sda"),
        )))
        notifier.send(AgentEvent("codex", "quiet", EventType.RUN_COMPLETED, project="/projects/qss"))
        self.assertEqual([], channel.sent)
        for kind in (EventType.USER_ACTION_REQUIRED, EventType.RUN_FAILED):
            notifier.send(AgentEvent("codex", "quiet", kind, project="/projects/qss"))
        notifier.send(AgentEvent("codex", "other", EventType.RUN_COMPLETED, project="/projects/sda"))
        self.assertEqual(["oc_qss", "oc_qss", "oc_sda"], [entry[0] for entry in channel.sent])

    def test_project_on_overrides_global_off_without_changing_summary_privacy(self):
        notifier, channel = self.make_notifier(replace(_config(), completion_notifications=False,
                                                       projects=(FeishuProjectConfig("/qss", "oc_qss", True),)))
        notifier.send(AgentEvent("cursor", "s", EventType.RUN_COMPLETED,
                                 project="/qss", summary="private summary" * 100))
        self.assertEqual(1, len(channel.sent))
        self.assertEqual("oc_qss", channel.sent[0][0])
        self.assertNotIn("private summary", str(channel.sent))

    def test_feishu_filter_does_not_suppress_desktop_channel(self):
        notifier, channel = self.make_notifier(replace(_config(), completion_notifications=False))
        delivered = threading.Event()
        desktop = Mock()
        desktop.send.side_effect = lambda _: delivered.set()
        dispatcher = NotificationDispatcher((notifier, desktop), completion_delay_seconds=0)
        dispatcher.start()
        try:
            event = AgentEvent("devin", "s", EventType.RUN_COMPLETED)
            dispatcher.submit(event)
            self.assertTrue(delivered.wait(2))
            desktop.send.assert_called_once_with(event)
        finally:
            self.assertTrue(dispatcher.close())
        self.assertEqual([], channel.sent)
