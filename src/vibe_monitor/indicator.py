"""Ubuntu panel indicator for the aggregate Vibe Monitor state.

The GTK and Ayatana bindings are loaded lazily so non-desktop commands and
unit tests can import this module on systems where the indicator dependencies
are not installed.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

from .demo import read_demo_state, set_demo_state
from .diagnostics import record as record_diagnostic, snapshot_fields
from .codex_usage_menu import CodexUsageMenu
from .antigravity_usage_menu import AntigravityUsageMenu
from .model import MonitorState


_QUOTA_EXTENSION = "vibe-monitor-quotas@vibe-monitor.local"
_QUOTA_EXTENSION_DIR = Path("/usr/share/gnome-shell/extensions") / _QUOTA_EXTENSION


@dataclass(frozen=True, slots=True)
class StatePresentation:
    """User-facing presentation for one aggregate monitor state."""

    label: str
    icon_name: str
    color: str
    accessible_description: str


STATE_PRESENTATIONS: dict[MonitorState, StatePresentation] = {
    MonitorState.IDLE: StatePresentation(
        label="已就绪",
        icon_name="vibe-monitor-idle",
        color="#5B9CF6",
        accessible_description="Vibe Monitor 已就绪，蓝色空心圆图标",
    ),
    MonitorState.WORKING: StatePresentation(
        label="工作中",
        icon_name="vibe-monitor-working",
        color="#36C58B",
        accessible_description="Vibe Monitor 工作中，翡翠绿色播放图标",
    ),
    MonitorState.NEEDS_ACTION: StatePresentation(
        label="需要判断",
        icon_name="vibe-monitor-needs-action",
        color="#F0B429",
        accessible_description="Vibe Monitor 需要判断，琥珀黄色感叹号图标",
    ),
    MonitorState.ERROR: StatePresentation(
        label="发生错误",
        icon_name="vibe-monitor-error",
        color="#E85D68",
        accessible_description="Vibe Monitor 发生错误，珊瑚红色叉号图标",
    ),
}

_ASSET_DIRECTORY = Path(__file__).resolve().with_name("assets")
_DEFAULT_POLL_INTERVAL_SECONDS = 1.0
_INDICATOR_LABEL_GUIDE = "Hermes +99"
# Display order is independent of the last session to report activity.
_PROVIDER_LABELS = {
    "codex": ("Codex", "GPT"),
    "claude": ("Claude", "CC"),
    "antigravity": ("Antigravity", "AGY"),
    "devin": ("Devin", "DV"),
    "cursor": ("Cursor", "CUR"),
    "hermes": ("Hermes", "HM"),
    "deepseek": ("DeepSeek Harness", "DS"),
}
_DEPENDENCY_INSTALL_COMMAND = (
    "sudo apt install python3-gi gir1.2-gtk-3.0 "
    "gir1.2-ayatanaappindicator3-0.1 libayatana-appindicator3-1"
)


class IndicatorDependencyError(RuntimeError):
    """Raised when the graphical indicator runtime is unavailable."""


def coerce_monitor_state(value: object) -> MonitorState:
    """Convert a snapshot value into a known state, failing visibly on bad data."""

    if isinstance(value, MonitorState):
        return value
    try:
        return MonitorState(str(value))
    except (TypeError, ValueError):
        return MonitorState.ERROR


def state_from_snapshot(snapshot: Mapping[str, Any]) -> MonitorState:
    """Read the aggregate state; an absent state means an empty, idle daemon."""

    if "aggregate_state" not in snapshot:
        return MonitorState.IDLE
    return coerce_monitor_state(snapshot["aggregate_state"])


def presentation_for_state(state: MonitorState | str) -> StatePresentation:
    return STATE_PRESENTATIONS[coerce_monitor_state(state)]


def icon_path_for_state(state: MonitorState | str, *, alternate: bool = False) -> Path:
    presentation = presentation_for_state(state)
    prefix = "refresh-" if alternate else ""
    return _ASSET_DIRECTORY / f"{prefix}{presentation.icon_name}.svg"


def format_snapshot_details(snapshot: Mapping[str, Any]) -> str:
    """Build the compact status line shown in the indicator menu."""

    counts = snapshot.get("counts")
    if not isinstance(counts, Mapping):
        return "尚无活动会话"

    def count(state: MonitorState) -> int:
        value = counts.get(state.value, 0)
        if isinstance(value, bool):
            return int(value)
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 0

    return (
        f"工作 {count(MonitorState.WORKING)} · "
        f"待判断 {count(MonitorState.NEEDS_ACTION)} · "
        f"错误 {count(MonitorState.ERROR)} · "
        f"待机 {count(MonitorState.IDLE)}"
    )


def format_active_provider_label(snapshot: Mapping[str, Any]) -> str:
    """Name the providers responsible for the aggregate top-bar state."""

    aggregate_state = state_from_snapshot(snapshot)
    if aggregate_state is MonitorState.IDLE:
        return ""

    sessions = snapshot.get("sessions")
    if not isinstance(sessions, list):
        return ""

    counts: Counter[str] = Counter()
    for session in sessions:
        if not isinstance(session, Mapping):
            continue
        try:
            session_state = MonitorState(str(session.get("state")))
        except ValueError:
            continue
        if session_state is not aggregate_state:
            continue

        provider = session.get("provider")
        if isinstance(provider, str) and provider.strip():
            counts[provider.strip().lower()] += 1

    providers = [key for key in _PROVIDER_LABELS if key in counts]
    providers.extend(sorted(counts.keys() - _PROVIDER_LABELS.keys()))
    compact = len(providers) >= 3
    labels = []
    for key in providers:
        name, short = _PROVIDER_LABELS.get(key, (key[:18], key[:18]))
        labels.append(f"{short} {counts[key]}" if compact else name)
    return (" · " if compact else " + ").join(labels)


def format_session_rows(snapshot: Mapping[str, Any]) -> list[str]:
    """The daemon sorts by urgency, then recency. Show only recent idle sessions."""
    rows = []
    today = datetime.now().date()
    for session in snapshot.get("sessions", []):
        state = coerce_monitor_state(session.get("state"))
        if state == MonitorState.IDLE and len(rows) >= 8:
            break
        label = "待机" if state == MonitorState.IDLE else STATE_PRESENTATIONS[state].label
        provider, _ = _PROVIDER_LABELS.get(session.get("provider"), ("AI", "AI"))
        project = str(session.get("project") or "").replace("\\", "/").rstrip("/").split("/")[-1]
        project = " ".join(project.split())
        if len(project) > 26:
            project = project[:12] + "…" + project[-12:]
        try:
            activity = datetime.fromisoformat(str(session.get("updated_at"))).astimezone()
            clock = activity.strftime("%H:%M" if activity.date() == today else "%m-%d %H:%M")
        except (ValueError, OSError, OverflowError):
            clock = ""
        rows.append(" · ".join(part for part in (label, provider, project, clock) if part))
    return rows or ["尚无会话"]


def _load_desktop_bindings() -> tuple[Any, Any, Any, Any]:
    try:
        import gi
    except ImportError as exc:
        raise IndicatorDependencyError(
            "无法启动 Ubuntu 顶栏：缺少 PyGObject（gi）。请安装依赖："
            f"\n  {_DEPENDENCY_INSTALL_COMMAND}"
        ) from exc

    try:
        gi.require_version("Gtk", "3.0")
        gi.require_version("AyatanaAppIndicator3", "0.1")
        from gi.repository import AyatanaAppIndicator3, Gio, GLib, Gtk
    except (ImportError, ValueError) as exc:
        raise IndicatorDependencyError(
            "无法启动 Ubuntu 顶栏：未找到 GTK 3 或 AyatanaAppIndicator3。"
            f"请安装依赖：\n  {_DEPENDENCY_INSTALL_COMMAND}"
        ) from exc

    return Gtk, GLib, Gio, AyatanaAppIndicator3


def _status_notifier_watcher_available(Gio: Any, GLib: Any) -> bool:
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        result = bus.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            GLib.Variant("(s)", ("org.kde.StatusNotifierWatcher",)),
            GLib.VariantType.new("(b)"),
            Gio.DBusCallFlags.NONE,
            1000,
            None,
        )
        return bool(result.unpack()[0])
    except Exception:
        return False


def _prepare_quota_extension(Gio: Any, GLib: Any) -> int:
    """Enable our bundled GNOME extension. Return the session renderer version, or zero for text."""
    if "GNOME" not in os.environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":"):
        return 0
    if not (_QUOTA_EXTENSION_DIR / "metadata.json").is_file():
        return 0
    # A per-user extension can shadow the system copy with the same UUID.
    if os.path.lexists(Path(GLib.get_user_data_dir()) / "gnome-shell/extensions" / _QUOTA_EXTENSION):
        return 0
    source = Gio.SettingsSchemaSource.get_default()
    schema = source.lookup("org.gnome.shell", True) if source else None
    if not schema:
        return 0
    settings = Gio.Settings.new_full(schema, None, None)
    if (settings.get_boolean("disable-user-extensions")
            or _QUOTA_EXTENSION in settings.get_strv("disabled-extensions")):
        return 0

    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        interface = "org.gnome.Shell.Extensions"
        version, = bus.call_sync(
            "org.gnome.Shell", "/org/gnome/Shell", "org.freedesktop.DBus.Properties", "Get",
            GLib.Variant("(ss)", (interface, "ShellVersion")), None,
            Gio.DBusCallFlags.NO_AUTO_START, 1000, None,
        ).unpack()
        if version.split(".")[0] != "50":
            return 0
        info, = bus.call_sync(
            "org.gnome.Shell", "/org/gnome/Shell", interface, "GetExtensionInfo",
            GLib.Variant("(s)", (_QUOTA_EXTENSION,)), None,
            Gio.DBusCallFlags.NO_AUTO_START, 1000, None,
        ).unpack()
    except GLib.Error as exc:
        record_diagnostic("indicator", "quota_extension_unavailable", error=exc)
        return 0
    if info and info.get("path") != str(_QUOTA_EXTENSION_DIR):
        return 0

    # Shell discovers newly installed system extensions at login. Adding our
    # UUID here also activates an already discovered extension in this session.
    enabled = settings.get_strv("enabled-extensions")
    if _QUOTA_EXTENSION not in enabled:
        if not info.get("canChange", True) or not settings.is_writable("enabled-extensions"):
            record_diagnostic("indicator", "quota_extension_locked")
            return 0
        if not settings.set_strv("enabled-extensions", [*enabled, _QUOTA_EXTENSION]):
            record_diagnostic("indicator", "quota_extension_enable_failed")
            return 0
        Gio.Settings.sync()
        record_diagnostic("indicator", "quota_extension_requested")
    if not info or info.get("error"):
        record_diagnostic("indicator", "quota_extension_error" if info else "quota_extension_pending_login")
        return 0
    # A package update cannot replace JavaScript already loaded by Shell.
    return int(info.get("version", 0))


def _warn_missing_status_notifier_host() -> None:
    message = (
        "Ubuntu AppIndicator host is missing or disabled. "
        "Enable ubuntu-appindicators@ubuntu.com and log in again."
    )
    try:
        subprocess.run(
            ["notify-send", "--urgency=critical", "Vibe Monitor", message],
            check=False,
            timeout=3,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def _request_snapshot() -> Mapping[str, Any]:
    try:
        from .transport import request_snapshot
    except ImportError as exc:
        raise RuntimeError("无法加载 vibe_monitor.transport.request_snapshot") from exc

    # This call runs on the GTK main thread. Keep the timeout shorter than the
    # polling interval so a restarting daemon cannot freeze the panel menu.
    snapshot = request_snapshot(timeout=0.5)
    if not isinstance(snapshot, Mapping):
        raise TypeError("request_snapshot 必须返回映射类型的快照")
    return snapshot


def _clear_error_state() -> None:
    try:
        from .transport import clear_errors
    except ImportError as exc:
        raise RuntimeError("无法加载 vibe_monitor.transport.clear_errors") from exc
    clear_errors(timeout=0.5)


class IndicatorController:
    """Own the AppIndicator and periodically mirror the daemon snapshot."""

    _alternate_icon = False

    def __init__(
        self,
        *,
        Gtk: Any,
        GLib: Any,
        AppIndicator: Any,
        snapshot_provider: Callable[[], Mapping[str, Any]] = _request_snapshot,
        demo_state_provider: Callable[[], MonitorState | None] = read_demo_state,
        demo_state_setter: Callable[[MonitorState | None], None] = set_demo_state,
        poll_interval_seconds: float = _DEFAULT_POLL_INTERVAL_SECONDS,
        quota_extension_version: int = 0,
    ) -> None:
        self._Gtk = Gtk
        self._GLib = GLib
        self._snapshot_provider = snapshot_provider
        self._poll_interval_ms = max(250, int(poll_interval_seconds * 1000))
        self._demo_state_provider = demo_state_provider
        self._demo_state_setter = demo_state_setter
        self._demo_state: MonitorState | None = demo_state_provider()
        self._settings_window: Any | None = None
        self._last_diagnostic_display: dict[str, Any] | None = None
        self._diagnostic_display_at = 0.0

        missing_assets = [
            str(path)
            for state in MonitorState
            for path in (icon_path_for_state(state), icon_path_for_state(state, alternate=True))
            if not path.is_file()
        ]
        if missing_assets:
            raise IndicatorDependencyError(
                "顶栏图标资源不完整：" + ", ".join(missing_assets)
            )

        initial = STATE_PRESENTATIONS[MonitorState.IDLE]
        self._indicator = AppIndicator.Indicator.new(
            "vibe-monitor",
            str(icon_path_for_state(MonitorState.IDLE)),
            AppIndicator.IndicatorCategory.APPLICATION_STATUS,
        )
        self._indicator.set_status(AppIndicator.IndicatorStatus.ACTIVE)
        self._indicator.set_label("", _INDICATOR_LABEL_GUIDE)

        self._menu = Gtk.Menu()
        self._status_item = Gtk.MenuItem(label=f"状态：{initial.label}")
        self._session_menu = Gtk.Menu()
        self._status_item.set_submenu(self._session_menu)
        self._status_item.set_sensitive(False)
        self._session_items: list[Any] = []
        self._mode_items = []
        for smart, title in ((False, "全部通知"), (True, "智能通知")):
            item = Gtk.MenuItem(label=title)
            item.connect("activate", self._on_notification_mode, smart)
            self._session_menu.append(item)
            self._mode_items.append((item, smart, title))
        self._session_menu.append(Gtk.SeparatorMenuItem())
        # Like quota details, informational rows keep normal GNOME contrast
        # without an activation handler. Disabled menu items are dimmed.
        self._session_menu.append(Gtk.MenuItem(label="会话 · 最近活动时间"))
        self._session_menu.show_all()
        self._details_item = Gtk.MenuItem(label="正在连接本地服务…")
        self._details_item.set_sensitive(False)
        self._refresh_item = Gtk.MenuItem(label="立即刷新")
        self._refresh_item.connect("activate", self._on_refresh)
        self._clear_errors_item = Gtk.MenuItem(label="清除错误状态")
        self._clear_errors_item.connect("activate", self._on_clear_errors)
        self._settings_item = Gtk.MenuItem(label="设置…")
        self._settings_item.connect("activate", self._on_settings)
        self._quit_item = Gtk.MenuItem(label="退出顶栏")
        self._quit_item.connect("activate", self._on_quit)

        self._menu.append(self._status_item)
        self._menu.append(self._details_item)
        self._menu.append(Gtk.SeparatorMenuItem())
        self._codex_usage = CodexUsageMenu(
            Gtk, GLib, self._menu, legacy_layout=0 < quota_extension_version < 4,
        )
        self._menu.append(self._refresh_item)
        self._menu.append(self._clear_errors_item)
        self._menu.append(Gtk.SeparatorMenuItem())
        self._menu.append(self._settings_item)
        self._menu.append(self._quit_item)
        self._antigravity_usage = AntigravityUsageMenu(
            Gtk, GLib, self._menu, before_item=self._refresh_item, extension_version=quota_extension_version,
        )
        self._menu.show_all()
        self._indicator.set_menu(self._menu)

    def start(self) -> None:
        record_diagnostic("indicator", "started")
        self.poll_once()
        self._codex_usage.start()
        self._antigravity_usage.start()
        self._GLib.timeout_add(self._poll_interval_ms, self._poll_callback)
        try:
            self._Gtk.main()
        finally:
            self._codex_usage.close()
            self._antigravity_usage.close()

    def _set_icon(self, state: MonitorState) -> None:
        self._indicator.set_icon_full(
            str(icon_path_for_state(state, alternate=self._alternate_icon)),
            STATE_PRESENTATIONS[state].accessible_description,
        )

    def poll_once(self) -> None:
        try:
            self._demo_state = self._demo_state_provider()
        except OSError:
            # A transient runtime-directory failure must not take down the
            # indicator; keep showing the most recent local value.
            pass
        if self._demo_state is not None:
            self._apply_demo_state(self._demo_state)
            return

        try:
            snapshot = self._snapshot_provider()
            if not isinstance(snapshot, Mapping):
                raise TypeError("快照不是映射类型")
        except Exception as exc:  # Keep the panel alive while the daemon restarts.
            message = " ".join(str(exc).split()) or exc.__class__.__name__
            self._apply_error(f"本地服务不可用：{message[:180]}", error=exc)
            return

        state = state_from_snapshot(snapshot)
        presentation = STATE_PRESENTATIONS[state]
        self._set_icon(state)
        provider_label = format_active_provider_label(snapshot)
        self._indicator.set_label(provider_label, _INDICATOR_LABEL_GUIDE)
        status_label = f"状态：{presentation.label}"
        if provider_label:
            status_label += f" · {provider_label}"
        self._status_item.set_label(status_label)
        self._details_item.set_label(format_snapshot_details(snapshot))
        if "smart_notifications" in snapshot:
            self._update_session_menu(snapshot)
        self._record_display(state, snapshot, mode="live")

    def _update_session_menu(self, snapshot: Mapping[str, Any]) -> None:
        self._status_item.set_sensitive(True)
        for item, smart, title in self._mode_items:
            item.set_label(("✓  " if smart == snapshot["smart_notifications"] else "     ") + title)
        rows = format_session_rows(snapshot)
        while len(self._session_items) > len(rows):
            self._session_menu.remove(self._session_items.pop())
        while len(self._session_items) < len(rows):
            item = self._Gtk.MenuItem()
            self._session_menu.append(item)
            self._session_items.append(item)
            item.show()
        for item, text in zip(self._session_items, rows):
            if item.get_label() != text:
                item.set_label(text)

    def _on_notification_mode(self, item: Any, smart: bool) -> None:
        from .config import load_config, save_config
        from .transport import send_request

        try:
            current = load_config(apply_environment=False)
            if current.notifications.smart_notifications != smart:
                updated = replace(current, notifications=replace(current.notifications, smart_notifications=smart))
                save_config(updated, expected=current)
            result = send_request({"op": "reload_notification_mode"}, timeout=0.5)
            if result["smart_notifications"] != smart:
                raise RuntimeError("后台读取的通知模式与当前设置不一致")
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            dialog = self._Gtk.MessageDialog(
                modal=True, message_type=self._Gtk.MessageType.ERROR,
                buttons=self._Gtk.ButtonsType.OK, text="未能确认通知模式，请检查设置和后台服务。",
            )
            dialog.format_secondary_text(str(error)[:180])
            dialog.run()
            dialog.destroy()
        self.poll_once()

    def _apply_error(self, message: str, *, error: BaseException | None = None) -> None:
        self._set_icon(MonitorState.ERROR)
        self._indicator.set_label("服务异常", _INDICATOR_LABEL_GUIDE)
        self._status_item.set_label("状态：本地服务不可用")
        self._status_item.set_sensitive(False)
        self._details_item.set_label(message)
        self._record_display(MonitorState.ERROR, {}, mode="unavailable", error=error)

    def _record_display(
        self, state: MonitorState, snapshot: Mapping[str, Any], *, mode: str,
        error: BaseException | None = None,
    ) -> None:
        details = {**snapshot_fields(snapshot), "display_state": state, "mode": mode,
                   "error_type": type(error).__name__ if error is not None else None}
        now = time.monotonic()
        if (details != getattr(self, "_last_diagnostic_display", None)
                or now - getattr(self, "_diagnostic_display_at", 0.0) >= 60):
            record_diagnostic("indicator", "display_requested", snapshot=snapshot,
                              display_state=state, mode=mode, error=error,
                              alternate_icon=self._alternate_icon)
            self._last_diagnostic_display = details
            self._diagnostic_display_at = now

    def _poll_callback(self) -> bool:
        self.poll_once()
        return True

    def _on_refresh(self, _item: Any) -> None:
        record_diagnostic("indicator", "manual_refresh")
        self._last_diagnostic_display = None
        self._set_demo_state(None)
        # Ayatana suppresses NewIcon for an unchanged path. Switch between two
        # names for the same SVG and keep that name stable on subsequent polls.
        self._alternate_icon = not self._alternate_icon
        self.poll_once()
        self._codex_usage.refresh()
        self._antigravity_usage.refresh_now()

    def _on_clear_errors(self, _item: Any) -> None:
        record_diagnostic("indicator", "manual_clear_errors")
        self._last_diagnostic_display = None
        self._set_demo_state(None)
        try:
            _clear_error_state()
        except Exception as exc:
            message = " ".join(str(exc).split()) or exc.__class__.__name__
            self._apply_error(f"无法清除错误状态：{message[:180]}", error=exc)
            return
        self.poll_once()


    def _set_demo_state(self, state: MonitorState | None) -> None:
        self._demo_state = state
        setter = getattr(self, "_demo_state_setter", None)
        if setter is not None:
            try:
                setter(state)
            except OSError as exc:
                message = " ".join(str(exc).split()) or exc.__class__.__name__
                self._details_item.set_label(f"无法切换状态演示：{message[:160]}")

    def _apply_demo_state(self, state: MonitorState) -> None:
        presentation = STATE_PRESENTATIONS[state]
        self._set_icon(state)
        self._indicator.set_label("演示", _INDICATOR_LABEL_GUIDE)
        self._status_item.set_label(f"演示：{presentation.label}")
        self._status_item.set_sensitive(False)
        self._details_item.set_label("状态演示")
        self._record_display(state, {}, mode="demo")


    def _on_settings(self, _item: Any) -> None:
        if self._settings_window is not None:
            self._settings_window.present()
            return
        try:
            from .settings import SettingsWindow

            window = SettingsWindow(Gtk=self._Gtk, codex_usage=self._codex_usage,
                                    antigravity_usage=self._antigravity_usage)
            window.connect_destroy(self._on_settings_destroyed)
            self._settings_window = window
            window.show()
        except Exception as exc:
            message = " ".join(str(exc).split()) or exc.__class__.__name__
            self._details_item.set_label(f"无法打开设置：{message[:180]}")

    def _on_settings_destroyed(self) -> None:
        self._settings_window = None


    def _on_quit(self, _item: Any) -> None:
        self._codex_usage.close()
        self._antigravity_usage.close()
        self._Gtk.main_quit()


def _gtk_session_is_available(Gtk: Any) -> bool:
    try:
        result = Gtk.init_check(None)
    except TypeError:
        result = Gtk.init_check()
    if isinstance(result, tuple):
        return bool(result[0])
    return bool(result)


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Vibe Monitor Ubuntu 顶栏前端")
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=float(
            os.environ.get(
                "VIBE_MONITOR_POLL_INTERVAL", _DEFAULT_POLL_INTERVAL_SECONDS
            )
        ),
        help="状态轮询间隔（秒，最小 0.25）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # The project CLI imports and calls main() after it has consumed the
    # ``indicator`` subcommand. Only parse argv when this module is invoked
    # directly or a caller explicitly provides indicator-specific arguments.
    args = build_argument_parser().parse_args([] if argv is None else argv)
    if args.poll_interval <= 0:
        print("--poll-interval 必须大于 0", file=sys.stderr)
        return 2

    try:
        Gtk, GLib, Gio, AppIndicator = _load_desktop_bindings()
        if not _gtk_session_is_available(Gtk):
            raise IndicatorDependencyError(
                "无法启动 Ubuntu 顶栏：当前没有可用的图形会话。"
                "请在 GNOME 登录后运行，并确认 DISPLAY 或 WAYLAND_DISPLAY 已导入用户服务。"
            )
        if not _status_notifier_watcher_available(Gio, GLib):
            _warn_missing_status_notifier_host()
            print(
                "Vibe Monitor: 没有检测到 StatusNotifierWatcher；"
                "请启用 Ubuntu AppIndicators 扩展并重新登录。",
                file=sys.stderr,
            )
        controller = IndicatorController(
            Gtk=Gtk,
            GLib=GLib,
            AppIndicator=AppIndicator,
            poll_interval_seconds=args.poll_interval,
            quota_extension_version=_prepare_quota_extension(Gio, GLib),
        )
        controller.start()
    except IndicatorDependencyError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
