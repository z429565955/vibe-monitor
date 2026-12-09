"""Show official Antigravity CLI exports in the existing menu and quota page."""

from typing import Any

from .antigravity_usage import (
    account_root, read_account_order, read_accounts, read_display_preferences,
    save_account_order, save_display_preferences,
    status_line_problem, visibility_path,
)
from .codex_usage import QUOTA_TIMEZONE, UsageError, prepare_directory
from .quota_preferences import read_hidden, save_hidden
from .quota_widgets import _PANEL_CSS, add_windows, label, style


class AntigravityUsageMenu:
    def __init__(self, Gtk: Any, GLib: Any, menu: Any = None, *, before_item: Any = None):
        self.Gtk, self.GLib = Gtk, GLib
        self.menu = menu if menu is not None else Gtk.Menu()
        self._before_item = before_item
        self._items: list[Any] = []
        self._accounts = []
        self._errors: list[str] = []
        self._order_error: str | None = None
        self._hidden: set[str] = set()
        self._visibility_errors: dict[str, str] = {}
        self._display: dict[str, tuple[str, str]] = {}
        self._display_errors: dict[str, str] = {}
        self._edit_dialog = None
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

    def _plan_label(self, account) -> str:
        plan = (account.snapshot.plan or "套餐未知").removeprefix("Google AI ")
        tier = self._display.get(account.key, ("", ""))[1]
        if plan == "Ultra" and tier:
            return f"Ultra {tier}（{'$100' if tier == '5x' else '$200'}）"
        return plan

    def _title(self, account) -> str:
        name = self._display.get(account.key, ("", ""))[0]
        plan = self._plan_label(account)
        return f"{name} · {plan}" if name else f"Gemini {plan}"

    @staticmethod
    def _summary(account) -> str:
        windows = {} if account.warning() else {window.label: window for window in account.snapshot.windows}
        quotas = []
        for name, period in (("Gemini · 5 小时", "5小时"), ("Gemini · 每周", "1周")):
            window = windows.get(name)
            value = window.value_text.removesuffix(" 剩余") if window else "未知"
            if value == "额度未知":
                value = "未知"
            quotas.append(f"{period} {value}")
        return " · ".join(quotas)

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
        if account.key in self._display_errors:
            lines.append(self._display_errors[account.key])
        if (account.snapshot.plan or "").removeprefix("Google AI ") == "Ultra":
            tier = self._display.get(account.key, ("", ""))[1]
            lines.append(f"档位为本机手动标注：{self._plan_label(account)}" if tier
                         else "Ultra 档位未标注，可在“名称与档位”中选择。")
        return lines

    def _edit_account(self, _button, key: str) -> None:
        if self._edit_dialog is not None:
            self._edit_dialog.present()
            return
        account = next((account for account in self._accounts if account.key == key), None)
        if account is None:
            return
        Gtk = self.Gtk
        name, tier = self._display.get(key, ("", ""))
        dialog = Gtk.Dialog(title="账户名称与档位")
        dialog.set_default_size(460, 260)
        dialog.add_button("取消", Gtk.ResponseType.CANCEL)
        save = dialog.add_button("保存", Gtk.ResponseType.OK)
        save.get_style_context().add_class("suggested-action")
        dialog.set_default_response(Gtk.ResponseType.OK)
        content = dialog.get_content_area()
        content.set_border_width(18)
        content.set_spacing(12)
        content.add(Gtk.Label(label=f"账户：{self._identity(account)}", xalign=0))
        content.add(Gtk.Label(label="账户名称（最多 32 个字符，留空恢复默认）", xalign=0))
        entry = Gtk.Entry()
        entry.set_text(name)
        entry.set_placeholder_text("例如：主力、工作、备用")
        entry.set_max_length(32)
        entry.set_activates_default(True)
        content.add(entry)
        tier_choice = None
        if (account.snapshot.plan or "").removeprefix("Google AI ") == "Ultra":
            content.add(Gtk.Label(label="Ultra 档位（手动标注）", xalign=0))
            tier_choice = Gtk.ComboBoxText()
            for value, text in (("", "未标注"), ("5x", "Ultra 5x（$100 档）"), ("20x", "Ultra 20x（$200 档）")):
                tier_choice.append(value, text)
            tier_choice.set_active_id(tier)
            content.add(tier_choice)
            note = Gtk.Label(label="官方额度数据未区分这两档，请按你的订阅选择。", xalign=0)
            note.set_line_wrap(True)
            content.add(note)
        content.add(Gtk.Label(label="仅修改本机显示，保存后同步顶栏和额度管理。", xalign=0))
        error_label = Gtk.Label(xalign=0)
        error_label.set_line_wrap(True)
        content.add(error_label)
        self._edit_dialog = dialog

        def respond(_dialog, response):
            if response == Gtk.ResponseType.OK:
                selected_tier = tier_choice.get_active_id() if tier_choice is not None else tier
                try:
                    self._display[key] = save_display_preferences(key, entry.get_text(), selected_tier)
                except UsageError as error:
                    error_label.set_text(str(error))
                    return
                except (OSError, UnicodeError):
                    error_label.set_text("显示设置保存失败，请检查目录权限后重试")
                    return
                self._display_errors.pop(key, None)
                self._render()
            dialog.destroy()

        def closed(*_args):
            self._edit_dialog = None

        dialog.connect("response", respond)
        dialog.connect("destroy", closed)
        dialog.show_all()
        entry.grab_focus()

    def _toggle_visibility(self, _button, key: str) -> None:
        try:
            save_hidden(visibility_path(key), key not in self._hidden)
        except (UsageError, OSError):
            self._visibility_errors[key] = "显示设置保存失败，请检查目录权限后重试"
            self._render()
            return
        self.refresh()

    def _move(self, _button, key: str, step: int) -> None:
        if self._closed or self._edit_dialog is not None or step not in (-1, 1):
            return
        self.refresh()
        order = [account.key for account in self._accounts]
        if self._errors or self._order_error or key not in order:
            return
        index = order.index(key)
        target = index + step
        if not 0 <= target < len(order):
            return
        order[index], order[target] = order[target], order[index]
        try:
            save_account_order(order)
        except UsageError as error:
            self._order_error = str(error)
        except OSError:
            self._order_error = "账户排序保存失败，请检查目录权限后重试"
        else:
            self._accounts[index], self._accounts[target] = self._accounts[target], self._accounts[index]
        self._render()

    def refresh(self) -> bool:
        if self._closed:
            return False
        order = [account.key for account in self._accounts]
        try:
            self._accounts, self._errors = read_accounts()
        except (OSError, UsageError):
            self._accounts = []
            self._errors = ["Antigravity 额度目录无法读取，请检查目录权限"]
        try:
            order = read_account_order()
            self._order_error = None
        except UsageError as error:
            self._order_error = str(error)
        except OSError:
            self._order_error = "账户排序读取失败，请检查目录权限后重试"
        positions = {key: index for index, key in enumerate(order)}
        self._accounts.sort(key=lambda account: positions.get(account.key, len(positions)))
        self._hidden.clear()
        self._visibility_errors.clear()
        keys = {account.key for account in self._accounts}
        self._display = {key: value for key, value in self._display.items() if key in keys}
        self._display_errors.clear()
        for account in self._accounts:
            try:
                self._display[account.key] = read_display_preferences(account.key)
            except (UsageError, OSError):
                self._display_errors[account.key] = "名称或档位读取失败，请在“名称与档位”中重新保存"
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
        if self._order_error:
            self._items.append(Gtk.MenuItem(label=self._order_error))
        if self._visibility_errors:
            self._items.append(Gtk.MenuItem(label="Antigravity 显示设置异常，请在额度管理中检查"))
        for account in self._accounts:
            if account.key in self._hidden:
                continue
            snapshot = account.snapshot
            if self._items:
                self._items.append(Gtk.SeparatorMenuItem())
            item = Gtk.MenuItem(label=f"{self._title(account)} · {self._summary(account)}")
            details = Gtk.Menu()
            details.append(Gtk.MenuItem(label=f"账户：{self._identity(account)}"))
            details.append(Gtk.MenuItem(label=f"官方套餐：{snapshot.plan or '套餐未知'}"))
            for line in self._lines(account):
                details.append(Gtk.MenuItem(label=line))
            edit = Gtk.MenuItem(label="名称与档位…")
            edit.connect("activate", self._edit_account, account.key)
            details.append(edit)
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
        if self._order_error:
            panel.pack_start(self._label(self._order_error), False, False, 0)
        if not self._accounts and not self._errors:
            message = status_line_problem() or "尚未收到 Antigravity 账户额度。重启 agy 并登录官方账户后会自动显示。"
            panel.pack_start(self._label(message), False, False, 8)
        for index, account in enumerate(self._accounts):
            snapshot = account.snapshot
            card = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8), self._css, "quota-card", Gtk)
            panel.pack_start(card, False, False, 0)
            header = Gtk.Box(spacing=10)
            name = self._display.get(account.key, ("", ""))[0]
            title = self._label(name or self._identity(account), "quota-title")
            title.set_max_width_chars(20)
            header.pack_start(title, True, True, 0)
            header.pack_start(self._label(self._plan_label(account), "quota-plan"), False, False, 0)
            for step, text in ((-1, "↑ 上移"), (1, "↓ 下移")):
                move = Gtk.Button(label=text)
                move.set_sensitive(0 <= index + step < len(self._accounts))
                move.connect("clicked", self._move, account.key, step)
                header.pack_start(move, False, False, 0)
            card.pack_start(header, False, False, 0)
            if name:
                card.pack_start(self._label(self._identity(account), "quota-caption"), False, False, 0)
            button = Gtk.Button(label="恢复显示" if account.key in self._hidden else "从顶栏隐藏")
            button.connect("clicked", self._toggle_visibility, account.key)
            actions = Gtk.Box(spacing=8)
            edit = Gtk.Button(label="名称与档位…")
            edit.connect("clicked", self._edit_account, account.key)
            actions.pack_start(edit, False, False, 0)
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
        relevant = any(name and name.startswith(("account-", "hidden-", "display-")) and name.endswith(".json") for name in names)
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
        if self._edit_dialog is not None:
            self._edit_dialog.destroy()
        if self._watch is not None:
            self._watch.cancel()
        for source in (self._pending, self._timer):
            if source is not None:
                self.GLib.source_remove(source)
