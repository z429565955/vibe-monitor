"""Native GTK settings window for Vibe Monitor.

GTK is loaded lazily so the daemon and hook commands remain usable on systems
without desktop bindings.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Callable, Sequence

from . import __version__
from .codex_usage_menu import CodexUsageMenu
from .antigravity_usage_menu import AntigravityUsageMenu
from .config import (
    AppConfig,
    ConfigValidationError,
    DesktopNotificationConfig,
    FEISHU_BOT_PROVIDERS,
    FeishuBotConfig,
    FeishuConfig,
    FeishuProjectConfig,
    NotificationConfig,
    WeComConfig,
    load_config,
    save_config,
    validate_config,
)
from .demo import read_demo_state, set_demo_state
from .indicator import STATE_PRESENTATIONS
from .integration_setup import (
    format_status_line,
    inspect_integration_statuses,
    install_detected_integrations,
)
from .model import MonitorState
from .paths import config_dir, config_file


_ENVIRONMENT_CREDENTIALS = {
    "VIBE_MONITOR_WECOM_WEBHOOK": "企业微信 Webhook",
    "VIBE_MONITOR_FEISHU_APP_ID": "飞书 App ID",
    "VIBE_MONITOR_FEISHU_APP_SECRET": "飞书 App Secret",
    "VIBE_MONITOR_FEISHU_RECEIVE_ID": "飞书接收者 ID",
}


class SettingsDependencyError(RuntimeError):
    """Raised when GTK settings cannot run in the current environment."""


def settings_version_text(version: str = __version__) -> str:
    """Return the product version shown in the graphical settings window."""

    return f"当前版本：{version}"


def _load_gtk() -> Any:
    try:
        import gi
    except ImportError as exc:
        raise SettingsDependencyError(
            "无法打开设置：缺少 PyGObject（gi）。请安装 python3-gi 和 gir1.2-gtk-3.0。"
        ) from exc
    try:
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
    except (ImportError, ValueError) as exc:
        raise SettingsDependencyError(
            "无法打开设置：未找到 GTK 3。请安装 gir1.2-gtk-3.0。"
        ) from exc
    return Gtk


def _gtk_session_is_available(Gtk: Any) -> bool:
    try:
        result = Gtk.init_check(None)
    except TypeError:
        result = Gtk.init_check()
    return bool(result[0]) if isinstance(result, tuple) else bool(result)


def configured_environment_overrides(path: Path | None = None) -> tuple[str, ...]:
    """Return credential labels overridden outside the graphical config.

    Only variable names are inspected. Secret values are never returned.
    """

    present = {name for name in _ENVIRONMENT_CREDENTIALS if os.environ.get(name)}
    source = path or (config_dir() / "environment")
    try:
        content = source.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError, UnicodeError):
        content = ""
    for line in content.splitlines():
        match = re.match(r"^\s*(VIBE_MONITOR_(?:WECOM|FEISHU)_[A-Z_]+)\s*=", line)
        if match and match.group(1) in _ENVIRONMENT_CREDENTIALS:
            present.add(match.group(1))
    return tuple(
        _ENVIRONMENT_CREDENTIALS[name]
        for name in _ENVIRONMENT_CREDENTIALS
        if name in present
    )


def restart_daemon_service() -> bool:
    """Ask the installed user service to reload settings, without exposing stderr."""

    if os.name == "nt":
        return False
    try:
        result = subprocess.run(
            ["systemctl", "--user", "restart", "vibe-monitor-daemon.service"],
            check=False,
            timeout=15,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _parse_identifier_list(value: str) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for item in re.split(r"[,;\s]+", value):
        identifier = item.strip()
        if identifier and identifier not in seen:
            result.append(identifier)
            seen.add(identifier)
    return tuple(result)


def validate_settings_config(
    config: AppConfig,
    environment_overrides: Sequence[str] = (),
) -> None:
    """Validate required form fields while honoring advanced environment overrides."""

    validate_config(config)
    external = set(environment_overrides)
    wecom = config.notifications.wecom
    if (
        wecom.enabled
        and not wecom.webhook_url
        and "企业微信 Webhook" not in external
    ):
        raise ConfigValidationError("启用企业微信前，请填写 Webhook URL。")

    feishu = config.notifications.feishu
    required = (
        (feishu.app_id, "飞书 App ID", "App ID"),
        (feishu.app_secret, "飞书 App Secret", "App Secret"),
        (feishu.receive_id, "飞书接收者 ID", "通知接收者 ID"),
    )
    missing = [
        label
        for value, override, label in required
        if not value and override not in external
    ]
    if feishu.enabled and missing:
        raise ConfigValidationError("启用飞书前，请填写" + "、".join(missing) + "。")
    if (
        feishu.enabled
        and feishu.receive_id_type == "open_id"
        and feishu.receive_id
        and not feishu.receive_id.startswith("ou_")
    ):
        raise ConfigValidationError(
            "接收者 ID 类型为 Open ID 时，通知接收者 ID 应是以 ou_ 开头的值。"
        )
    invalid_operators = [
        operator
        for operator in feishu.allowed_operator_open_ids
        if not operator.startswith("ou_")
    ]
    if (
        feishu.enabled
        and (
            feishu.codex_reply_all_projects
            or feishu.claude_reply_default_enabled
            or feishu.auto_worktree_groups
        )
        and invalid_operators
    ):
        raise ConfigValidationError("操作人 Open ID 应是以 ou_ 开头的值。")


class SettingsWindow:
    """Build and coordinate the native settings window."""

    def __init__(
        self,
        *,
        Gtk: Any,
        path: Path | None = None,
        restart_service: Callable[[], bool] = restart_daemon_service,
        demo_state_setter: Callable[[MonitorState | None], None] = set_demo_state,
        codex_usage: CodexUsageMenu | None = None,
        antigravity_usage: AntigravityUsageMenu | None = None,
    ) -> None:
        self._Gtk = Gtk
        self._path = path or config_file()
        self._restart_service = restart_service
        self._demo_state_setter = demo_state_setter
        # Do not copy credentials inherited from a shell or systemd environment
        # into config.toml merely because the user opens and saves this window.
        self._config = load_config(self._path, apply_environment=False)

        self.window = Gtk.Window(title="Vibe Monitor 设置")
        self.window.set_default_size(720, 740)
        self.window.set_border_width(18)
        self._codex_usage = codex_usage
        if self._codex_usage is None:
            from gi.repository import GLib

            self._codex_usage = CodexUsageMenu(Gtk, GLib)
            self.connect_destroy(self._codex_usage.close)
            self._codex_usage.start()
        self._antigravity_usage = antigravity_usage
        if self._antigravity_usage is None:
            from gi.repository import GLib
            self._antigravity_usage = AntigravityUsageMenu(Gtk, GLib)
            self.connect_destroy(self._antigravity_usage.close)
            self._antigravity_usage.start()

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self.window.add(root)

        title = Gtk.Label()
        title.set_markup("<span size='x-large' weight='bold'>Vibe Monitor 设置</span>")
        title.set_xalign(0)
        root.pack_start(title, False, False, 0)

        subtitle = self._description(
            "配置通知和管理账户额度。通知设置保存后会自动尝试重新启动后台服务。"
        )
        root.pack_start(subtitle, False, False, 0)

        version = self._description(settings_version_text())
        version.set_selectable(True)
        root.pack_start(version, False, False, 0)

        self._environment_overrides = configured_environment_overrides(
            self._path.parent / "environment"
        )
        if self._environment_overrides:
            notice = self._description(
                "注意：后台环境文件中的 "
                + "、".join(self._environment_overrides)
                + " 会优先于这里保存的同名值。"
            )
            notice.get_style_context().add_class("warning")
            root.pack_start(notice, False, False, 0)

        notebook = Gtk.Notebook()
        notebook.set_scrollable(True)
        notebook.set_hexpand(True)
        notebook.set_vexpand(True)
        root.pack_start(notebook, True, True, 0)
        notebook.append_page(self._build_general_page(), Gtk.Label(label="常规"))
        notebook.append_page(
            self._build_usage_page(), Gtk.Label(label="额度管理")
        )
        notebook.append_page(self._build_wecom_page(), Gtk.Label(label="企业微信"))
        notebook.append_page(self._build_feishu_page(), Gtk.Label(label="飞书 / Lark"))
        notebook.append_page(self._build_feishu_routing_page(), Gtk.Label(label="项目群"))

        self._status_label = self._description("")
        root.pack_start(self._status_label, False, False, 0)

        actions = Gtk.ButtonBox(orientation=Gtk.Orientation.HORIZONTAL)
        actions.set_layout(Gtk.ButtonBoxStyle.END)
        actions.set_spacing(8)
        cancel = Gtk.Button(label="关闭")
        cancel.connect("clicked", lambda _button: self.window.destroy())
        save = Gtk.Button(label="保存并应用")
        save.get_style_context().add_class("suggested-action")
        save.connect("clicked", self._on_save)
        actions.add(cancel)
        actions.add(save)
        root.pack_end(actions, False, False, 0)

    def show(self) -> None:
        self.window.show_all()
        self._sync_wecom_sensitivity()
        self._sync_feishu_sensitivity()
        self.window.present()

    def present(self) -> None:
        if self._integration_expander.get_expanded():
            self._refresh_integration_statuses()
        self.window.present()

    def connect_destroy(self, callback: Callable[[], None]) -> None:
        self.window.connect("destroy", lambda _window: callback())

    def _description(self, text: str) -> Any:
        label = self._Gtk.Label(label=text)
        label.set_xalign(0)
        label.set_line_wrap(True)
        label.set_selectable(False)
        return label

    def _page(self) -> tuple[Any, Any]:
        scroller = self._Gtk.ScrolledWindow()
        scroller.set_policy(
            self._Gtk.PolicyType.NEVER,
            self._Gtk.PolicyType.AUTOMATIC,
        )
        grid = self._Gtk.Grid()
        grid.set_border_width(18)
        grid.set_row_spacing(12)
        grid.set_column_spacing(16)
        grid.set_column_homogeneous(False)
        scroller.add(grid)
        return scroller, grid

    def _section(self, grid: Any, row: int, text: str) -> int:
        label = self._Gtk.Label()
        label.set_markup(f"<b>{text}</b>")
        label.set_xalign(0)
        grid.attach(label, 0, row, 2, 1)
        return row + 1

    def _field_label(self, text: str) -> Any:
        label = self._Gtk.Label(label=text)
        label.set_xalign(1)
        return label

    def _add_field(self, grid: Any, row: int, label: str, widget: Any) -> int:
        widget.set_hexpand(True)
        grid.attach(self._field_label(label), 0, row, 1, 1)
        grid.attach(widget, 1, row, 1, 1)
        return row + 1
    def _entry(self, value: str | None = None, *, secret: bool = False) -> Any:
        entry = self._Gtk.Entry()
        entry.set_text(value or "")
        if secret:
            entry.set_visibility(False)
            entry.set_invisible_char("•")
        return entry

    def _spin(self, value: float, minimum: float, maximum: float, step: float) -> Any:
        spin = self._Gtk.SpinButton.new_with_range(minimum, maximum, step)
        spin.set_value(value)
        spin.set_numeric(True)
        spin.set_digits(1 if step < 1 else 0)
        return spin

    def _build_general_page(self) -> Any:
        page, grid = self._page()
        config = self._config.notifications
        row = self._section(grid, 0, "通知行为")
        self._notification_mode = self._Gtk.ComboBoxText()
        self._notification_mode.append("all", "全部通知")
        self._notification_mode.append("smart", "智能通知")
        self._notification_mode.set_active_id("smart" if config.smart_notifications else "all")
        row = self._add_field(grid, row, "通知模式", self._notification_mode)
        grid.attach(self._description(
            "智能通知仅静音能确认的 Orca 内部回信。待处理、失败和来源不明的回复仍按原设置通知。"
        ), 1, row, 1, 1)
        row += 1
        self._completion_delay = self._spin(
            config.completion_delay_seconds, 0.0, 600.0, 0.5
        )
        row = self._add_field(grid, row, "完成通知延迟（秒）", self._completion_delay)

        row = self._section(grid, row + 1, "Ubuntu 桌面通知")
        self._desktop_enabled = self._Gtk.CheckButton(label="启用桌面通知")
        self._desktop_enabled.set_active(config.desktop.enabled)
        grid.attach(self._desktop_enabled, 1, row, 1, 1)
        row += 1
        self._desktop_summary = self._Gtk.CheckButton(label="通知中包含摘要")
        self._desktop_summary.set_active(config.desktop.include_summary)
        grid.attach(self._desktop_summary, 1, row, 1, 1)
        row += 1
        grid.attach(
            self._description("摘要可能显示在锁屏通知历史中；默认建议关闭。"),
            1,
            row,
            1,
            1,
        )
        row = self._section(grid, row + 2, "故障排查")
        self._integration_expander = self._Gtk.Expander(label="接入状态")
        self._integration_expander.add(self._build_integration_controls())
        self._integration_expander.connect("notify::expanded", self._on_integration_expanded)
        grid.attach(self._integration_expander, 0, row, 2, 1)

        demo = self._Gtk.Expander(label="状态演示（图标测试）")
        demo.add(self._build_demo_controls())
        grid.attach(demo, 0, row + 1, 2, 1)
        return page

    def _build_integration_controls(self) -> Any:
        box = self._Gtk.Box(orientation=self._Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(8)
        box.pack_start(self._description("工具会自动接入；未收到状态或通知时，可在这里检查。"), False, False, 0)
        self._integration_status_box = self._Gtk.Box(
            orientation=self._Gtk.Orientation.VERTICAL, spacing=4
        )
        box.pack_start(self._integration_status_box, False, False, 0)
        configure = self._Gtk.Button(label="重新检测并配置")
        configure.set_halign(self._Gtk.Align.START)
        configure.connect("clicked", self._on_configure_integrations)
        box.pack_start(configure, False, False, 0)
        self._integration_result_label = self._description("")
        box.pack_start(self._integration_result_label, False, False, 0)
        return box

    def _on_integration_expanded(self, expander: Any, _parameter: Any) -> None:
        if expander.get_expanded():
            self._refresh_integration_statuses()

    def _refresh_integration_statuses(self) -> bool:
        try:
            statuses = inspect_integration_statuses()
        except Exception as error:
            detail = " ".join(str(error).split()) or error.__class__.__name__
            self._integration_result_label.set_text(f"接入检查失败：{detail[:180]}")
            return False
        for child in self._integration_status_box.get_children():
            self._integration_status_box.remove(child)
        for status in statuses:
            self._integration_status_box.pack_start(
                self._description(format_status_line(status)), False, False, 0
            )
        self._integration_status_box.show_all()
        self._integration_result_label.set_text("")
        return True

    def _on_configure_integrations(self, _button: Any) -> None:
        try:
            results = install_detected_integrations()
        except Exception as error:
            detail = " ".join(str(error).split()) or error.__class__.__name__
            self._integration_result_label.set_text(f"接入配置失败：{detail[:180]}")
            return
        if not self._refresh_integration_statuses():
            return
        errors = [f"{result.label}：{result.error}" for result in results if result.error]
        self._integration_result_label.set_text(
            "接入配置失败：" + "；".join(errors) if errors else "重新检测完成。"
        )

    def _refresh_usage(self) -> None:
        self._codex_usage.refresh()
        self._antigravity_usage.refresh_now()

    def _build_usage_page(self) -> Any:
        page, grid = self._page()
        legend = self._description("")
        legend.set_markup(
            '<b>┃</b> 预计已用　<span foreground="#249878">▬</span> 预计范围内　'
            '<span foreground="#e66a32">▬</span> 超出部分　　<small>时间均为 UTC+8</small>\n'
            '<small>预计已用按本周期已过的时间比例计算，实际已用以最近更新为准。缺少重置时间时显示“—”。</small>'
        )
        grid.attach(legend, 0, 0, 2, 1)
        for row, name, controls in (
            (1, "Codex", self._codex_usage.build_management_controls(self._refresh_usage)),
            (4, "Antigravity", self._antigravity_usage.build_management_controls()),
        ):
            heading = self._Gtk.Label(xalign=0)
            heading.set_markup(f"<big><b>{name}</b></big>")
            grid.attach(heading, 0, row, 1, 1)
            controls.set_halign(self._Gtk.Align.END)
            grid.attach(controls, 1, row, 1, 1)
        grid.attach(self._codex_usage.build_account_panel(), 0, 2, 2, 1)
        grid.attach(self._description("Codex 每小时自动更新。调整顺序和显示设置后，顶栏会同步更新。"),
                    0, 3, 2, 1)
        grid.attach(self._antigravity_usage.build_account_panel(), 0, 5, 2, 1)
        grid.attach(self._description(
            "手动刷新只查询 agy 当前登录的 Google 账户。其他账户保留上次数据，超过 1 小时标为过期。\n"
            "隐藏只影响顶栏。从列表移除会清除本地记录，不影响 Google 账户或 agy 登录。"
        ), 0, 6, 2, 1)
        return page

    def _build_wecom_page(self) -> Any:
        page, grid = self._page()
        config = self._config.notifications.wecom
        row = self._section(grid, 0, "企业微信群机器人")
        self._wecom_enabled = self._Gtk.CheckButton(label="启用企业微信通知")
        self._wecom_enabled.set_active(config.enabled)
        self._wecom_enabled.connect(
            "toggled", lambda _button: self._sync_wecom_sensitivity()
        )
        grid.attach(self._wecom_enabled, 1, row, 1, 1)
        row += 1

        self._wecom_webhook = self._entry(config.webhook_url, secret=True)
        row = self._add_field(grid, row, "Webhook URL", self._wecom_webhook)
        show_secret = self._Gtk.CheckButton(label="显示 Webhook")
        show_secret.connect(
            "toggled",
            lambda button: self._wecom_webhook.set_visibility(button.get_active()),
        )
        grid.attach(show_secret, 1, row, 1, 1)
        row += 1

        self._wecom_mentions = self._entry(", ".join(config.mention_user_ids))
        self._wecom_mentions.set_placeholder_text("多个用户 ID 用逗号或空格分隔")
        row = self._add_field(grid, row, "提醒用户 ID", self._wecom_mentions)
        self._wecom_timeout = self._spin(config.timeout_seconds, 0.5, 120.0, 0.5)
        row = self._add_field(grid, row, "网络超时（秒）", self._wecom_timeout)
        self._wecom_summary = self._Gtk.CheckButton(label="通知中包含 AI 摘要")
        self._wecom_summary.set_active(config.include_summary)
        grid.attach(self._wecom_summary, 1, row, 1, 1)
        row += 1
        grid.attach(
            self._description(
                "Webhook 是密钥，配置文件会以仅当前用户可读的 0600 权限保存。"
                "摘要会离开本机，默认建议关闭。"
            ),
            1,
            row,
            1,
            1,
        )
        self._wecom_controls = (
            self._wecom_webhook,
            show_secret,
            self._wecom_mentions,
            self._wecom_timeout,
            self._wecom_summary,
        )
        return page

    def _build_demo_controls(self) -> Any:
        grid = self._Gtk.Grid()
        grid.set_margin_top(8)
        grid.set_row_spacing(8)
        grid.set_column_spacing(8)
        grid.attach(
            self._description(
                "选择一种状态即可预览顶栏图标。演示只改变显示，不会修改 AI 的真实状态，也不会发送通知。"
            ),
            0,
            0,
            4,
            1,
        )

        for index, state in enumerate(
            (
                MonitorState.IDLE,
                MonitorState.WORKING,
                MonitorState.NEEDS_ACTION,
                MonitorState.ERROR,
            )
        ):
            presentation = STATE_PRESENTATIONS[state]
            button = self._Gtk.Button(label=presentation.label)
            button.set_hexpand(True)
            button.connect("clicked", self._on_demo_state, state)
            grid.attach(button, index, 1, 1, 1)

        live = self._Gtk.Button(label="返回实时状态")
        live.connect("clicked", self._on_demo_state, None)
        grid.attach(live, 3, 2, 1, 1)

        current = read_demo_state()
        current_text = (
            f"当前演示：{STATE_PRESENTATIONS[current].label}"
            if current is not None
            else "当前显示：实时状态"
        )
        self._demo_status_label = self._description(current_text)
        grid.attach(self._demo_status_label, 0, 2, 3, 1)
        return grid

    def _on_demo_state(
        self,
        _button: Any,
        state: MonitorState | None,
    ) -> None:
        try:
            self._demo_state_setter(state)
        except (OSError, ValueError) as error:
            detail = " ".join(str(error).split()) or error.__class__.__name__
            self._show_error("无法切换状态演示", detail[:240])
            return
        if state is None:
            self._demo_status_label.set_text("当前显示：实时状态")
        else:
            self._demo_status_label.set_text(
                f"当前演示：{STATE_PRESENTATIONS[state].label}"
            )

    def _build_feishu_page(self) -> Any:
        page, grid = self._page()
        config = self._config.notifications.feishu
        row = self._section(grid, 0, "默认通知机器人")
        self._feishu_enabled = self._Gtk.CheckButton(label="启用飞书通知")
        self._feishu_enabled.set_active(config.enabled)
        self._feishu_enabled.connect(
            "toggled", lambda _button: self._sync_feishu_sensitivity()
        )
        grid.attach(self._feishu_enabled, 1, row, 1, 1)
        row += 1

        self._feishu_completion = self._Gtk.CheckButton(label="默认推送完成通知和摘要")
        self._feishu_completion.set_active(config.completion_notifications)
        grid.attach(self._feishu_completion, 1, row, 1, 1)
        row += 1
        grid.attach(self._description(
            "控制 AI 的本轮回复、进度摘要和完成推送；待处理与报错仍会提醒。"
            "可在“项目群”中单独设置项目或 worktree。"
        ), 1, row, 1, 1)
        row += 1

        self._feishu_app_id = self._entry(config.app_id)
        row = self._add_field(grid, row, "App ID", self._feishu_app_id)
        self._feishu_app_secret = self._entry(config.app_secret, secret=True)
        row = self._add_field(grid, row, "App Secret", self._feishu_app_secret)
        show_secret = self._Gtk.CheckButton(label="显示 App Secret")
        show_secret.connect(
            "toggled",
            lambda button: self._feishu_app_secret.set_visibility(button.get_active()),
        )
        grid.attach(show_secret, 1, row, 1, 1)
        row += 1

        self._feishu_receive_id = self._entry(config.receive_id)
        row = self._add_field(grid, row, "通知接收者 ID", self._feishu_receive_id)
        self._feishu_receive_type = self._Gtk.ComboBoxText()
        for value, label in (
            ("open_id", "Open ID"),
            ("user_id", "User ID"),
            ("union_id", "Union ID"),
            ("chat_id", "群聊 Chat ID"),
            ("email", "邮箱"),
        ):
            self._feishu_receive_type.append(value, label)
        self._feishu_receive_type.set_active_id(config.receive_id_type)
        row = self._add_field(grid, row, "接收者 ID 类型", self._feishu_receive_type)

        self._feishu_domain = self._Gtk.ComboBoxText()
        self._feishu_domain.append("https://open.feishu.cn", "飞书中国版")
        self._feishu_domain.append("https://open.larksuite.com", "Lark 国际版")
        self._feishu_domain.set_active_id(config.domain)
        row = self._add_field(grid, row, "平台", self._feishu_domain)
        self._feishu_timeout = self._spin(config.timeout_seconds, 0.5, 120.0, 0.5)
        row = self._add_field(grid, row, "网络超时（秒）", self._feishu_timeout)
        self._feishu_summary = self._Gtk.CheckButton(label="通知中包含 AI 摘要")
        self._feishu_summary.set_active(config.include_summary)
        grid.attach(self._feishu_summary, 1, row, 1, 1)
        row += 1

        row = self._section(grid, row + 1, "默认入口回复与 worktree 群成员")
        self._feishu_operators = self._entry(
            ", ".join(config.allowed_operator_open_ids)
        )
        self._feishu_operators.set_placeholder_text("ou_xxx，多个 Open ID 用逗号分隔")
        row = self._add_field(grid, row, "操作人 Open ID", self._feishu_operators)
        grid.attach(
            self._description(
                "Open ID 可在同一应用的飞书开放平台 API 调试台中，通过“手机号或邮箱获取用户 ID”接口查询；"
                "将 user_id_type 设为 open_id。"
            ),
            1,
            row,
            1,
            1,
        )
        row += 1
        self._feishu_controls = (
            self._feishu_completion,
            self._feishu_app_id,
            self._feishu_app_secret,
            show_secret,
            self._feishu_receive_id,
            self._feishu_receive_type,
            self._feishu_domain,
            self._feishu_timeout,
            self._feishu_summary,
            self._feishu_operators,
        )
        return page

    def _build_feishu_routing_page(self) -> Any:
        page, grid = self._page()
        self._feishu_routing_grid = grid
        config = self._config.notifications.feishu
        row = self._section(grid, 0, "每个项目一个群聊")
        grid.attach(self._description(
            "项目目录及其子目录的通知发送到对应群；嵌套目录优先匹配更具体的配置。"
            "开启自动管理后，新登记的本机 Orca 项目和已配置项目的新 Git worktree 会自动建群。"
            "手动绑定群时请先加入默认机器人，并赋予它邀请成员的权限。"
            "默认机器人会邀请所有已配置的 AI 机器人。"
        ), 0, row, 2, 1)
        row += 1
        self._auto_worktree_groups = self._Gtk.CheckButton(label="自动建立项目及 worktree 群并邀请全部 AI 机器人")
        self._auto_worktree_groups.set_active(config.auto_worktree_groups)
        self._auto_worktree_groups.connect("toggled", lambda _button: self._sync_feishu_sensitivity())
        grid.attach(self._auto_worktree_groups, 0, row, 2, 1)
        row += 1
        grid.attach(self._description(
            "完成推送可选跟随上级、推送或不推送。worktree 默认跟随主项目；"
            "没有上级设置时使用“飞书 / Lark”页的默认开关。待处理与报错不受影响。"
        ), 0, row, 2, 1)
        row += 1
        self._project_route_box = self._Gtk.Box(
            orientation=self._Gtk.Orientation.VERTICAL, spacing=12,
        )
        self._project_route_entries: list[tuple[Any, Any, Any, Any]] = []
        grid.attach(self._project_route_box, 0, row, 2, 1)
        row += 1
        for route in config.projects:
            self._add_project_route(route.path, route.chat_id, route.completion_notifications)
        add = self._Gtk.Button(label="添加项目群")
        add.connect("clicked", lambda _button: self._add_project_route())
        grid.attach(add, 0, row, 2, 1)
        row = self._section(grid, row + 2, "Codex 飞书回复")
        grid.attach(self._description(
            "引用 Codex 通知可回复原对话；群内保留自动 @，私聊无需 @。"
            "开启所有项目后，有项目群的使用 Codex 机器人，其他项目沿用默认通知入口。"
            "默认入口使用默认机器人的操作人白名单；项目群使用下面的 Codex 白名单。"
            "电脑与原对话需保持打开，权限审批仍在电脑处理。"
        ), 0, row, 2, 1)
        row += 1
        self._codex_reply_all = self._Gtk.CheckButton(label="允许所有本机 Codex 项目回复")
        self._codex_reply_all.set_active(config.codex_reply_all_projects)
        grid.attach(self._codex_reply_all, 0, row, 2, 1)
        row += 1
        self._codex_reply_project = self._entry(config.codex_reply_project)
        self._codex_reply_project.set_sensitive(not config.codex_reply_all_projects)
        self._codex_reply_all.connect("toggled", lambda _button: self._sync_feishu_sensitivity())
        self._codex_reply_operators = self._entry(", ".join(config.codex_reply_operator_open_ids))
        row = self._add_field(grid, row, "仅限项目（留空关闭）", self._codex_reply_project)
        row = self._add_field(grid, row, "Codex 操作人 Open ID", self._codex_reply_operators)
        row = self._section(grid, row + 1, "Claude 飞书回复")
        grid.attach(self._description(
            "支持项目群，也可单独开启默认通知入口。默认入口使用飞书页的操作人白名单。"
            "请在项目目录运行 vibe-monitor claude，"
            "确认 Claude 的 Channels 提示后，引用 Claude 通知并保留自动 @ 即可回复。"
            "原会话需保持打开；/clear 或切换对话后需重新连接。"
            "该会话有待办时，新指令不提交；请先处理待办，再重新发送。"
        ), 0, row, 2, 1)
        row += 1
        self._claude_reply_all = self._Gtk.CheckButton(label="允许已配置项目群中的 Claude 回复")
        self._claude_reply_all.set_active(config.claude_reply_all_project_groups)
        grid.attach(self._claude_reply_all, 0, row, 2, 1)
        row += 1
        self._claude_reply_project = self._entry(config.claude_reply_project)
        self._claude_reply_project.set_sensitive(not config.claude_reply_all_project_groups)
        self._claude_reply_all.connect("toggled", lambda _button: self._sync_feishu_sensitivity())
        self._claude_reply_operators = self._entry(", ".join(config.claude_reply_operator_open_ids))
        row = self._add_field(grid, row, "仅限项目（留空关闭）", self._claude_reply_project)
        row = self._add_field(grid, row, "Claude 操作人 Open ID", self._claude_reply_operators)
        self._claude_reply_default = self._Gtk.CheckButton(label="允许默认通知入口中的 Claude 回复（未分群项目）")
        self._claude_reply_default.set_active(config.claude_reply_default_enabled)
        self._claude_reply_default.connect("toggled", lambda _button: self._sync_feishu_sensitivity())
        grid.attach(self._claude_reply_default, 0, row, 2, 1)
        row += 1
        row = self._section(grid, row + 1, "各 AI 的通知机器人")
        grid.attach(self._description(
            "为项目群选择不同发送者；未填写的 AI 使用默认机器人。"
            "待处理通知进入对应项目群，选择和审批请在原 AI 客户端完成。"
            "Devin、Cursor 和 Hermes 只发送状态、完成通知与摘要；文字互动仅支持 Codex 和 Claude。"
            "Antigravity 和 DeepSeek Harness 提供状态、待处理和回合结束通知。"
        ), 0, row, 2, 1)
        row += 1
        configured = {bot.provider: bot for bot in config.bots}
        self._feishu_bot_entries: dict[str, tuple[Any, Any]] = {}
        for provider in FEISHU_BOT_PROVIDERS:
            bot = configured.get(provider)
            label = "DeepSeek Harness" if provider == "deepseek" else provider.capitalize()
            row = self._section(grid, row + 1, label)
            app_id = self._entry(bot.app_id if bot else None)
            app_id.set_placeholder_text("cli_xxx")
            secret = self._entry(bot.app_secret if bot else None, secret=True)
            self._feishu_bot_entries[provider] = (app_id, secret)
            row = self._add_field(grid, row, "App ID", app_id)
            row = self._add_field(grid, row, "App Secret", secret)
        return page

    def _add_project_route(
        self, path: str = "", chat_id: str = "", completion_notifications: bool | None = None,
    ) -> None:
        grid = self._Gtk.Grid()
        grid.set_row_spacing(6)
        grid.set_column_spacing(8)
        directory = self._entry(path)
        directory.set_placeholder_text("项目的完整目录路径")
        target = self._entry(chat_id)
        target.set_placeholder_text("oc_xxx")
        self._add_field(grid, 0, "项目目录", directory)
        self._add_field(grid, 1, "群 Chat ID", target)
        completion = self._Gtk.ComboBoxText()
        for key, label in (("inherit", "跟随上级"), ("on", "推送"), ("off", "不推送")):
            completion.append(key, label)
        completion.set_active_id(
            "inherit" if completion_notifications is None else "on" if completion_notifications else "off"
        )
        self._add_field(grid, 2, "完成推送", completion)
        remove = self._Gtk.Button(label="移除")
        entry = (grid, directory, target, completion)
        remove.connect("clicked", lambda _button: self._remove_project_route(entry))
        grid.attach(remove, 2, 0, 1, 2)
        self._project_route_entries.append(entry)
        self._project_route_box.pack_start(grid, False, False, 0)
        grid.show_all()

    def _remove_project_route(self, entry: tuple[Any, Any, Any, Any]) -> None:
        self._project_route_entries.remove(entry)
        self._project_route_box.remove(entry[0])

    def _collect_feishu_routes(
        self,
    ) -> tuple[tuple[FeishuBotConfig, ...], tuple[FeishuProjectConfig, ...]]:
        bots = tuple(
            FeishuBotConfig(provider, app_id.get_text().strip(), secret.get_text().strip())
            for provider, (app_id, secret) in self._feishu_bot_entries.items()
            if app_id.get_text().strip() or secret.get_text().strip()
        )
        projects = tuple(
            FeishuProjectConfig(
                directory.get_text().strip(), target.get_text().strip(),
                {"inherit": None, "on": True, "off": False}[completion.get_active_id()],
            )
            for _grid, directory, target, completion in self._project_route_entries
            if directory.get_text().strip() or target.get_text().strip()
        )
        return bots, projects

    def _sync_wecom_sensitivity(self) -> None:
        enabled = self._wecom_enabled.get_active()
        for widget in self._wecom_controls:
            widget.set_sensitive(enabled)

    def _sync_feishu_sensitivity(self) -> None:
        enabled = self._feishu_enabled.get_active()
        self._feishu_routing_grid.set_sensitive(enabled)
        for widget in self._feishu_controls:
            widget.set_sensitive(enabled)
        self._feishu_operators.set_sensitive(
            enabled and (self._codex_reply_all.get_active()
                         or self._claude_reply_default.get_active()
                         or self._auto_worktree_groups.get_active())
        )
        self._codex_reply_project.set_sensitive(not self._codex_reply_all.get_active())
        self._claude_reply_project.set_sensitive(not self._claude_reply_all.get_active())

    def _collect_config(self) -> AppConfig:
        bots, projects = self._collect_feishu_routes()
        return AppConfig(
            notifications=NotificationConfig(
                smart_notifications=self._notification_mode.get_active_id() == "smart",
                completion_delay_seconds=self._completion_delay.get_value(),
                desktop=DesktopNotificationConfig(
                    enabled=self._desktop_enabled.get_active(),
                    include_summary=self._desktop_summary.get_active(),
                ),
                wecom=WeComConfig(
                    enabled=self._wecom_enabled.get_active(),
                    webhook_url=self._wecom_webhook.get_text().strip() or None,
                    mention_user_ids=_parse_identifier_list(
                        self._wecom_mentions.get_text()
                    ),
                    timeout_seconds=self._wecom_timeout.get_value(),
                    include_summary=self._wecom_summary.get_active(),
                ),
                feishu=FeishuConfig(
                    enabled=self._feishu_enabled.get_active(),
                    completion_notifications=self._feishu_completion.get_active(),
                    app_id=self._feishu_app_id.get_text().strip() or None,
                    app_secret=self._feishu_app_secret.get_text().strip() or None,
                    receive_id=self._feishu_receive_id.get_text().strip() or None,
                    receive_id_type=(
                        self._feishu_receive_type.get_active_id() or "open_id"
                    ),
                    allowed_operator_open_ids=_parse_identifier_list(
                        self._feishu_operators.get_text()
                    ),
                    timeout_seconds=self._feishu_timeout.get_value(),
                    include_summary=self._feishu_summary.get_active(),
                    domain=(
                        self._feishu_domain.get_active_id()
                        or "https://open.feishu.cn"
                    ),
                    bots=bots,
                    projects=projects,
                    auto_worktree_groups=self._auto_worktree_groups.get_active(),
                    claude_reply_project=self._claude_reply_project.get_text().strip() or None,
                    claude_reply_all_project_groups=self._claude_reply_all.get_active(),
                    claude_reply_default_enabled=self._claude_reply_default.get_active(),
                    claude_reply_operator_open_ids=_parse_identifier_list(
                        self._claude_reply_operators.get_text()
                    ),
                    codex_reply_project=self._codex_reply_project.get_text().strip() or None,
                    codex_reply_all_projects=self._codex_reply_all.get_active(),
                    codex_reply_operator_open_ids=_parse_identifier_list(
                        self._codex_reply_operators.get_text()
                    ),
                ),
            )
        )

    def _on_save(self, _button: Any) -> None:
        try:
            updated = self._collect_config()
            validate_settings_config(updated, self._environment_overrides)
            destination = save_config(updated, self._path, expected=self._config)
        except ConfigValidationError as error:
            self._show_error("无法保存设置", str(error))
            return
        except Exception as error:
            detail = " ".join(str(error).split()) or error.__class__.__name__
            self._show_error("无法保存设置", detail[:240])
            return

        self._config = updated
        if self._restart_service():
            message = "设置已保存，后台服务已重新加载。"
        else:
            message = "设置已保存。当前不是 systemd 安装态，请手动重启后台服务后生效。"
        self._status_label.set_text(f"{message}\n{destination}")

    def _show_error(self, title: str, detail: str) -> None:
        dialog = self._Gtk.MessageDialog(
            transient_for=self.window,
            modal=True,
            message_type=self._Gtk.MessageType.ERROR,
            buttons=self._Gtk.ButtonsType.OK,
            text=title,
        )
        dialog.format_secondary_text(detail)
        dialog.run()
        dialog.destroy()


def build_argument_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(description="Vibe Monitor 图形设置")


def main(argv: Sequence[str] | None = None) -> int:
    build_argument_parser().parse_args([] if argv is None else argv)
    try:
        Gtk = _load_gtk()
        if not _gtk_session_is_available(Gtk):
            raise SettingsDependencyError(
                "无法打开设置：当前没有可用的图形会话。请在 Ubuntu 桌面登录后重试。"
            )
        window = SettingsWindow(Gtk=Gtk)
        window.connect_destroy(Gtk.main_quit)
        window.show()
        Gtk.main()
    except SettingsDependencyError as error:
        print(str(error), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
