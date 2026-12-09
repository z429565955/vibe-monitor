"""Show official Antigravity CLI exports in the existing menu and quota page."""

from typing import Any

from .antigravity_usage import account_root, read_accounts, status_line_problem, visibility_path
from .codex_usage import QUOTA_TIMEZONE, UsageError, prepare_directory
from .quota_preferences import read_hidden, save_hidden
from .quota_widgets import _PANEL_CSS, add_windows, is_five_hour_label, label, style


class AntigravityUsageMenu:
    def __init__(self, Gtk: Any, GLib: Any, menu: Any = None, *, before_item: Any = None):
        self.Gtk, self.GLib = Gtk, GLib
        self.menu = menu if menu is not None else Gtk.Menu()
        self._before_item = before_item
        self._items: list[Any] = []
        self._accounts = []
        self._errors: list[str] = []
        self._hidden: set[str] = set()
        self._visibility_errors: dict[str, str] = {}
        self._panel = None
        self._css = Gtk.CssProvider()
        self._css.load_from_data(_PANEL_CSS)
        self._closed = False
        self._watch_error: str | None = None
        self._watch = self._timer = self._pending = None
        self.refresh()

    def _label(self, text: str, name: str = "") -> Any:
        return label(text, self.Gtk, self._css, name)

    @staticmethod
    def _identity(account) -> str:
        local, _, domain = account.snapshot.account.partition("@")
        return f"{local[:2]}***@{domain}"

    @staticmethod
    def _summary(account) -> str:
        if account.warning():
            return "5 小时额度未知"
        quotas = []
        for window in account.snapshot.windows:
            if is_five_hour_label(window.label):
                name = window.label.removesuffix("5 小时").removesuffix(" · ")
                if name == "第三方模型":
                    name = "第三方"
                value = window.value_text.removesuffix(" 剩余")
                quotas.append(f"{name} {value}".strip())
        return "5 小时剩余：" + " / ".join(quotas) if quotas else "5 小时额度未知"

    def _lines(self, account) -> list[str]:
        warning = account.warning()
        lines = [warning] if warning else [window.line for window in account.snapshot.windows]
        if not account.snapshot.windows:
            lines.append("官方 CLI 尚未提供额度数据")
        lines.append(account.snapshot.fetched_at.astimezone(QUOTA_TIMEZONE).strftime("接收：%m-%d %H:%M:%S %Z"))
        if account.key in self._hidden:
            lines.append("已从顶栏隐藏，可在此恢复显示")
        if account.key in self._visibility_errors:
            lines.append(self._visibility_errors[account.key])
        return lines

    def _toggle_visibility(self, _button, key: str) -> None:
        try:
            save_hidden(visibility_path(key), key not in self._hidden)
        except (UsageError, OSError):
            self._visibility_errors[key] = "显示设置保存失败，请检查目录权限后重试"
            self._render()
            return
        self.refresh()

    def refresh(self) -> bool:
        if self._closed:
            return False
        try:
            self._accounts, self._errors = read_accounts()
        except (OSError, UsageError):
            self._accounts = []
            self._errors = ["Antigravity 额度目录无法读取，请检查目录权限"]
        self._hidden.clear()
        self._visibility_errors.clear()
        for account in self._accounts:
            try:
                if read_hidden(visibility_path(account.key)):
                    self._hidden.add(account.key)
            except (UsageError, OSError):
                self._hidden.add(account.key)
                self._visibility_errors[account.key] = "显示设置异常，暂不在顶栏显示；可点击恢复显示重试"
        self._render()
        return True

    def _render(self) -> None:
        Gtk = self.Gtk
        for item in self._items:
            self.menu.remove(item)
            item.destroy()
        self._items = []
        for error in self._errors + ([self._watch_error] if self._watch_error else []):
            self._items.append(Gtk.MenuItem(label=error))
        if self._visibility_errors:
            self._items.append(Gtk.MenuItem(label="Antigravity 显示设置异常，请在额度管理中检查"))
        for account in self._accounts:
            if account.key in self._hidden:
                continue
            snapshot = account.snapshot
            if self._items:
                self._items.append(Gtk.SeparatorMenuItem())
            item = Gtk.MenuItem(label=f"Antigravity · {snapshot.plan or '套餐未知'} · {self._summary(account)}")
            details = Gtk.Menu()
            details.append(Gtk.MenuItem(label=f"账户：{self._identity(account)}"))
            for line in self._lines(account):
                details.append(Gtk.MenuItem(label=line))
            hide = Gtk.MenuItem(label="从顶栏隐藏")
            hide.connect("activate", self._toggle_visibility, account.key)
            details.append(hide)
            item.set_submenu(details)
            self._items.append(item)
        if self._items:
            self._items.append(Gtk.SeparatorMenuItem())
        children = self.menu.get_children()
        position = children.index(self._before_item) if self._before_item in children else len(children)
        for index, item in enumerate(self._items):
            self.menu.insert(item, position + index)
            item.show_all()
        self._render_panel()

    def build_account_panel(self) -> Any:
        panel = self.Gtk.Box(orientation=self.Gtk.Orientation.VERTICAL, spacing=12)
        self._panel = panel

        def destroyed(*_args):
            if self._panel is panel:
                self._panel = None

        panel.connect("destroy", destroyed)
        self._render_panel()
        return panel

    def _render_panel(self) -> None:
        if self._panel is None:
            return
        Gtk, panel = self.Gtk, self._panel
        for child in panel.get_children():
            child.destroy()
        for error in self._errors + ([self._watch_error] if self._watch_error else []):
            panel.pack_start(self._label(error), False, False, 0)
        if not self._accounts and not self._errors:
            message = status_line_problem() or "尚未收到 Antigravity 账户额度。重启 agy 并登录官方账户后会自动显示。"
            panel.pack_start(self._label(message), False, False, 8)
        for account in self._accounts:
            snapshot = account.snapshot
            card = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8), self._css, "quota-card", Gtk)
            panel.pack_start(card, False, False, 0)
            header = Gtk.Box(spacing=10)
            header.pack_start(self._label(self._identity(account), "quota-title"), True, True, 0)
            header.pack_end(self._label(snapshot.plan or "套餐未知", "quota-plan"), False, False, 0)
            card.pack_start(header, False, False, 0)
            button = Gtk.Button(label="恢复显示" if account.key in self._hidden else "从顶栏隐藏")
            button.connect("clicked", self._toggle_visibility, account.key)
            actions = Gtk.Box(spacing=8)
            actions.pack_start(button, False, False, 0)
            card.pack_start(actions, False, False, 0)
            windows = snapshot.windows if not account.warning() else ()
            add_windows(card, windows, Gtk, self._css)
            quota_lines = {window.line for window in windows}
            for line in self._lines(account):
                if line not in quota_lines:
                    card.pack_start(self._label(line, "quota-caption"), False, False, 0)
        panel.show_all()

    def start(self) -> None:
        from gi.repository import Gio
        try:
            prepare_directory(account_root())
            self._watch = Gio.File.new_for_path(str(account_root())).monitor_directory(Gio.FileMonitorFlags.NONE, None)
            self._watch.connect("changed", self._changed)
        except (OSError, UsageError, self.GLib.Error):
            self._watch_error = "无法监听 Antigravity 额度更新，可使用立即刷新重试读取"
            self._render()
        # Only checks local timestamps for expiry; never starts a CLI or API call.
        self._timer = self.GLib.timeout_add_seconds(60, self.refresh)

    def _changed(self, _watch, file, other_file, _event) -> None:
        names = [item.get_basename() for item in (file, other_file) if item is not None]
        relevant = any(name and name.startswith(("account-", "hidden-")) and name.endswith(".json") for name in names)
        if relevant and self._pending is None and not self._closed:
            self._pending = self.GLib.timeout_add(250, self._changed_refresh)

    def _changed_refresh(self) -> bool:
        self._pending = None
        self.refresh()
        return False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._watch is not None:
            self._watch.cancel()
        for source in (self._pending, self._timer):
            if source is not None:
                self.GLib.source_remove(source)
