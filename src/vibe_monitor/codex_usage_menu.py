"""GTK menu for independently authorized Codex accounts."""

from __future__ import annotations

from datetime import datetime
import threading
from typing import Any

from .codex_usage import (
    CODEX_PRO_PLANS, QUOTA_TIMEZONE, UsageError, UsageSnapshot, UsageWindow, login_slot,
    read_slot, read_slot_name, read_slot_order, remove_slot, save_slot_name, save_slot_order,
    saved_slots, slot_directory,
)


from .quota_widgets import _PANEL_CSS, account_actions, add_windows, is_five_hour_label
from .quota_preferences import read_hidden, save_hidden


def _detail_windows(snapshot: UsageSnapshot) -> tuple[UsageWindow, ...]:
    # Pro's included allowance is weekly. A separately named model can
    # still have its own five-hour limit, which belongs in the details.
    if snapshot.plan in CODEX_PRO_PLANS:
        return tuple(window for window in snapshot.windows if window.label != "5 小时")
    return snapshot.windows


class CodexUsageMenu:
    def __init__(self, Gtk: Any, GLib: Any, menu: Any = None, *, legacy_layout: bool = False):
        self.Gtk, self.GLib = Gtk, GLib
        self._legacy_layout = legacy_layout
        self.menu = menu if menu is not None else Gtk.Menu()
        self._position = len(self.menu.get_children())
        self._items: list[Any] = []
        self._management_controls: tuple[Any, Any] | None = None
        self._account_panel: Any = None
        self._panel_css: Any = None
        self._snapshots: dict[int, UsageSnapshot] = {}
        self._errors: dict[int, str] = {}
        self._busy: dict[int, threading.Event] = {}
        self._dialog: Any = None
        self._dialog_slot: int | None = None
        self._logging_in: int | None = None
        self._names: dict[int, str] = {}
        self._name_errors: dict[int, str] = {}
        self._hidden: set[int] = set()
        self._expanded: set[int] = set()
        self._visibility_errors: dict[int, str] = {}
        self._slots: list[int] = []
        self._accounts_error: str | None = None
        self._order_error: str | None = None
        self._rename_dialog: Any = None
        self._delete_dialog: Any = None
        self._closed = False
        self._timer: int | None = None
        self._progress_timer: int | None = None
        self._sync_slots()
        self._render()

    def _sync_slots(self) -> None:
        try:
            slots = set(saved_slots())
        except (UsageError, OSError):
            self._accounts_error = "账户列表读取失败，请检查目录权限"
            return
        self._accounts_error = None
        slots.update(self._busy)
        try:
            order = read_slot_order()
            self._order_error = None
        except UsageError as exc:
            self._order_error = str(exc)
            order = self._slots
        except OSError:
            self._order_error = "账户排序读取失败，请检查目录权限后重试"
            order = self._slots
        self._slots = [slot for slot in order if slot in slots]
        self._slots.extend(sorted(slots.difference(self._slots)))
        for slot in list(self._snapshots):
            if slot not in slots:
                self._snapshots.pop(slot)
        for slot in self._slots:
            self._load_name(slot)
            try:
                hidden = read_hidden(slot_directory(slot) / "display-hidden.json")
                self._hidden.discard(slot)
                if hidden:
                    self._hidden.add(slot)
                self._visibility_errors.pop(slot, None)
            except (UsageError, OSError):
                self._hidden.add(slot)
                self._visibility_errors[slot] = "显示设置读取失败，暂不在顶栏显示；可点击恢复显示重试"
        self._hidden.intersection_update(slots)
        self._visibility_errors = {slot: error for slot, error in self._visibility_errors.items() if slot in slots}

    def _toggle_visibility(self, _button: Any, slot: int) -> None:
        try:
            hidden = slot not in self._hidden
            save_hidden(slot_directory(slot) / "display-hidden.json", hidden)
            self._visibility_errors.pop(slot, None)
            if hidden:
                self._hidden.add(slot)
            else:
                self._hidden.discard(slot)
        except (UsageError, OSError):
            self._visibility_errors[slot] = "显示设置保存失败，请检查目录权限后重试"
        self._render()

    def _load_name(self, slot: int) -> None:
        try:
            self._names[slot] = read_slot_name(slot)
            self._name_errors.pop(slot, None)
        except (UsageError, OSError, UnicodeError):
            self._name_errors[slot] = "名称读取失败，请重新命名或检查目录权限"

    def _add_account(self, *_args: object) -> None:
        if self._dialog is not None or self._logging_in is not None or self._delete_dialog is not None:
            return
        self._sync_slots()
        if self._accounts_error or self._order_error:
            self._render()
            return
        # Forget deleted slots before reusing their IDs; new logins go last.
        if self._slots and not self._save_order(self._slots):
            self._render()
            return
        slot = 1
        while (slot in self._slots or slot_directory(slot).is_symlink()
               or (slot_directory(slot).exists() and not slot_directory(slot).is_dir())):
            slot += 1
        self._slots.append(slot)
        self._load_name(slot)
        self._login(None, slot)

    def _save_order(self, slots: list[int]) -> bool:
        try:
            save_slot_order(slots)
        except UsageError as exc:
            self._order_error = str(exc)
            return False
        except OSError:
            self._order_error = "账户排序保存失败，请检查目录权限后重试"
            return False
        self._order_error = None
        return True

    def _move(self, _button: Any, slot: int, step: int) -> None:
        if self._dialog is not None or self._logging_in is not None or self._delete_dialog is not None:
            return
        self._sync_slots()
        if not self._accounts_error and not self._order_error and slot in self._slots:
            index = self._slots.index(slot)
            target = index + step
            if 0 <= target < len(self._slots):
                order = self._slots.copy()
                order[index], order[target] = order[target], order[index]
                if self._save_order(order):
                    self._slots = order
        self._render()

    def _name(self, slot: int) -> str:
        return self._names.get(slot) or f"账户 {slot}"

    def _slot_lines(self, slot: int, *, in_settings: bool = False) -> tuple[str, ...]:
        snapshot = self._snapshots.get(slot)
        identities = [s.account_id for s in self._snapshots.values() if s.account_id]
        lines = []
        if in_settings:
            if slot in self._hidden:
                lines.append("已从顶栏隐藏，可在此恢复显示")
            if slot in self._visibility_errors:
                lines.append(self._visibility_errors[slot])
            if slot in self._name_errors:
                lines.append(self._name_errors[slot])
        if slot in self._busy:
            lines.append("正在查询或等待登录…")
        elif slot in self._errors:
            lines.append(self._errors[slot])
            if snapshot:
                lines.append(snapshot.fetched_at.astimezone(QUOTA_TIMEZONE).strftime(
                    "上次成功：%m-%d %H:%M %Z（当前额度未知）"))
        elif snapshot:
            if snapshot.account_id and identities.count(snapshot.account_id) > 1:
                lines.append("注意：与另一个位置登录了相同账户")
            window_lines = {window.line for window in snapshot.windows}
            pro = snapshot.plan in CODEX_PRO_PLANS
            lines.extend(line for line in snapshot.lines if line not in window_lines
                         and not (pro and line.startswith("5 小时：")))
            allowed = "官方当前不允许使用套餐内额度" not in snapshot.lines
            if (allowed and pro and not any(w.label == "每周" for w in snapshot.windows)
                    and not any(line.startswith("每周：") for line in snapshot.lines)):
                lines.append("每周额度未知")
            if allowed and not in_settings:
                for window in _detail_windows(snapshot):
                    lines.extend(window.detail_lines(self._now, legacy_layout=self._legacy_layout))
            lines.append(snapshot.fetched_at.astimezone(QUOTA_TIMEZONE).strftime("更新：%m-%d %H:%M:%S %Z"))
        else:
            lines.append("未登录")
        return tuple(lines)

    def _summary(self, slot: int) -> str:
        if slot in self._busy:
            return "登录中…" if self._logging_in == slot else "更新中…"
        if slot in self._errors:
            return "额度未知"
        snapshot = self._snapshots.get(slot)
        if snapshot is None:
            return "等待更新…"
        if "官方当前不允许使用套餐内额度" in snapshot.lines:
            return "套餐额度当前不可用"
        quotas = []
        pro = snapshot.plan in CODEX_PRO_PLANS
        if pro:
            primary = [w for w in snapshot.windows if w.label == "每周"]
        else:
            primary = [w for w in snapshot.windows if is_five_hour_label(w.label)] or snapshot.windows
        for window in primary:
            period = window.label.replace("5 小时", "5h") if is_five_hour_label(window.label) else window.label
            progress = window.progress(self._now)
            value = progress.summary(compact=True, legacy_layout=self._legacy_layout) if progress else window.value_text
            quotas.append(f"{period} {value}")
        if not snapshot.windows:
            available = [line for line in snapshot.lines if "：剩余" in line]
            if pro:
                available = [line for line in available if line.startswith("每周：")]
            else:
                available = [line for line in available if is_five_hour_label(line.split("：", 1)[0])] or available
            for line in available:
                quota, separator, _reset = line.rpartition(" · ")
                quota = quota if separator else line
                quotas.append(quota.replace("：剩余额度未知", "额度未知")
                              .replace("：剩余 ", "剩余 "))
        summary = " / ".join(quotas) or ("每周额度未知" if pro else "额度未知")
        if snapshot.account_id and sum(
            other.account_id == snapshot.account_id for other in self._snapshots.values()
        ) > 1:
            summary += " · 重复登录"
        return summary

    def _render(self) -> None:
        self._now = datetime.now(QUOTA_TIMEZONE)
        Gtk = self.Gtk
        for item in self._items:
            self.menu.remove(item)
            item.destroy()
        self._items = []
        for message in (self._accounts_error, self._order_error,
                        "部分账户显示设置异常，请在额度管理中检查" if self._visibility_errors else None):
            if message:
                error = Gtk.MenuItem(label=message)
                error.set_sensitive(False)
                self._items.append(error)
        for slot in self._slots:
            if slot in self._hidden:
                continue
            snapshot = self._snapshots.get(slot)
            plan = snapshot.plan_label if snapshot else "套餐未知"
            item = Gtk.MenuItem(label=f"{self._name(slot)} · {plan} · {self._summary(slot)}")
            details = Gtk.Menu()
            for line in self._slot_lines(slot):
                # Disabled dbusmenu items are dimmed by GNOME, even if GTK CSS
                # styles them. Information must retain normal menu contrast.
                details.append(Gtk.MenuItem(label=line))
            item.set_submenu(details)
            self._items.append(item)
        if self._items:
            self._items.append(Gtk.SeparatorMenuItem())
        for index, item in enumerate(self._items):
            self.menu.insert(item, self._position + index)
            item.show_all()
        self._sync_management_controls()
        self._render_account_panel()

    def build_account_panel(self) -> Any:
        """A live view of the same snapshots used by the top-bar menu."""
        panel = self.Gtk.Box(orientation=self.Gtk.Orientation.VERTICAL, spacing=12)
        panel.set_hexpand(True)
        self._account_panel = panel
        if self._panel_css is None:
            self._panel_css = self.Gtk.CssProvider()
            self._panel_css.load_from_data(_PANEL_CSS)

        def closed(*_args: object) -> None:
            if self._account_panel is panel:
                self._account_panel = None

        panel.connect("destroy", closed)
        self._render_account_panel()
        return panel

    def _style(self, widget: Any, name: str) -> Any:
        context = widget.get_style_context()
        context.add_class(name)
        context.add_provider(self._panel_css, self.Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        return widget

    def _panel_label(self, text: str, style: str = "") -> Any:
        label = self.Gtk.Label(label=text, xalign=0)
        label.set_line_wrap(True)
        label.set_max_width_chars(48)
        if style:
            self._style(label, style)
        return label

    def _render_account_panel(self) -> None:
        panel = self._account_panel
        if panel is None:
            return
        Gtk = self.Gtk
        for child in panel.get_children():
            child.destroy()
        for message in (self._accounts_error, self._order_error):
            if message:
                panel.pack_start(self._panel_label(message), False, False, 0)
        if not self._slots and not self._accounts_error:
            panel.pack_start(self._panel_label("还没有账户，点击“添加账户”开始查看额度。"), False, False, 12)
        self._expanded.intersection_update(self._slots)
        for index, slot in enumerate(self._slots):
            snapshot = self._snapshots.get(slot)
            card = self._style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8), "quota-card")
            panel.pack_start(card, False, False, 0)
            header = Gtk.Box(spacing=10)
            card.pack_start(header, False, False, 0)
            name = self._panel_label(self._name(slot), "quota-title")
            name.set_max_width_chars(16)
            header.pack_start(name, False, False, 0)
            plan = self._panel_label(snapshot.plan_label if snapshot else "套餐未知", "quota-plan")
            plan.set_valign(Gtk.Align.CENTER)
            plan.set_halign(Gtk.Align.START)
            header.pack_start(plan, True, True, 0)
            for step, label in ((-1, "↑ 上移"), (1, "↓ 下移")):
                move = Gtk.Button(label=label)
                move.set_no_show_all(len(self._slots) == 1)
                move.set_sensitive(0 <= index + step < len(self._slots)
                                   and self._dialog is None and self._logging_in is None
                                   and self._delete_dialog is None)
                move.connect("clicked", self._move, slot, step)
                header.pack_start(move, False, False, 0)
            actions = account_actions(header, Gtk, self._panel_css, self._expanded, slot)
            card.pack_start(actions, False, False, 0)
            rename = Gtk.Button(label="重命名…")
            rename.set_sensitive(self._delete_dialog is None)
            rename.connect("clicked", self._rename, slot)
            actions.pack_start(rename, False, False, 0)
            login = Gtk.Button(label="更换登录…")
            login.connect("clicked", self._login, slot)
            login.set_sensitive(slot not in self._busy and self._dialog is None and self._logging_in is None and self._delete_dialog is None)
            actions.pack_start(login, False, False, 0)
            delete = Gtk.Button(label="删除账号…")
            delete.set_sensitive(slot not in self._busy and self._dialog is None and self._logging_in is None and self._delete_dialog is None)
            delete.connect("clicked", self._delete, slot)
            actions.pack_start(delete, False, False, 0)
            visibility = Gtk.Button(label="恢复显示" if slot in self._hidden else "从顶栏隐藏")
            visibility.connect("clicked", self._toggle_visibility, slot)
            actions.pack_start(visibility, False, False, 0)
            # Never turn unknown, failed, in-flight or restricted usage into an
            # apparently full/empty bar, nor display stale successful values.
            available = (snapshot is not None and slot not in self._busy
                         and slot not in self._errors
                         and "官方当前不允许使用套餐内额度" not in snapshot.lines)
            updated = snapshot.fetched_at.astimezone(QUOTA_TIMEZONE).strftime("更新：%m-%d %H:%M:%S %Z") if available else None
            if snapshot:
                identity = Gtk.Box(spacing=12)
                identity.pack_start(self._panel_label(snapshot.account, "quota-caption"), True, True, 0)
                if updated:
                    identity.pack_end(self._panel_label(updated, "quota-caption"), False, False, 0)
                card.pack_start(identity, False, False, 0)
            windows = _detail_windows(snapshot) if available else ()
            add_windows(card, windows, Gtk, self._panel_css, self._now)

            for line in self._slot_lines(slot, in_settings=True):
                if line == updated:
                    continue
                card.pack_start(self._panel_label(line, "quota-caption"), False, False, 0)
        panel.show_all()

    def build_management_controls(self, refresh_callback=None) -> Any:
        controls = self.Gtk.Box(spacing=8)
        add = self.Gtk.Button(label="添加账户…")
        add.connect("clicked", self._add_account)
        controls.pack_start(add, False, False, 0)
        refresh = self.Gtk.Button(label="立即刷新额度")
        refresh.connect("clicked", lambda _button: (refresh_callback or self.refresh)())
        controls.pack_start(refresh, False, False, 0)
        self._management_controls = (add, refresh)
        self._sync_management_controls()

        def closed(*_args: object) -> None:
            self._management_controls = None

        controls.connect("destroy", closed)
        return controls

    def _sync_management_controls(self) -> None:
        if self._management_controls is None:
            return
        add, refresh = self._management_controls
        add.set_sensitive(self._dialog is None and self._logging_in is None and self._delete_dialog is None)
        refresh.set_sensitive(not self._slots or any(slot not in self._busy for slot in self._slots))

    def _rename(self, _item: Any, slot: int) -> None:
        if self._delete_dialog is not None:
            self._delete_dialog.present()
            return
        if self._rename_dialog is not None:
            self._rename_dialog.present()
            return
        Gtk = self.Gtk
        dialog = Gtk.Dialog(title=f"重命名 · {self._name(slot)}")
        dialog.set_default_size(420, 180)
        dialog.add_button("取消", Gtk.ResponseType.CANCEL)
        save = dialog.add_button("保存", Gtk.ResponseType.OK)
        save.get_style_context().add_class("suggested-action")
        dialog.set_default_response(Gtk.ResponseType.OK)
        content = dialog.get_content_area()
        content.set_border_width(18)
        content.set_spacing(12)
        content.add(Gtk.Label(label="例如：主力、工作、备用。最多 32 个字符。\n留空则恢复默认名称；名称仅保存在本机。", xalign=0))
        entry = Gtk.Entry()
        entry.set_text(self._names.get(slot, ""))
        entry.set_placeholder_text(f"账户 {slot}")
        entry.set_max_length(32)
        entry.set_activates_default(True)
        content.add(entry)
        error_label = Gtk.Label(xalign=0)
        error_label.set_line_wrap(True)
        content.add(error_label)
        self._rename_dialog = dialog

        def respond(_dialog: Any, response: int) -> None:
            if response == Gtk.ResponseType.OK:
                try:
                    name = save_slot_name(slot, entry.get_text())
                except UsageError as exc:
                    error_label.set_text(str(exc))
                    return
                except (OSError, UnicodeError):
                    error_label.set_text("名称保存失败，请检查目录权限后重试")
                    return
                self._names[slot] = name
                self._name_errors.pop(slot, None)
                self._render()
            dialog.destroy()

        def closed(*_args: object) -> None:
            self._rename_dialog = None

        dialog.connect("response", respond)
        dialog.connect("destroy", closed)
        dialog.show_all()
        entry.grab_focus()

    def start(self) -> None:
        self.refresh()
        self._timer = self.GLib.timeout_add_seconds(3600, self.refresh)
        self._progress_timer = self.GLib.timeout_add_seconds(60, self._update_progress)

    def _update_progress(self) -> bool:
        # Move the time marker locally without querying Codex again.
        if self._closed:
            return False
        if self._snapshots:
            self._render()
        return True

    def _delete(self, _item: Any, slot: int) -> None:
        if self._delete_dialog is not None:
            self._delete_dialog.present()
            return
        if self._rename_dialog is not None:
            self._rename_dialog.present()
            return
        if slot in self._busy or self._dialog is not None or self._logging_in is not None:
            return
        Gtk = self.Gtk
        dialog = Gtk.Dialog(title=f"删除账号 · {self._name(slot)}", modal=True)
        dialog.set_default_size(440, 180)
        dialog.add_button("取消", Gtk.ResponseType.CANCEL)
        confirm = dialog.add_button("删除账号", Gtk.ResponseType.OK)
        confirm.get_style_context().add_class("destructive-action")
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        content = dialog.get_content_area()
        content.set_border_width(18)
        content.set_spacing(12)
        snapshot = self._snapshots.get(slot)
        identity = f"\n{snapshot.account}" if snapshot else ""
        label = Gtk.Label(label=f"从 Vibe Monitor 删除“{self._name(slot)}”？{identity}\n\n"
                          "将移除此工具保存的登录、名称和缓存。\n重新添加需要登录；你的 ChatGPT 账户和日常 Codex 登录不受影响。",
                          xalign=0)
        label.set_line_wrap(True)
        content.add(label)
        error = Gtk.Label(xalign=0)
        error.set_line_wrap(True)
        content.add(error)
        self._delete_dialog = dialog

        def respond(_dialog: Any, response: int) -> None:
            if response == Gtk.ResponseType.OK:
                if slot in self._busy:
                    error.set_text("账户正在刷新，请等待完成后再删除。")
                    return
                try:
                    remove_slot(slot)
                except UsageError as exc:
                    error.set_text(str(exc))
                    return
                except OSError:
                    error.set_text("删除未完成，请检查账户目录权限后重试。")
                    return
                for values in (self._snapshots, self._errors, self._names, self._name_errors, self._visibility_errors):
                    values.pop(slot, None)
                self._sync_slots()
            dialog.destroy()

        def closed(*_args: object) -> None:
            self._delete_dialog = None
            if not self._closed:
                self._render()

        dialog.connect("response", respond)
        dialog.connect("destroy", closed)
        dialog.show_all()
        self._render()

    def refresh(self) -> bool:
        if self._closed:
            return False
        self._sync_slots()
        for slot in self._slots:
            if slot not in self._busy:
                self._run(slot)
        self._render()
        return True

    def _run(self, slot: int, *, login: bool = False) -> None:
        cancel = threading.Event()
        self._busy[slot] = cancel
        if login:
            self._logging_in = slot
        self._render()

        def worker() -> None:
            snapshot, error = None, None
            try:
                if login:
                    snapshot = login_slot(slot, cancel, lambda url: self.GLib.idle_add(self._show_url, slot, url))
                else:
                    snapshot = read_slot(slot, cancel)
            except UsageError as exc:
                error = str(exc)
            except (OSError, ValueError) as exc:
                # Never copy raw filesystem/backend errors (possibly credentials)
                # into the menu or a notification.
                error = f"无法读取账户（{type(exc).__name__}），请检查 Codex 安装和目录权限"
            self.GLib.idle_add(self._finished, slot, snapshot, error, login)

        threading.Thread(target=worker, name=f"codex-usage-{slot}", daemon=True).start()

    def _finished(self, slot: int, snapshot: UsageSnapshot | None,
                  error: str | None, login: bool) -> bool:
        if self._closed:
            return False
        self._busy.pop(slot, None)
        if login:
            self._logging_in = None
        if error:
            self._errors[slot] = error
        elif snapshot:
            self._snapshots[slot] = snapshot
            self._errors.pop(slot, None)
        if login:
            self._sync_slots()
        if login and self._dialog is not None and self._dialog_slot == slot:
            self._login_status.set_text(error or f"登录成功：{snapshot.account}")
            self._login_link.hide()
            self._dialog.get_widget_for_response(self.Gtk.ResponseType.CLOSE).set_label("关闭")
        self._render()
        return False

    def _login(self, _item: Any, slot: int) -> None:
        if slot in self._busy or self._dialog is not None or self._logging_in is not None or self._delete_dialog is not None:
            return
        Gtk = self.Gtk
        dialog = Gtk.Dialog(title=f"登录 Codex · {self._name(slot)}")
        dialog.set_default_size(480, 180)
        dialog.add_button("取消", Gtk.ResponseType.CLOSE)
        content = dialog.get_content_area()
        content.set_border_width(18)
        content.set_spacing(12)
        label = Gtk.Label(label="请在官方页面选择要监控的账户。\n登录状态独立保存，日常 Codex 登录不受影响。")
        label.set_line_wrap(True)
        content.add(label)
        self._login_status = Gtk.Label(label="正在准备官方登录…")
        self._login_status.set_line_wrap(True)
        content.add(self._login_status)
        self._login_link = Gtk.LinkButton.new_with_label("https://auth.openai.com", "打开官方登录页面")
        self._login_link.set_no_show_all(True)
        content.add(self._login_link)
        self._dialog = dialog
        self._dialog_slot = slot
        self._snapshots.pop(slot, None)
        self._errors.pop(slot, None)

        def close(*_args: object) -> None:
            event = self._busy.get(slot)
            if event:
                event.set()
            self._dialog = None
            self._dialog_slot = None
            dialog.destroy()
            self._render()

        dialog.connect("response", close)
        dialog.connect("delete-event", lambda *_args: (close(), True)[1])
        dialog.show_all()
        self._run(slot, login=True)

    def _show_url(self, slot: int, url: str) -> bool:
        if self._closed or self._dialog is None or self._dialog_slot != slot:
            return False
        self._login_link.set_uri(url)
        self._login_link.show()
        self._login_status.set_text("点击下方链接，在浏览器完成官方登录（5 分钟内）。\n如默认显示了其他账户，请在官方页面切换。")
        return False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._timer is not None:
            self.GLib.source_remove(self._timer)
        if self._progress_timer is not None:
            self.GLib.source_remove(self._progress_timer)
        for event in self._busy.values():
            event.set()
        if self._dialog is not None:
            self._dialog.destroy()
        if self._rename_dialog is not None:
            self._rename_dialog.destroy()
        if self._delete_dialog is not None:
            self._delete_dialog.destroy()
