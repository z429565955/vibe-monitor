"""Show official Antigravity CLI exports in the existing menu and quota page."""

from datetime import datetime
import threading
from typing import Any

from .antigravity_usage import (
    account_root, has_removed_accounts, read_account_order, read_accounts, read_display_preferences,
    refresh_current_account, remove_account, save_account_order, save_display_preferences,
    status_line_problem, visibility_path,
)
from .codex_usage import QUOTA_TIMEZONE, UsageError, prepare_directory
from .quota_preferences import read_hidden, save_hidden
from .quota_widgets import _PANEL_CSS, account_actions, add_windows, label, style


class AntigravityUsageMenu:
    def __init__(self, Gtk: Any, GLib: Any, menu: Any = None, *, before_item: Any = None,
                 extension_version: int = 0):
        self.Gtk, self.GLib = Gtk, GLib
        self._legacy_layout = 0 < extension_version < 4
        self._single_bar = 0 < extension_version < 6
        self.menu = menu if menu is not None else Gtk.Menu()
        self._before_item = before_item
        self._items: list[Any] = []
        self._accounts = []
        self._errors: list[str] = []
        self._order_error: str | None = None
        self._hidden: set[str] = set()
        self._expanded: set[str] = set()
        self._visibility_errors: dict[str, str] = {}
        self._display: dict[str, tuple[str, str]] = {}
        self._display_errors: dict[str, str] = {}
        self._edit_dialog = None
        self._refreshing = False
        self._refresh_error: str | None = None
        self._last_refresh: tuple[str, str] | None = None
        self._controls = None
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
            return f"Ultra {tier}"
        return plan

    def _title(self, account) -> str:
        name = self._display.get(account.key, ("", ""))[0]
        plan = self._plan_label(account)
        return f"{name} · {plan}" if name else f"Gemini {plan}"

    def _menu_label(self, account) -> str:
        windows = {} if account.warning(self._now) else {window.label: window for window in account.snapshot.windows}
        title = self._title(account)
        if self._single_bar:
            return f"{title} · {self._single_bar_summary(windows)}"
        lines = [title]
        for period, name in (("5h", "Gemini · 5 小时"), ("每周", "Gemini · 每周")):
            window = windows.get(name)
            progress = window.progress(self._now) if window else None
            if progress is None:
                lines.append(f"{period} {window.value_text if window else '额度未知'}")
            else:
                lines.append(f"{period} 预计 {progress.expected_text} · 已用 {progress.used:g}% · 余 {progress.remaining:g}%")
        return "\n".join(lines)

    def _single_bar_summary(self, windows) -> str:
        # The running Shell may still use a renderer with just one bar per account.
        primary = windows.get("Gemini · 5 小时")
        weekly = windows.get("Gemini · 每周")
        if primary and (progress := primary.progress(self._now)):
            week = weekly.value_text.removesuffix(" 剩余") if weekly else "未知"
            return f"5h {progress.summary(compact=True, legacy_layout=self._legacy_layout, week=week)}"
        if weekly and (progress := weekly.progress(self._now)):
            return f"每周 {progress.summary(compact=True, legacy_layout=self._legacy_layout)}"
        quotas = []
        for name, period in (("Gemini · 5 小时", "5小时"), ("Gemini · 每周", "1周")):
            window = windows.get(name)
            value = window.value_text.removesuffix(" 剩余") if window else "未知"
            if value == "额度未知":
                value = "未知"
            quotas.append(f"{period} {value}")
        return " · ".join(quotas)

    def _lines(self, account, *, in_settings: bool = False) -> list[str]:
        warning = account.warning(self._now)
        lines = [warning] if warning else []
        if not warning and not in_settings:
            for window in account.snapshot.windows:
                lines.extend(window.detail_lines(self._now, legacy_layout=self._legacy_layout))
        if not account.snapshot.windows:
            lines.append("官方 CLI 尚未提供额度数据")
        lines.append(account.snapshot.fetched_at.astimezone(QUOTA_TIMEZONE).strftime("接收：%m-%d %H:%M:%S %Z"))
        if not in_settings:
            return lines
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
            for value, text in (("", "未标注"), ("5x", "Ultra 5x"), ("20x", "Ultra 20x")):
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

    def _remove(self, _button, key: str) -> None:
        if self._edit_dialog is not None:
            self._edit_dialog.present()
            return
        account = next((item for item in self._accounts if item.key == key), None)
        if self._closed or account is None:
            return
        Gtk = self.Gtk
        dialog = Gtk.Dialog(title="从列表移除", modal=True)
        dialog.add_button("取消", Gtk.ResponseType.CANCEL)
        confirm = dialog.add_button("移除", Gtk.ResponseType.OK)
        confirm.get_style_context().add_class("destructive-action")
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        content = dialog.get_content_area()
        content.set_border_width(18)
        content.set_spacing(12)
        content.add(Gtk.Label(label=f"从 Vibe Monitor 移除「{self._title(account)}」？\n{self._identity(account)}\n\n"
                              "将清除本地额度、名称、档位和显示偏好，不影响 Google 账户或 agy 登录。\n"
                              "以后不会自动加回。可在额度管理中重新添加 agy 当前登录的账户。", xalign=0))
        error_label = Gtk.Label(xalign=0)
        error_label.set_line_wrap(True)
        content.add(error_label)
        self._edit_dialog = dialog

        def respond(_dialog, response):
            if response == Gtk.ResponseType.OK:
                try:
                    remove_account(key)
                except UsageError as error:
                    error_label.set_text(str(error))
                    return
                except OSError:
                    error_label.set_text("移除未完成，请检查目录权限后重试")
                    return
                if self._last_refresh and self._last_refresh[0] == key:
                    self._last_refresh = None
                self.refresh()
            dialog.destroy()

        def closed(*_args):
            self._edit_dialog = None

        dialog.connect("response", respond)
        dialog.connect("destroy", closed)
        dialog.show_all()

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

    def refresh_now(self, *, restore: bool = False) -> None:
        """Only explicit user actions may start an agy query."""
        if self._closed or self._refreshing:
            return
        self._refreshing = True
        self._refresh_error = self._last_refresh = None
        self._render()

        def worker():
            key, error = None, None
            try:
                key = refresh_current_account(restore=restore)
            except UsageError as exc:
                error = str(exc)
            except (OSError, ValueError):
                error = "无法更新额度，请检查 agy 安装和目录权限"
            self.GLib.idle_add(self._finished, key, error)

        threading.Thread(target=worker, name="antigravity-usage", daemon=True).start()

    def _finished(self, key: str | None, error: str | None) -> bool:
        if self._closed:
            return False
        self._refreshing = False
        self._refresh_error = error
        if key:
            self._last_refresh = (key, datetime.now(QUOTA_TIMEZONE).strftime("%H:%M:%S %Z"))
        self.refresh()
        return False

    def refresh(self) -> bool:
        """Reload local data for file events, expiry checks and preference edits."""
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
        self._expanded.intersection_update(keys)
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
        self._now = datetime.now(QUOTA_TIMEZONE)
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
            if self._items:
                self._items.append(Gtk.SeparatorMenuItem())
            item = Gtk.MenuItem(label=self._menu_label(account))
            details = Gtk.Menu()
            for line in self._lines(account):
                details.append(Gtk.MenuItem(label=line))
            if self._refreshing or self._refresh_error:
                details.append(Gtk.MenuItem(label=self._refresh_error or "正在查询 agy 当前账户…"))
            item.set_submenu(details)
            self._items.append(item)
        if self._items:
            self._items.append(Gtk.SeparatorMenuItem())
        children = self.menu.get_children()
        position = children.index(self._before_item) if self._before_item in children else len(children)
        for index, item in enumerate(self._items):
            self.menu.insert(item, position + index)
            item.show_all()
        self._sync_controls()
        self._render_panel()

    def build_management_controls(self) -> Any:
        controls = self.Gtk.Box(spacing=8)
        refresh = self.Gtk.Button(label="刷新当前账户")
        refresh.connect("clicked", lambda _button: self.refresh_now())
        restore = self.Gtk.Button(label="重新添加当前账户")
        restore.connect("clicked", lambda _button: self.refresh_now(restore=True))
        restore.show_all()
        restore.set_no_show_all(True)
        note = self._label("", "quota-caption")
        controls.pack_start(refresh, False, False, 0)
        controls.pack_start(restore, False, False, 0)
        controls.pack_start(note, True, True, 0)
        self._controls = (refresh, restore, note)
        self._sync_controls()

        def closed(*_args):
            self._controls = None

        controls.connect("destroy", closed)
        return controls

    def _sync_controls(self) -> None:
        if self._controls is None:
            return
        refresh, restore, note = self._controls
        refresh.set_sensitive(not self._refreshing)
        restore.set_sensitive(not self._refreshing)
        restore.set_visible(has_removed_accounts())
        message = "正在查询 agy 当前账户…" if self._refreshing else self._refresh_error
        if self._last_refresh:
            key, time = self._last_refresh
            account = next((item for item in self._accounts if item.key == key), None)
            if account:
                name = self._display.get(key, ("", ""))[0] or self._identity(account)
                message = f"已更新 {name} · {time}"
        note.set_text(message or "")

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
            message = ("已移除的账户不会自动显示。如需恢复，请先在 agy 登录，再点“重新添加当前账户”。"
                       if has_removed_accounts() else status_line_problem() or "登录 agy 后可刷新当前账户的额度。")
            panel.pack_start(self._label(message), False, False, 8)
        for index, account in enumerate(self._accounts):
            snapshot = account.snapshot
            card = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8), self._css, "quota-card", Gtk)
            panel.pack_start(card, False, False, 0)
            header = Gtk.Box(spacing=10)
            name = self._display.get(account.key, ("", ""))[0]
            title = self._label(name or self._identity(account), "quota-title")
            title.set_max_width_chars(16)
            header.pack_start(title, False, False, 0)
            plan = self._label(self._plan_label(account), "quota-plan")
            plan.set_valign(Gtk.Align.CENTER)
            plan.set_halign(Gtk.Align.START)
            header.pack_start(plan, True, True, 0)
            for step, text in ((-1, "↑ 上移"), (1, "↓ 下移")):
                move = Gtk.Button(label=text)
                move.set_no_show_all(len(self._accounts) == 1)
                move.set_sensitive(0 <= index + step < len(self._accounts))
                move.connect("clicked", self._move, account.key, step)
                header.pack_start(move, False, False, 0)
            card.pack_start(header, False, False, 0)
            if name:
                card.pack_start(self._label(self._identity(account), "quota-caption"), False, False, 0)
            button = Gtk.Button(label="恢复显示" if account.key in self._hidden else "从顶栏隐藏")
            button.connect("clicked", self._toggle_visibility, account.key)
            actions = account_actions(header, Gtk, self._css, self._expanded, account.key)
            edit = Gtk.Button(label="名称与档位…")
            edit.connect("clicked", self._edit_account, account.key)
            actions.pack_start(edit, False, False, 0)
            actions.pack_start(button, False, False, 0)
            remove = Gtk.Button(label="从列表移除…")
            remove.connect("clicked", self._remove, account.key)
            actions.pack_end(remove, False, False, 0)
            card.pack_start(actions, False, False, 0)
            windows = snapshot.windows if not account.warning(self._now) else ()
            add_windows(card, windows, Gtk, self._css, self._now)
            for line in self._lines(account, in_settings=True):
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
