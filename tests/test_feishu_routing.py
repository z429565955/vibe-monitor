from __future__ import annotations

import concurrent.futures
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest

from vibe_monitor.config import (
    AppConfig, ConfigValidationError, FeishuBotConfig, FeishuProjectConfig,
    NotificationConfig, load_config, project_routing_keys, save_config, validate_config,
)
from vibe_monitor.model import AgentEvent, EventType
from vibe_monitor.notifiers.base import NotificationError
from vibe_monitor.notifiers.feishu import FeishuNotifier, _create_channel
from vibe_monitor.settings import SettingsWindow
from test_feishu_notifier import _FakeChannel, _config


def routing_config():
    return replace(
        _config(), include_summary=True,
        bots=(
            FeishuBotConfig("codex", "cli_codex", "codex-private-secret"),
            FeishuBotConfig("claude", "cli_claude", "claude-private-secret"),
        ),
        projects=(
            FeishuProjectConfig("/projects/qss", "oc_qss"),
            FeishuProjectConfig("/projects/sda", "oc_sda"),
            FeishuProjectConfig("/projects/qss/research", "oc_research"),
        ),
    )


class FeishuRoutingConfigTests(unittest.TestCase):
    def test_private_roundtrip_keeps_all_accounts_and_routes(self):
        expected = AppConfig(notifications=NotificationConfig(feishu=routing_config()))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.toml"
            save_config(expected, path)
            self.assertEqual(expected, load_config(path, apply_environment=False))
            if os.name != "nt":
                self.assertEqual(0o600, path.stat().st_mode & 0o777)
        self.assertNotIn("private-secret", repr(expected))

    def test_paths_use_directory_boundaries_and_most_specific_root(self):
        config = routing_config()
        for path, expected in (
            ("/projects/qss", "oc_qss"),
            ("/projects/qss/", "oc_qss"),
            ("/projects/qss/src", "oc_qss"),
            ("/projects/qss/research/src", "oc_research"),
            ("/projects/qss-backup", None),
            ("/other/qss", None),
            ("/projects/qss/../sda", "oc_sda"),
            ("qss", None), (None, None),
        ):
            with self.subTest(path=path):
                self.assertEqual(expected, config.project_chat(path))
                self.assertEqual(expected, config.project_chat_from_keys(project_routing_keys(path)))

    def test_invalid_routes_are_rejected_without_secret_values(self):
        base = routing_config()
        cases = (
            replace(base, bots=base.bots + (base.bots[0],)),
            replace(base, bots=(FeishuBotConfig("codex", "cli_c", ""),)),
            replace(base, projects=(FeishuProjectConfig("qss", "oc_qss"),)),
            replace(base, projects=(FeishuProjectConfig("/qss", "ou_person"),)),
            replace(base, projects=base.projects + (FeishuProjectConfig("/projects/qss/", "oc_other"),)),
        )
        for config in cases:
            with self.subTest(config=config), self.assertRaises(ConfigValidationError) as error:
                validate_config(AppConfig(notifications=NotificationConfig(feishu=config)))
            self.assertNotIn("private-secret", str(error.exception))

    def test_bad_tables_fail_on_load_instead_of_silently_disabling_routes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.toml"
            path.write_text('[notifications.feishu]\nbots = "bad"\n')
            path.chmod(0o600)
            with self.assertRaises(ConfigValidationError):
                load_config(path, apply_environment=False)


    def test_settings_collection_keeps_bots_routes_and_partial_rows_for_validation(self):
        class Entry:
            def __init__(self, text): self.text = text
            def get_text(self): return self.text
        class Choice:
            def __init__(self, value="inherit"): self.value = value
            def get_active_id(self): return self.value
        window = object.__new__(SettingsWindow)
        window._feishu_bot_entries = {
            "codex": (Entry(" cli_codex "), Entry(" codex-private-secret ")),
            "claude": (Entry(""), Entry("")),
        }
        window._project_route_entries = [
            (None, Entry(" /projects/qss "), Entry(" oc_qss "), Choice()),
            (None, Entry(""), Entry(""), Choice()),
        ]
        bots, projects = window._collect_feishu_routes()
        self.assertEqual((routing_config().bots[0],), bots)
        self.assertEqual((routing_config().projects[0],), projects)
        window._project_route_entries[0][3].value = "off"
        self.assertFalse(window._collect_feishu_routes()[1][0].completion_notifications)
        window._project_route_entries[0][3].value = "on"
        self.assertTrue(window._collect_feishu_routes()[1][0].completion_notifications)
        window._project_route_entries.append((None, Entry("/missing"), Entry(""), Choice()))
        bots, projects = window._collect_feishu_routes()
        with self.assertRaises(ConfigValidationError):
            validate_config(AppConfig(notifications=NotificationConfig(
                feishu=replace(routing_config(), bots=bots, projects=projects),
            )))


class FeishuRoutingDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.channels = {}
        def factory(config):
            channel = _FakeChannel()
            self.channels[config.app_id] = channel
            return channel

        self.notifier = FeishuNotifier(routing_config(), channel_factory=factory)
        self.notifier.start()

    def tearDown(self):
        self.assertTrue(self.notifier.close())
        self.assertTrue(all(channel.stopped for channel in self.channels.values()))


    def test_concurrent_projects_and_providers_never_exchange_destinations(self):
        events = [
            AgentEvent(provider, str(i), EventType.RUN_COMPLETED,
                       project="/projects/" + project + "/src", summary=provider + project)
            for i in range(5) for provider in ("codex", "claude") for project in ("qss", "sda")
        ]
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            list(pool.map(self.notifier.send, events))
        self.assertEqual([], self.channels["cli_test"].sent)
        for provider in ("codex", "claude"):
            sent = self.channels["cli_" + provider].sent
            self.assertEqual(10, len(sent))
            for target, payload, opts in sent:
                self.assertEqual("chat_id", opts["receive_id_type"])
                self.assertIn(provider + target[3:], json.dumps(payload))
                self.assertNotIn("/projects", json.dumps(payload))

    def test_unknown_projects_use_original_bot_and_original_recipient(self):
        for project in ("/projects/qss-extra", "/other/qss", None):
            self.notifier.send(AgentEvent("codex", "s", EventType.RUN_COMPLETED, project=project))
        self.assertEqual(3, len(self.channels["cli_test"].sent))
        self.assertTrue(all(item[0] == "ou_target" for item in self.channels["cli_test"].sent))
        self.assertEqual([], self.channels["cli_codex"].sent)

    def test_missing_provider_uses_default_bot_in_matched_group(self):
        self.notifier.send(AgentEvent("hermes", "s", EventType.RUN_COMPLETED, project="/projects/sda"))
        self.assertEqual("oc_sda", self.channels["cli_test"].sent[0][0])

    def test_attachment_and_notice_share_bot_and_project(self):
        self.notifier.send(AgentEvent("claude", "s", EventType.RUN_COMPLETED,
                                     project="/projects/qss/research", summary="结论" * 300))
        sent = self.channels["cli_claude"].sent
        self.assertEqual(["oc_research", "oc_research"], [item[0] for item in sent])
        self.assertIn("file", sent[0][1])
        self.assertIn("card", sent[1][1])
        self.assertEqual([], self.channels["cli_test"].sent)

    def test_unavailable_bot_does_not_redirect_or_hide_failure(self):
        self.channels["cli_codex"].ready = False
        with self.assertRaises(NotificationError):
            self.notifier.send(AgentEvent("codex", "s", EventType.RUN_COMPLETED, project="/projects/qss"))
        self.assertEqual([], self.channels["cli_test"].sent)
        self.assertEqual([], self.channels["cli_claude"].sent)


    def test_outbound_channel_has_no_websocket_and_redacts_every_secret(self):
        channel = _create_channel(_config(), outbound_only=True)
        self.assertEqual("webhook", channel._config.transport.kind)
        channel.stop()
        message = self.notifier._redact("codex-private-secret claude-private-secret")
        self.assertNotIn("private-secret", message)


if __name__ == "__main__":
    unittest.main()
