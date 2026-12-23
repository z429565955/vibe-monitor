from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from vibe_monitor.indicator import (
    IndicatorController,
    STATE_PRESENTATIONS,
    _QUOTA_EXTENSION,
    _prepare_quota_extension,
    build_argument_parser,
    coerce_monitor_state,
    format_active_provider_label,
    format_snapshot_details,
    icon_path_for_state,
    presentation_for_state,
    state_from_snapshot,
)
from vibe_monitor.model import MonitorState


class QuotaExtensionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.extension = self.root / "system" / _QUOTA_EXTENSION
        self.extension.mkdir(parents=True)
        (self.extension / "metadata.json").touch()
        self.enterContext(patch("vibe_monitor.indicator._QUOTA_EXTENSION_DIR", self.extension))
        self.enterContext(patch.dict(os.environ, XDG_CURRENT_DESKTOP="ubuntu:GNOME"))
        self.log = self.enterContext(patch("vibe_monitor.indicator.record_diagnostic"))
        self.gio = Mock()
        self.glib = Mock(Error=RuntimeError)
        self.glib.get_user_data_dir.return_value = str(self.root / "user")
        self.prefs = self.gio.Settings.new_full.return_value
        self.prefs.get_boolean.return_value = False
        self.prefs.is_writable.return_value = True
        self.values = {"enabled-extensions": ["ubuntu-appindicators@ubuntu.com", "my-other-extension"],
                       "disabled-extensions": ["other-disabled"]}
        self.prefs.get_strv.side_effect = self.values.__getitem__
        self.info = {"path": str(self.extension), "canChange": True, "version": 4.0}

    def prepare(self, version="50.1"):
        def call(_name, _path, _iface, method, *_args):
            reply = Mock()
            reply.unpack.return_value = (version if method == "Get" else self.info,)
            return reply

        self.gio.bus_get_sync.return_value.call_sync.side_effect = call
        return _prepare_quota_extension(self.gio, self.glib)

    def test_installed_extension_is_enabled_without_replacing_other_extensions(self):
        self.assertEqual(4, self.prepare())
        self.prefs.set_strv.assert_called_once_with(
            "enabled-extensions", self.values["enabled-extensions"] + [_QUOTA_EXTENSION])
        self.gio.Settings.sync.assert_called_once_with()

    def test_undiscovered_extension_gets_queued_once_and_keeps_two_line_labels(self):
        self.info = {}
        self.assertFalse(self.prepare())
        self.values["enabled-extensions"].append(_QUOTA_EXTENSION)
        self.assertFalse(self.prepare())
        self.info = {"path": str(self.extension), "state": 1, "enabled": True, "version": 4.0}
        self.assertEqual(4, self.prepare())
        self.prefs.set_strv.assert_called_once()

    def test_loaded_renderer_version_controls_menu_format_until_next_login(self):
        self.values["enabled-extensions"].append(_QUOTA_EXTENSION)
        self.info.update(enabled=True, state=1)
        for version in (2.0, 3.0, 4.0, 5.0, 6.0):
            self.info["version"] = version
            self.assertEqual(int(version), self.prepare())
        self.prefs.set_strv.assert_not_called()

    def test_explicit_disable_global_disable_and_policy_are_respected(self):
        self.values["disabled-extensions"].append(_QUOTA_EXTENSION)
        self.assertFalse(self.prepare())
        self.values["disabled-extensions"].pop()
        self.prefs.get_boolean.return_value = True
        self.assertFalse(self.prepare())
        self.prefs.get_boolean.return_value = False
        self.info["canChange"] = False
        self.assertFalse(self.prepare())
        self.info["canChange"] = True
        self.prefs.is_writable.return_value = False
        self.assertFalse(self.prepare())
        self.prefs.set_strv.assert_not_called()

    def test_unsupported_shell_missing_package_and_shadowed_extensions_are_skipped(self):
        self.assertFalse(self.prepare(version="46.1"))
        with patch.dict(os.environ, XDG_CURRENT_DESKTOP="KDE"):
            self.assertFalse(self.prepare())
        self.info["path"] = "/other/extension"
        self.assertFalse(self.prepare())
        self.info = {}
        shadow = self.root / "user/gnome-shell/extensions" / _QUOTA_EXTENSION
        shadow.mkdir(parents=True)
        self.assertFalse(self.prepare())
        shadow.rmdir()
        (self.extension / "metadata.json").unlink()
        self.assertFalse(self.prepare())
        self.prefs.set_strv.assert_not_called()

    def test_bus_and_settings_failures_leave_readings_available(self):
        self.gio.bus_get_sync.side_effect = RuntimeError("bus unavailable")
        self.assertFalse(self.prepare())
        self.prefs.set_strv.assert_not_called()
        self.gio.bus_get_sync.side_effect = None
        self.prefs.set_strv.return_value = False
        self.assertFalse(self.prepare())
        self.log.assert_called_with("indicator", "quota_extension_enable_failed")


class IndicatorHelperTests(unittest.TestCase):
    def test_session_heading_and_rows_keep_normal_contrast_without_actions(self):
        gtk = Mock()
        gtk.MenuItem.side_effect = lambda label=None: Mock(title=label)
        with patch("vibe_monitor.indicator.CodexUsageMenu"), patch("vibe_monitor.indicator.AntigravityUsageMenu"):
            panel = IndicatorController(Gtk=gtk, GLib=Mock(), AppIndicator=Mock(),
                                        demo_state_provider=lambda: None)
        panel._update_session_menu({"smart_notifications": True, "sessions": [
            {"state": "working", "provider": "codex"}, {"state": "idle", "provider": "claude"},
        ]})
        heading = next(call.args[0] for call in panel._session_menu.append.call_args_list
                       if call.args[0].title == "会话 · 最近活动时间")
        self.assertEqual(2, len(panel._session_items))
        for row in [heading, *panel._session_items]:
            row.set_sensitive.assert_not_called()
            row.connect.assert_not_called()
        for item, smart, _ in panel._mode_items:
            item.connect.assert_called_once_with("activate", panel._on_notification_mode, smart)

    def _refresh_controller(self) -> IndicatorController:
        controller = object.__new__(IndicatorController)
        controller._set_demo_state = Mock()
        controller._demo_state_provider = Mock(return_value=None)
        controller._snapshot_provider = Mock()
        controller._indicator = Mock()
        controller._status_item = Mock()
        controller._details_item = Mock()
        controller._codex_usage = Mock()
        controller._antigravity_usage = Mock()
        return controller

    @patch("vibe_monitor.indicator.record_diagnostic")
    def test_manual_refresh_reissues_the_same_artwork_and_normal_polls_keep_it(self, _log) -> None:
        for state in MonitorState:
            with self.subTest(state=state):
                controller = self._refresh_controller()
                controller._snapshot_provider.return_value = {"aggregate_state": state.value}
                controller.poll_once()
                set_icon = controller._indicator.set_icon_full
                previous, description = set_icon.call_args.args
                for _ in range(2):
                    set_icon.reset_mock()
                    controller._on_refresh(None)
                    set_icon.assert_called_once()
                    current, new_description = set_icon.call_args.args
                    self.assertNotEqual(previous, current)
                    self.assertEqual(icon_path_for_state(state).read_bytes(), Path(current).read_bytes())
                    self.assertEqual(description, new_description)
                    controller.poll_once()
                    self.assertEqual((current, description), set_icon.call_args.args)
                    previous = current
                self.assertEqual(2, controller._codex_usage.refresh.call_count)
                self.assertEqual(2, controller._antigravity_usage.refresh_now.call_count)

    @patch("vibe_monitor.indicator.record_diagnostic")
    def test_refresh_uses_the_latest_state_when_attention_has_ended(self, _log) -> None:
        controller = self._refresh_controller()
        controller._snapshot_provider.side_effect = [
            {"aggregate_state": "needs_action"},
            {"aggregate_state": "working", "sessions": [{"provider": "antigravity", "state": "working"}]},
        ]
        controller.poll_once()
        controller._on_refresh(None)
        controller._set_demo_state.assert_called_once_with(None)
        path, description = controller._indicator.set_icon_full.call_args.args
        self.assertEqual(icon_path_for_state("working").read_bytes(), Path(path).read_bytes())
        self.assertEqual(presentation_for_state("working").accessible_description, description)
        self.assertEqual("状态：工作中 · Antigravity", controller._status_item.set_label.call_args.args[0])

    @patch("vibe_monitor.indicator.record_diagnostic")
    def test_refresh_during_daemon_outage_keeps_error_visible_until_recovery(self, _log) -> None:
        controller = self._refresh_controller()
        controller._snapshot_provider.side_effect = [
            ConnectionError(), ConnectionError(), {"aggregate_state": "idle"},
        ]
        controller.poll_once()
        set_icon = controller._indicator.set_icon_full
        before = set_icon.call_args.args[0]
        controller._on_refresh(None)
        after = set_icon.call_args.args[0]
        self.assertNotEqual(before, after)
        self.assertEqual(icon_path_for_state("error").read_bytes(), Path(after).read_bytes())
        controller.poll_once()
        self.assertEqual(icon_path_for_state("idle").read_bytes(), Path(set_icon.call_args.args[0]).read_bytes())

    def test_settings_share_the_running_quota_controller_and_reuse_the_window(self) -> None:
        controller = object.__new__(IndicatorController)
        controller._Gtk = Mock()
        controller._codex_usage = Mock()
        controller._antigravity_usage = Mock()
        controller._settings_window = None
        with patch("vibe_monitor.settings.SettingsWindow") as build:
            controller._on_settings(None)
            build.assert_called_once_with(Gtk=controller._Gtk, codex_usage=controller._codex_usage,
                                          antigravity_usage=controller._antigravity_usage)
            window = build.return_value
            window.show.assert_called_once_with()
            controller._on_settings(None)
            window.present.assert_called_once_with()
            build.assert_called_once()
            window.connect_destroy.call_args.args[0]()
        self.assertIsNone(controller._settings_window)
        controller._codex_usage.close.assert_not_called()

    def test_all_four_states_have_unique_icons_colors_and_labels(self) -> None:
        self.assertEqual(set(MonitorState), set(STATE_PRESENTATIONS))
        presentations = list(STATE_PRESENTATIONS.values())
        self.assertEqual(4, len({item.icon_name for item in presentations}))
        self.assertEqual(4, len({item.color for item in presentations}))
        self.assertEqual(4, len({item.label for item in presentations}))
        self.assertEqual(
            {
                MonitorState.IDLE: "#5B9CF6",
                MonitorState.WORKING: "#36C58B",
                MonitorState.NEEDS_ACTION: "#F0B429",
                MonitorState.ERROR: "#E85D68",
            },
            {state: item.color for state, item in STATE_PRESENTATIONS.items()},
        )
        self.assertEqual("已就绪", STATE_PRESENTATIONS[MonitorState.IDLE].label)

    def test_each_icon_asset_exists(self) -> None:
        for state in MonitorState:
            with self.subTest(state=state):
                path = icon_path_for_state(state)
                self.assertTrue(path.is_file(), path)
                self.assertEqual(".svg", path.suffix)
                self.assertIn(
                    STATE_PRESENTATIONS[state].color,
                    path.read_text(encoding="utf-8"),
                )
                expected_scale = (
                    "scale(1.12)"
                    if state is MonitorState.NEEDS_ACTION
                    else "scale(1.14)"
                )
                self.assertIn(expected_scale, path.read_text(encoding="utf-8"))

    def test_demo_mode_overrides_indicator_without_changing_daemon_state(self) -> None:
        class Recorder:
            def __init__(self) -> None:
                self.calls: list[tuple[object, ...]] = []

            def set_icon_full(self, *args: object) -> None:
                self.calls.append(("icon", *args))

            def set_label(self, *args: object) -> None:
                self.calls.append(("label", *args))

            def set_sensitive(self, enabled: bool) -> None:
                self.calls.append(("sensitive", enabled))

        controller = object.__new__(IndicatorController)
        controller._indicator = Recorder()
        controller._status_item = Recorder()
        controller._details_item = Recorder()
        controller._demo_state = None
        demo_changes: list[MonitorState | None] = []
        controller._demo_state_setter = demo_changes.append

        controller._set_demo_state(MonitorState.IDLE)
        controller._apply_demo_state(MonitorState.IDLE)

        self.assertEqual(MonitorState.IDLE, controller._demo_state)
        self.assertEqual([MonitorState.IDLE], demo_changes)
        self.assertIn(
            (
                "icon",
                str(icon_path_for_state(MonitorState.IDLE)),
                "Vibe Monitor 已就绪，蓝色空心圆图标",
            ),
            controller._indicator.calls,
        )
        self.assertIn(("label", "演示", "Hermes +99"), controller._indicator.calls)
        self.assertIn(("label", "演示：已就绪"), controller._status_item.calls)
        self.assertIn(("sensitive", False), controller._status_item.calls)

    def test_snapshot_state_defaults_to_idle_and_rejects_unknown_values(self) -> None:
        self.assertEqual(MonitorState.IDLE, state_from_snapshot({}))
        self.assertEqual(
            MonitorState.NEEDS_ACTION,
            state_from_snapshot({"aggregate_state": "needs_action"}),
        )
        self.assertEqual(MonitorState.ERROR, coerce_monitor_state("unexpected"))

    def test_snapshot_details_are_ordered_and_bad_counts_are_safe(self) -> None:
        details = format_snapshot_details(
            {
                "counts": {
                    "working": 2,
                    "needs_action": "1",
                    "error": -3,
                    "idle": "bad",
                }
            }
        )
        self.assertEqual("工作 2 · 待判断 1 · 错误 0 · 待机 0", details)
        self.assertEqual("尚无活动会话", format_snapshot_details({}))

    def test_presentations_include_shape_in_accessible_description(self) -> None:
        for state in MonitorState:
            with self.subTest(state=state):
                item = presentation_for_state(state)
                self.assertIn("图标", item.accessible_description)

    def test_top_bar_names_the_single_active_provider(self) -> None:
        snapshot = {
            "aggregate_state": "working",
            "sessions": [
                {"provider": "codex", "state": "working"},
                {"provider": "claude", "state": "idle"},
            ],
        }
        self.assertEqual("Codex", format_active_provider_label(snapshot))
        snapshot["sessions"] = [{"provider": "hermes", "state": "working"}]
        self.assertEqual("Hermes", format_active_provider_label(snapshot))
        snapshot["sessions"] = [{"provider": "cursor", "state": "working"}]
        self.assertEqual("Cursor", format_active_provider_label(snapshot))

    def test_top_bar_combines_and_deduplicates_active_providers(self) -> None:
        snapshot = {
            "aggregate_state": "working",
            "sessions": [
                {"provider": "codex", "state": "working"},
                {"provider": "codex", "state": "working"},
                {"provider": "claude", "state": "working"},
            ],
        }
        self.assertEqual("Codex + Claude", format_active_provider_label(snapshot))

        snapshot["sessions"].append(
            {"provider": "hermes", "state": "working"}
        )
        self.assertEqual("GPT 2 · CC 1 · HM 1", format_active_provider_label(snapshot))

    def test_top_bar_switches_by_provider_count_and_keeps_fixed_order(self) -> None:
        for providers, expected in (
            (["codex"] * 8, "Codex"),
            (["claude"] * 3 + ["codex"] * 5, "Codex + Claude"),
            (["deepseek", "antigravity"], "Antigravity + DeepSeek Harness"),
            (["antigravity"] * 2 + [" Claude "] + ["codex"] * 5, "GPT 5 · CC 1 · AGY 2"),
            (["deepseek", "cursor", "hermes", "devin", "claude", "antigravity"] + ["codex"] * 12,
             "GPT 12 · CC 1 · AGY 1 · DV 1 · CUR 1 · HM 1 · DS 1"),
        ):
            with self.subTest(expected=expected):
                sessions = [{"provider": provider, "state": "working"} for provider in providers]
                snapshot = {"aggregate_state": "working", "sessions": sessions}
                self.assertEqual(expected, format_active_provider_label(snapshot))
                sessions.reverse()
                self.assertEqual(expected, format_active_provider_label(snapshot))

    def test_top_bar_counts_only_sessions_in_the_displayed_state(self) -> None:
        sessions = [
            {"provider": "codex", "state": "working"},
            {"provider": "devin", "state": "idle"},
            {"provider": "codex", "state": "needs_action"},
            {"provider": "claude", "state": "needs_action"},
            {"provider": "antigravity", "state": "needs_action"},
        ]
        snapshot = {"aggregate_state": "needs_action", "sessions": sessions}
        self.assertEqual("GPT 1 · CC 1 · AGY 1", format_active_provider_label(snapshot))
        sessions.append({"provider": "claude", "state": "error"})
        snapshot["aggregate_state"] = "error"
        self.assertEqual("Claude", format_active_provider_label(snapshot))

    def test_top_bar_follows_priority_and_clears_when_idle(self) -> None:
        snapshot = {
            "aggregate_state": "needs_action",
            "sessions": [
                {"provider": "claude", "state": "working"},
                {"provider": "hermes", "state": "needs_action"},
            ],
        }
        self.assertEqual("Hermes", format_active_provider_label(snapshot))
        self.assertEqual(
            "",
            format_active_provider_label(
                {
                    "aggregate_state": "idle",
                    "sessions": [{"provider": "codex", "state": "idle"}],
                }
            ),
        )

    def test_indicator_argument_parser_accepts_cli_forwarded_options(self) -> None:
        args = build_argument_parser().parse_args(["--poll-interval", "2.5"])
        self.assertEqual(2.5, args.poll_interval)


if __name__ == "__main__":
    unittest.main()
