from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from vibe_monitor.codex_usage import (
    CodexUsageClient, LoginCancelled, UsageError, UsageProgress, UsageSnapshot,
    prepare_directory, quota_lines, quota_windows, read_slot, read_slot_name, saved_slots,
    read_slot_order, remove_slot, save_slot_name, save_slot_order, slot_directory,
)
from vibe_monitor.codex_usage_menu import CodexUsageMenu


WEEK = {"usedPercent": 2, "windowDurationMins": 10080, "resetsAt": 1792326247}


def saved_account(slot):
    prepare_directory(slot_directory(slot))
    (slot_directory(slot) / "auth.json").write_bytes(b"synthetic opaque credentials")


class QuotaDataTests(unittest.TestCase):
    def test_old_shell_gets_native_bar_format_and_pending_shell_gets_two_lines(self):
        progress = UsageProgress(72, 40)
        self.assertEqual("余 72% · 周余 38%\n预计已用 40% · 实际已用 28%",
                         progress.summary(compact=True, week="38%"))
        self.assertEqual("预计已用 40% · 实际已用 28% · 余 72% · 周余 38%",
                         progress.summary(compact=True, week="38%", legacy_layout=True))
        self.assertEqual("预计已用 40% · 实际已用 28% · 剩余 72%", progress.summary(legacy_layout=True))
        window, = quota_windows({"rateLimits": {"primary": {**WEEK, "usedPercent": None}}})
        self.assertEqual((window.line,), window.detail_lines(datetime.now(timezone.utc), legacy_layout=True))

    def test_expected_use_comes_from_elapsed_time_and_official_duration(self):
        now = datetime(2026, 12, 21, 2, tzinfo=timezone.utc)
        for minutes, left, actual, expected, difference in (
            (300, 180, 55, 40, "超出预计 15 个百分点"),
            (10080, 5040, 37, 50, "低于预计 13 个百分点"),
            (900, 675, 25, 25, "与预计一致"),
            (300, 300, 0, 0, "与预计一致"),
        ):
            with self.subTest(minutes=minutes, left=left):
                data = {"usedPercent": actual, "windowDurationMins": minutes,
                        "resetsAt": (now + timedelta(minutes=left)).timestamp()}
                window, = quota_windows({"rateLimits": {"primary": data}})
                progress = window.progress(now)
                self.assertEqual((expected, actual, 100-actual),
                                 (progress.expected, progress.used, progress.remaining))
                self.assertEqual(difference, progress.difference)
                self.assertIn(difference, window.detail_lines(now)[1])

    def test_unknown_or_out_of_range_timing_never_creates_an_estimate(self):
        now = datetime.now(timezone.utc)
        for minutes, left in ((None, 90), (0, 90), (300, 0), (300, -1), (300, 301), (300, None)):
            reset = (now + timedelta(minutes=left)).timestamp() if left is not None else None
            window, = quota_windows({"rateLimits": {"primary": {
                "usedPercent": 17.75, "windowDurationMins": minutes, "resetsAt": reset}}})
            self.assertIsNone(window.progress(now).expected)
            self.assertIn("剩余 82.25%\n预计已用 — · 实际已用 17.75%", window.detail_lines(now)[0])

    def test_snapshot_plan_comes_only_from_official_account_field(self):
        client = object.__new__(CodexUsageClient)
        for plan, expected in ((None, None), (False, None), ("  ", None), ("pro", "pro")):
            with self.subTest(plan=plan):
                client.request = Mock(side_effect=[
                    {"account": {"type": "chatgpt", "email": "pro@example.com", "planType": plan}},
                    {"rateLimits": {"primary": WEEK}},
                ])
                self.assertEqual(expected, client.read().plan)

    def test_progress_values_keep_unknown_separate_from_exhausted(self):
        for used, expected in ((None, None), (float("nan"), None), (True, None),
                               (-1, None), (100, 0), (120, 0), (0, 100), (12.5, 87.5)):
            with self.subTest(used=used):
                result = {"rateLimits": {"primary": {**WEEK, "usedPercent": used}}}
                window, = quota_windows(result)
                self.assertEqual(expected, window.remaining)
                self.assertEqual("每周", window.label)
                self.assertEqual((window.line,), quota_lines(result))

    def test_windows_follow_duration_not_primary_position(self):
        lines = quota_lines({"rateLimits": {"primary": WEEK, "secondary": None}})
        self.assertEqual(1, len(lines))
        self.assertIn("每周：剩余 98%", lines[0])
        self.assertNotIn("5 小时", lines[0])

    def test_multi_bucket_view_has_priority_and_keeps_other_models(self):
        lines = quota_lines({
            "rateLimits": {"primary": {**WEEK, "usedPercent": 90}},
            "rateLimitsByLimitId": {
                "codex": {"primary": WEEK},
                "codex_extra": {"limitName": "Extra", "secondary": {
                    "usedPercent": 12.5, "windowDurationMins": 300,
                }},
            },
        })
        self.assertEqual(2, len(lines))
        self.assertIn("98%", lines[0])
        self.assertIn("Extra · 5 小时：剩余 87.5%", lines[1])
        self.assertIn("重置时间未知", lines[1])

    def test_missing_and_invalid_values_never_mean_full_quota(self):
        for value in (None, "0", True, float("nan"), float("inf"), -1):
            with self.subTest(value=value):
                line = quota_lines({"rateLimits": {"primary": {"usedPercent": value}}})[0]
                self.assertIn("剩余额度未知", line)
                self.assertIn("未知窗口", line)
                self.assertNotIn("100%", line)
        self.assertIn("官方未返回", quota_lines({})[0])
        self.assertIn("官方未返回", quota_lines({"rateLimitsByLimitId": {},
                                               "rateLimits": {"primary": WEEK}})[0])

    def test_exhausted_and_blocked_results_do_not_claim_recovery(self):
        lines = quota_lines({"ordinaryUsageAllowed": False, "rateLimits": {
            "primary": {**WEEK, "usedPercent": 101, "resetsAt": 1},
        }})
        self.assertIn("不允许", lines[0])
        self.assertIn("剩余 0%", lines[1])
        self.assertNotIn("100%", lines[1])

    def test_malformed_payloads_are_visible_errors(self):
        for payload in ({"rateLimitsByLimitId": []},
                        {"rateLimitsByLimitId": {"codex": None}},
                        {"rateLimits": {"primary": []}}):
            with self.subTest(payload=payload), self.assertRaises(UsageError):
                quota_lines(payload)

    def test_login_directories_are_private_and_reject_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            account = root / "accounts" / "account-1"
            prepare_directory(account)
            self.assertEqual(0o700, account.stat().st_mode & 0o777)
            self.assertEqual(0o700, account.parent.stat().st_mode & 0o777)
            link = account.parent / "account-2"
            link.symlink_to(account, target_is_directory=True)
            with self.assertRaises(UsageError):
                prepare_directory(link)

    def test_unconfigured_slot_does_not_start_codex_or_create_directories(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"VIBE_MONITOR_STATE_DIR": tmp}):
            with patch("vibe_monitor.codex_usage.subprocess.Popen") as spawn:
                with self.assertRaisesRegex(UsageError, "未登录"):
                    read_slot(2)
            spawn.assert_not_called()
            self.assertFalse(slot_directory(2).exists())


FAKE_CODEX = '''
import json, os, sys, time
with open(os.environ["QUOTA_TEST_LOG"], "a") as log:
    log.write(json.dumps({"home":os.environ.get("CODEX_HOME"),"argv":sys.argv}) + "\\n")
    log.flush()
    for line in sys.stdin:
        msg=json.loads(line)
        log.write(json.dumps(msg) + "\\n")
        log.flush()
        method=msg["method"]
        if "id" not in msg:
            continue
        if method == "account/read":
            result={"account":{"type":"chatgpt","email":"alice@example.com","planType":"pro"}}
        elif method == "account/rateLimits/read":
            mode=os.environ.get("QUOTA_TEST_MODE")
            if mode == "timeout":
                continue
            if mode == "error":
                print(json.dumps({"id":msg["id"],"error":{"code":-32000,"message":"SECRET_TOKEN"}}),flush=True)
                continue
            result={"accountId":"synthetic-account","rateLimits":{"primary":{"usedPercent":2,"windowDurationMins":10080}}}
        elif method == "account/login/start":
            if os.environ.get("QUOTA_TEST_MODE") != "cancel":
                print(json.dumps({"method":"account/login/completed","params":{"loginId":"test-login","success":True}}),flush=True)
            result={"loginId":"test-login","authUrl":"https://auth.openai.com/authorize?test=synthetic"}
            if os.environ.get("QUOTA_TEST_MODE") == "evil-url":
                result["authUrl"]="https://auth.openai.com.attacker.invalid/login"
        else:
            result={}
        print(json.dumps({"id":msg["id"],"result":result}),flush=True)
'''


class QuotaProtocolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.account_dir = self.root / "account"
        self.account_dir.mkdir()
        executable = self.root / "codex"
        executable.write_text(f"#!{sys.executable}\n" + FAKE_CODEX)
        executable.chmod(0o755)
        self.log = self.root / "calls.jsonl"
        env = patch.dict(os.environ, {"PATH":str(self.root), "QUOTA_TEST_LOG":str(self.log)})
        env.start()
        self.addCleanup(env.stop)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_real_stdio_transport_uses_separate_home_and_only_account_reads(self):
        before = os.environ.get("CODEX_HOME")
        with CodexUsageClient(self.account_dir) as client:
            snapshot = client.read()
        calls = self.calls()
        self.assertEqual(str(self.account_dir), calls[0]["home"])
        self.assertEqual(before, os.environ.get("CODEX_HOME"))
        self.assertEqual(["initialize", "initialized", "account/read", "account/rateLimits/read"],
                         [c["method"] for c in calls[1:]])
        self.assertIn("98%", snapshot.lines[0])
        self.assertEqual("al***@example.com", snapshot.account)
        self.assertEqual("pro", snapshot.plan)
        self.assertEqual("Pro 200", snapshot.plan_label)
        self.assertEqual(98, snapshot.windows[0].remaining)
        self.assertEqual("synthetic-account", snapshot.account_id)
        self.assertIsNotNone(client.process.returncode)

    def test_login_handles_completion_before_response_without_exposing_tokens(self):
        urls=[]
        with CodexUsageClient(self.account_dir) as client:
            result = client.login(urls.append)
        self.assertTrue(urls[0].startswith("https://auth.openai.com/"))
        self.assertIn("98%", result.lines[0])

    def test_cancel_uses_official_cancel_and_cleans_up_process(self):
        cancel = threading.Event()
        with patch.dict(os.environ, {"QUOTA_TEST_MODE":"cancel"}):
            with CodexUsageClient(self.account_dir, cancel) as client:
                with self.assertRaises(LoginCancelled):
                    client.login(lambda _url: cancel.set())
        self.assertIn("account/login/cancel", [c.get("method") for c in self.calls()])
        self.assertIsNotNone(client.process.returncode)

    def test_non_official_login_url_is_never_opened(self):
        urls=[]
        with patch.dict(os.environ, {"QUOTA_TEST_MODE":"evil-url"}):
            with CodexUsageClient(self.account_dir) as client:
                with self.assertRaisesRegex(UsageError, "官方域名"):
                    client.login(urls.append)
        self.assertEqual([], urls)

    def test_rpc_error_does_not_leak_backend_payload(self):
        with patch.dict(os.environ, {"QUOTA_TEST_MODE":"error"}):
            with CodexUsageClient(self.account_dir) as client:
                with self.assertRaises(UsageError) as raised:
                    client.read()
        self.assertIn("-32000", str(raised.exception))
        self.assertNotIn("SECRET_TOKEN", str(raised.exception))

    def test_read_timeout_is_bounded_and_inference_calls_are_rejected(self):
        with patch.dict(os.environ, {"QUOTA_TEST_MODE":"timeout"}):
            with CodexUsageClient(self.account_dir) as client:
                with self.assertRaises(ValueError):
                    client.request("turn/start")
                with self.assertRaisesRegex(UsageError, "超时"):
                    client.request("account/rateLimits/read", timeout=0.05)


class QuotaNameTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {"VIBE_MONITOR_STATE_DIR": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def test_names_survive_reload_and_keep_slots_independent(self):
        self.assertEqual("", read_slot_name(1))
        self.assertFalse(slot_directory(1).exists())
        for slot, name in enumerate(("主力", "工作账号", "备用 <3>"), 1):
            self.assertEqual(name, save_slot_name(slot, f" {name} "))
            saved_account(slot)
        menu = CodexUsageMenu(Gtk, None)
        self.assertEqual(["主力", "工作账号", "备用 <3>"], [menu._name(i) for i in (1, 2, 3)])

    def test_saving_name_is_private_and_does_not_modify_auth(self):
        prepare_directory(slot_directory(1))
        auth = slot_directory(1) / "auth.json"
        auth.write_bytes(b"synthetic-auth-do-not-change")
        save_slot_name(1, "主力")
        self.assertEqual(b"synthetic-auth-do-not-change", auth.read_bytes())
        self.assertEqual(0o600, (slot_directory(1) / "display-name.txt").stat().st_mode & 0o777)

    def test_blank_name_restores_default_without_changing_other_slots(self):
        save_slot_name(1, "主力")
        save_slot_name(2, "备用")
        saved_account(1)
        saved_account(2)
        save_slot_name(1, "   ")
        menu = CodexUsageMenu(Gtk, None)
        self.assertEqual("账户 1", menu._name(1))
        self.assertEqual("备用", menu._name(2))

    def test_invalid_name_preserves_saved_name(self):
        save_slot_name(1, "原名称")
        for value in ("字" * 33, "a\nb", "a\tb", "a\x00b", "a\u202eb"):
            with self.subTest(value=repr(value)), self.assertRaises(UsageError):
                save_slot_name(1, value)
            self.assertEqual("原名称", read_slot_name(1))

    def test_symlink_name_never_overwrites_or_displays_target(self):
        prepare_directory(slot_directory(1))
        auth = slot_directory(1) / "auth.json"
        auth.write_text("synthetic-auth-do-not-change")
        (slot_directory(1) / "display-name.txt").symlink_to(auth)
        with self.assertRaises(UsageError):
            save_slot_name(1, "主力")
        with self.assertRaises(UsageError):
            read_slot_name(1)
        self.assertEqual("synthetic-auth-do-not-change", auth.read_text())


class MenuItem:
    def __init__(self, label="", **_kwargs):
        self.label = label
        self.sensitive = True
        self.signals = {}
        self.submenu = None
        self.parent = None
    def set_submenu(self, menu): self.submenu = menu
    def set_sensitive(self, value): self.sensitive = value
    def connect(self, signal, callback, *args): self.signals[signal] = (callback, args)
    def destroy(self):
        if self.parent:
            self.parent.children.remove(self)
        if "destroy" in self.signals:
            callback, args = self.signals["destroy"]
            callback(self, *args)
    def show_all(self): pass
    def set_hexpand(self, *_args): pass
    def set_valign(self, *_args): pass
    def set_halign(self, *_args): pass
    def set_no_show_all(self, value): self.no_show_all = value
    def set_tooltip_text(self, text): self.tooltip = text
    def set_active(self, active): self.active = active
    def get_active(self): return self.active
    def hide(self): pass
    def set_line_wrap(self, *_args): pass
    def set_max_width_chars(self, *_args): pass
    def get_style_context(self): return Mock()
    def set_text(self, value): self.label = value


class Menu:
    def __init__(self): self.children = []
    def append(self, item): self.children.append(item)
    def insert(self, item, position): self.children.insert(position, item)
    def remove(self, item): self.children.remove(item)
    def get_children(self): return list(self.children)


class Box(MenuItem):
    def __init__(self, **_kwargs):
        super().__init__()
        self.children = []
    def pack_start(self, child, *_args):
        child.parent = self
        self.children.append(child)
    pack_end = pack_start
    def get_children(self): return list(self.children)
    def add(self, child): self.pack_start(child)
    def set_border_width(self, *_args): pass
    def set_spacing(self, *_args): pass
    def set_size_request(self, *_args): pass


class Overlay(Box):
    def add_overlay(self, child): self.add(child)


class Dialog(Box):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.content = Box()
        self.modal = kwargs.get("modal", False)
    def add_button(self, label, _response): return MenuItem(label=label)
    def get_content_area(self): return self.content
    def set_default_size(self, *_args): pass
    def set_default_response(self, value): self.default_response = value
    def present(self): pass
    def response(self, value):
        callback, args = self.signals["response"]
        callback(self, value, *args)


class ProgressBar(MenuItem):
    def set_fraction(self, value): self.fraction = value


class Gtk:
    MenuItem=MenuItem
    Menu=Menu
    SeparatorMenuItem=MenuItem
    Button=MenuItem
    ToggleButton=MenuItem
    Box=Box
    Overlay=Overlay
    Label=MenuItem
    ProgressBar=ProgressBar
    CssProvider=Mock
    Orientation=Mock()
    Align=Mock()
    STYLE_PROVIDER_PRIORITY_APPLICATION=600
    Dialog=Dialog
    ResponseType=Mock(OK=1, CANCEL=0)


class QuotaMenuTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {"VIBE_MONITOR_STATE_DIR": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        for slot in (1, 2, 3):
            saved_account(slot)

    def test_move_buttons_update_menu_cards_and_persist_without_changing_accounts(self):
        for slot, name in enumerate(("SH", "jp", "us"), 1):
            save_slot_name(slot, name)
        original = {str(p): p.read_bytes() for p in Path(self.tmp.name).rglob('*') if p.is_file()}
        root = Menu()
        root.append(MenuItem("状态"))
        menu = CodexUsageMenu(Gtk, None, root)
        root.append(MenuItem("设置"))
        panel = menu.build_account_panel()
        snapshots = {slot: UsageSnapshot(str(slot), str(slot), (f"每周：剩余 {slot * 10}%",),
                                        datetime.now(), "pro") for slot in (1, 2, 3)}
        menu._snapshots.update(snapshots)
        menu._render()
        for _ in range(2):
            card = next(card for card in panel.children if card.children[0].children[0].label == "us")
            up = next(button for button in card.children[0].children if button.label == "↑ 上移")
            callback, args = up.signals["clicked"]
            callback(up, *args)
        self.assertEqual([3, 1, 2], menu._slots)
        self.assertEqual(["us", "SH", "jp"], [card.children[0].children[0].label for card in panel.children])
        self.assertEqual(["us · Pro 200 · 每周剩余 30%", "SH · Pro 200 · 每周剩余 10%", "jp · Pro 200 · 每周剩余 20%"],
                         [item.label for item in root.children[1:4]])
        self.assertEqual("状态", root.children[0].label)
        self.assertEqual("设置", root.children[-1].label)
        self.assertEqual(snapshots, menu._snapshots)
        self.assertEqual([3, 1, 2], CodexUsageMenu(Gtk, None)._slots)
        self.assertEqual((3, 1, 2), read_slot_order())
        self.assertEqual(0o600, (slot_directory(1).parent / "display-order.json").stat().st_mode & 0o777)
        self.assertTrue(all(Path(p).read_bytes() == data for p, data in original.items()))

    def test_order_boundaries_and_single_account_disable_only_unavailable_moves(self):
        menu = CodexUsageMenu(Gtk, None)
        panel = menu.build_account_panel()
        def enabled():
            return [[w.sensitive for w in card.children[0].children if w.label in ("↑ 上移", "↓ 下移")]
                    for card in panel.children]
        self.assertEqual([[False, True], [True, True], [True, False]], enabled())
        with patch("vibe_monitor.codex_usage_menu.save_slot_order") as save:
            menu._move(None, 1, -1)
            menu._move(None, 3, 1)
            save.assert_not_called()
        menu._move(None, 1, 1)
        self.assertEqual([2, 1, 3], menu._slots)
        for slot in (1, 3):
            remove_slot(slot)
        menu._sync_slots()
        menu._render()
        self.assertEqual([[False, False]], enabled())
        remove_slot(2)
        menu._sync_slots()
        menu._render()
        self.assertIn("还没有账户", panel.children[0].label)

    def test_reordering_while_refreshing_keeps_results_with_their_accounts(self):
        menu = CodexUsageMenu(Gtk, None)
        menu._busy = {slot: threading.Event() for slot in (1, 2, 3)}
        menu._move(None, 3, -1)
        for slot in (2, 3, 1):
            menu._finished(slot, UsageSnapshot(str(slot), str(slot), (f"每周：剩余 {slot}%",),
                                              datetime.now(), "pro"), None, False)
        self.assertEqual([1, 3, 2], menu._slots)
        self.assertEqual(["账户 1 · Pro 200 · 每周剩余 1%", "账户 3 · Pro 200 · 每周剩余 3%", "账户 2 · Pro 200 · 每周剩余 2%"],
                         [item.label for item in menu.menu.children[:3]])
        with patch.object(menu, "_run") as run:
            menu.refresh()
        self.assertEqual([1, 3, 2], [call.args[0] for call in run.call_args_list])

    def test_delete_and_readd_append_new_account_without_resetting_other_order(self):
        save_slot_order([3, 1, 2])
        menu = CodexUsageMenu(Gtk, None)
        menu._delete(None, 1)
        menu._delete_dialog.response(Gtk.ResponseType.OK)
        self.assertEqual([3, 2], menu._slots)
        with patch.object(menu, "_login") as login:
            menu._add_account()
        login.assert_called_once_with(None, 1)
        self.assertEqual([3, 2, 1], menu._slots)
        saved_account(1)
        menu._finished(1, None, None, True)
        self.assertEqual([3, 2, 1], menu._slots)
        self.assertEqual([3, 2, 1], CodexUsageMenu(Gtk, None)._slots)
        saved_account(7)
        menu._sync_slots()
        self.assertEqual([3, 2, 1, 7], menu._slots)

    def test_failed_order_save_keeps_previous_order_and_can_retry(self):
        save_slot_order([3, 1, 2])
        menu = CodexUsageMenu(Gtk, None)
        panel = menu.build_account_panel()
        with patch("vibe_monitor.codex_usage.os.replace", side_effect=PermissionError("SECRET")):
            menu._move(None, 1, -1)
        self.assertEqual([3, 1, 2], menu._slots)
        self.assertEqual((3, 1, 2), read_slot_order())
        self.assertIn("排序保存失败", panel.children[0].label)
        self.assertNotIn("SECRET", menu.menu.children[0].label)
        self.assertFalse(list(slot_directory(1).parent.glob('.display-order-*')))
        menu._move(None, 1, -1)
        self.assertEqual((1, 3, 2), read_slot_order())
        self.assertIsNone(menu._order_error)

    def test_invalid_order_is_visible_without_hiding_or_rewriting_accounts(self):
        path = slot_directory(1).parent / "display-order.json"
        for raw in ('{bad', '[true, 2]', '[1, 1]', '[0]', '{"slot": 1}', '["SECRET"]', '[[1]]'):
            with self.subTest(raw=raw):
                path.write_text(raw)
                menu = CodexUsageMenu(Gtk, None)
                self.assertEqual([1, 2, 3], menu._slots)
                self.assertIn("排序格式异常", menu.menu.children[0].label)
                self.assertNotIn("SECRET", menu.menu.children[0].label)
                menu._move(None, 1, 1)
                self.assertEqual(raw, path.read_text())
        path.unlink()
        self.assertEqual((), read_slot_order())

    def test_order_rejects_invalid_values_and_symlinks_without_touching_credentials(self):
        for order in ([True], [0], [-1], [1, 1], ["1"], [[1]]):
            with self.subTest(order=order), self.assertRaises(UsageError):
                save_slot_order(order)
        auth = slot_directory(1) / "auth.json"
        path = slot_directory(1).parent / "display-order.json"
        path.symlink_to(auth)
        with self.assertRaises(UsageError):
            read_slot_order()
        with self.assertRaises(UsageError):
            save_slot_order([3, 2, 1])
        self.assertEqual(b"synthetic opaque credentials", auth.read_bytes())

    def test_reorder_is_paused_during_login_or_delete_confirmation(self):
        menu = CodexUsageMenu(Gtk, None)
        panel = menu.build_account_panel()
        for field in ("_dialog", "_logging_in", "_delete_dialog"):
            with self.subTest(field=field):
                setattr(menu, field, 1)
                menu._render()
                self.assertTrue(all(not w.sensitive for card in panel.children for w in card.children[0].children
                                    if w.label in ("↑ 上移", "↓ 下移")))
                menu._move(None, 1, 1)
                self.assertEqual([1, 2, 3], menu._slots)
                setattr(menu, field, None)
        self.assertEqual((), read_slot_order())

    def test_main_menu_is_read_only_and_account_actions_stay_in_settings(self):
        save_slot_name(1, "主力")
        menu = CodexUsageMenu(Gtk, None)
        menu._snapshots[1] = UsageSnapshot("test", "a", ("5 小时：剩余 28%", "每周：剩余 98%"), datetime.now(), "pro")
        menu._render()
        item = menu.menu.get_children()[0]
        self.assertEqual("主力 · Pro 200 · 每周剩余 98%", item.label)
        self.assertTrue(item.sensitive)
        self.assertNotIn("activate", item.signals)
        details = item.submenu.get_children()
        self.assertEqual(["每周：剩余 98%"], [child.label for child in details[:-1]])
        self.assertTrue(details[-1].label.startswith("更新："))
        self.assertTrue(all(child.sensitive for child in details))
        self.assertTrue(all("activate" not in child.signals for child in details))
        card = menu.build_account_panel().children[0]
        actions = {button.label: button.signals["clicked"] for button in card.children[1].children}
        self.assertEqual({
            "重命名…": (menu._rename, (1,)),
            "更换登录…": (menu._login, (1,)),
            "删除账号…": (menu._delete, (1,)),
            "从顶栏隐藏": (menu._toggle_visibility, (1,)),
        }, actions)
        self.assertNotIn("Codex 额度管理", [child.label for child in menu.menu.get_children()])

    def test_remove_deletes_only_selected_store_without_following_inner_links(self):
        save_slot_name(1, "主力")
        outside = Path(self.tmp.name) / "keep.txt"
        outside.write_text("keep me")
        cache = slot_directory(1) / "cache"
        cache.mkdir()
        (cache / "data").write_text("local cache")
        (cache / "link").symlink_to(outside)
        remove_slot(1)
        self.assertFalse(slot_directory(1).exists())
        self.assertEqual("keep me", outside.read_text())
        self.assertEqual((2, 3), saved_slots())
        self.assertEqual(b"synthetic opaque credentials", (slot_directory(2) / "auth.json").read_bytes())

    def test_remove_rejects_invalid_slots_symlinks_and_foreign_ownership(self):
        for slot in (0, -1, True, "../account-1"):
            with self.subTest(slot=slot), self.assertRaises(ValueError):
                remove_slot(slot)
        slot_directory(4).symlink_to(slot_directory(1), target_is_directory=True)
        with self.assertRaises(UsageError):
            remove_slot(4)
        with patch("vibe_monitor.codex_usage.os.getuid", return_value=os.getuid() + 1):
            with self.assertRaises(UsageError):
                remove_slot(1)
        root = slot_directory(1).parent
        target = root.with_name("protected-accounts")
        root.rename(target)
        root.symlink_to(target, target_is_directory=True)
        with self.assertRaises(UsageError):
            remove_slot(1)
        self.assertTrue((target / "account-1/auth.json").is_file())

    def test_delete_requires_confirmation_and_cancel_preserves_login_and_name(self):
        save_slot_name(1, "工作")
        menu = CodexUsageMenu(Gtk, None)
        menu._delete(None, 1)
        dialog = menu._delete_dialog
        self.assertTrue(dialog.modal)
        self.assertEqual(Gtk.ResponseType.CANCEL, dialog.default_response)
        self.assertTrue((slot_directory(1) / "auth.json").is_file())
        dialog.response(Gtk.ResponseType.CANCEL)
        self.assertIsNone(menu._delete_dialog)
        self.assertEqual("工作", read_slot_name(1))
        self.assertEqual((1, 2, 3), saved_slots())

    def test_confirmed_delete_clears_cards_caches_and_reuses_slot_without_old_name(self):
        save_slot_name(1, "工作")
        menu = CodexUsageMenu(Gtk, None)
        snapshot = UsageSnapshot("test", "same", ("每周：剩余 98%",), datetime.now(), "pro")
        menu._snapshots = {1: snapshot, 2: snapshot}
        menu._errors[1] = "上次失败"
        menu._name_errors[1] = "上次名称失败"
        panel = menu.build_account_panel()
        menu._delete(None, 1)
        menu._delete_dialog.response(Gtk.ResponseType.OK)
        self.assertIsNone(menu._delete_dialog)
        self.assertEqual([2, 3], menu._slots)
        self.assertEqual(2, len(panel.get_children()))
        self.assertNotIn("重复登录", menu.menu.get_children()[0].label)
        for values in (menu._snapshots, menu._errors, menu._names, menu._name_errors):
            self.assertNotIn(1, values)
        with patch.object(menu, "_login") as login:
            menu._add_account()
        login.assert_called_once_with(None, 1)
        self.assertEqual("账户 1", menu._name(1))

    def test_delete_does_not_race_refresh_login_or_rename(self):
        menu = CodexUsageMenu(Gtk, None)
        menu._busy[1] = threading.Event()
        menu._render()
        card = menu.build_account_panel().children[0]
        delete = next(button for button in card.children[1].children if button.label == "删除账号…")
        self.assertFalse(delete.sensitive)
        menu._delete(None, 1)
        self.assertIsNone(menu._delete_dialog)
        menu._busy.clear()
        menu._delete(None, 1)
        dialog = menu._delete_dialog
        with patch.object(menu, "_run") as run:
            menu._login(None, 1)
        run.assert_not_called()
        with patch.object(menu, "_login") as login:
            menu._add_account()
        login.assert_not_called()
        menu._rename(None, 1)
        self.assertIsNone(menu._rename_dialog)
        menu._busy[1] = threading.Event()
        dialog.response(Gtk.ResponseType.OK)
        self.assertIs(dialog, menu._delete_dialog)
        self.assertTrue((slot_directory(1) / "auth.json").is_file())
        self.assertIn("正在刷新", dialog.content.children[-1].label)
        menu._busy.clear()
        dialog.response(Gtk.ResponseType.OK)
        self.assertFalse(slot_directory(1).exists())

    def test_delete_error_is_visible_and_keeps_dialog_open(self):
        menu = CodexUsageMenu(Gtk, None)
        menu._delete(None, 1)
        dialog = menu._delete_dialog
        with patch("vibe_monitor.codex_usage_menu.remove_slot", side_effect=OSError("SECRET")):
            dialog.response(Gtk.ResponseType.OK)
        self.assertIs(dialog, menu._delete_dialog)
        self.assertEqual((1, 2, 3), saved_slots())
        self.assertIn("删除未完成", dialog.content.children[-1].label)
        self.assertNotIn("SECRET", dialog.content.children[-1].label)
        dialog.response(Gtk.ResponseType.CANCEL)

    def test_multiple_quota_windows_and_buckets_keep_percentages_without_reset_times(self):
        menu = CodexUsageMenu(Gtk, None)
        lines = quota_lines({"rateLimitsByLimitId": {
            "codex": {"primary": WEEK, "secondary": {
                "usedPercent": 72, "windowDurationMins": 300}},
            "extra": {"limitName": "Extra", "primary": {
                "usedPercent": 12.5, "windowDurationMins": 300}},
        }})
        menu._snapshots[1] = UsageSnapshot("test", "a", lines, datetime.now())
        menu._render()
        item = menu.menu.get_children()[0]
        self.assertEqual("账户 1 · 套餐未知 · 5 小时剩余 28% / Extra · 5 小时剩余 87.5%", item.label)
        self.assertTrue(set(lines).issubset({child.label for child in item.submenu.get_children()}))

    def test_pro_shows_weekly_allowance_and_keeps_model_limits_in_details_only(self):
        now = datetime.now(timezone.utc)
        short = {"usedPercent": 72, "windowDurationMins": 300}
        data = {"rateLimitsByLimitId": {
            "codex": {"primary": short, "secondary": {**WEEK, "resetsAt": (now + timedelta(hours=84)).timestamp()}},
            "model": {"limitName": "Extra", "primary": {**short, "usedPercent": 13}},
        }}
        menu = CodexUsageMenu(Gtk, None)
        panel = menu.build_account_panel()

        def labels(widget):
            return [widget.label] + [text for child in getattr(widget, "children", ()) for text in labels(child)]

        for plan, tier in (("pro", "Pro 200"), ("prolite", "Pro 100"), ("promax", "Pro 500")):
            with self.subTest(plan=plan):
                menu._finished(1, UsageSnapshot("test", "a", quota_lines(data), now, plan, quota_windows(data)), None, False)
                item = menu._items[0]
                self.assertTrue(item.label.endswith(f"{tier} · 每周 余 98%\n预计已用 50% · 实际已用 2%"))
                self.assertIn(tier, labels(panel))
                details = [child.label for child in item.submenu.get_children()]
                self.assertTrue(any(line.startswith("Extra · 5 小时 · ") for line in details))
                self.assertFalse(any(line.startswith("5 小时") for line in details))
                self.assertIn("每周", labels(panel))
                self.assertIn("Extra · 5 小时", labels(panel))
                self.assertNotIn("5 小时", labels(panel))

    def test_pro_never_converts_a_short_window_into_a_weekly_balance(self):
        menu = CodexUsageMenu(Gtk, None)
        data = {"rateLimits": {"primary": {"usedPercent": 72, "windowDurationMins": 300}}}
        for windows in ((), quota_windows(data)):
            menu._finished(1, UsageSnapshot("test", "a", quota_lines(data), datetime.now(), "pro", windows), None, False)
            self.assertEqual("账户 1 · Pro 200 · 每周额度未知", menu._items[0].label)
            self.assertIn("每周额度未知", menu._slot_lines(1))
            self.assertFalse(any("28%" in line for line in menu._slot_lines(1)))

    def test_summary_uses_available_windows_and_preserves_unknown_restricted_and_busy_states(self):
        menu = CodexUsageMenu(Gtk, None)
        for result, expected in (
            ({}, "额度未知"),
            ({"rateLimits": {"primary": {**WEEK, "usedPercent": None}}}, "每周额度未知"),
            ({"rateLimits": {"primary": WEEK}}, "每周剩余 98%"),
            ({"rateLimits": {"primary": {"usedPercent": 2, "windowDurationMins": 900}}}, "15 小时剩余 98%"),
            ({"ordinaryUsageAllowed": False, "rateLimits": {"primary": WEEK}}, "套餐额度当前不可用"),
        ):
            with self.subTest(result=result):
                menu._snapshots[1] = UsageSnapshot("test", "a", quota_lines(result), datetime.now())
                menu._render()
                self.assertEqual(f"账户 1 · 套餐未知 · {expected}", menu.menu.get_children()[0].label)
        menu._busy[1] = threading.Event()
        menu._render()
        self.assertEqual("账户 1 · 套餐未知 · 更新中…", menu.menu.get_children()[0].label)

    def test_refresh_keeps_other_main_menu_items_and_adapts_account_count(self):
        parent = Gtk.Menu()
        before, after = Gtk.MenuItem(label="状态"), Gtk.MenuItem(label="设置")
        parent.append(before)
        menu = CodexUsageMenu(Gtk, None, parent)
        parent.append(after)
        (slot_directory(2) / "auth.json").unlink()
        saved_account(4)
        saved_account(5)
        with patch.object(menu, "_run"):
            menu.refresh()
            menu.refresh()
        items = parent.get_children()
        self.assertIs(before, items[0])
        self.assertIs(after, items[-1])
        self.assertEqual([1, 3, 4, 5], menu._slots)
        self.assertEqual(7, len(items))
        self.assertEqual("", items[-2].label)

    def test_settings_controls_dispatch_manual_refresh_and_add_account(self):
        with patch.object(CodexUsageMenu, "_add_account") as add:
            menu = CodexUsageMenu(Gtk, None)
            actions = menu.build_management_controls().get_children()
            self.assertEqual(["添加账户…", "立即刷新额度"], [button.label for button in actions])
            with patch.object(menu, "refresh") as refresh:
                callback, args = actions[1].signals["clicked"]
                callback(actions[1], *args)
                refresh.assert_called_once_with()
            callback, args = actions[0].signals["clicked"]
            callback(actions[0], *args)
            add.assert_called_once_with(actions[0])

    def test_settings_controls_follow_busy_state_and_detach_when_settings_close(self):
        menu = CodexUsageMenu(Gtk, None)
        controls = menu.build_management_controls()
        add, refresh = controls.get_children()
        self.assertTrue(add.sensitive and refresh.sensitive)
        menu._busy = {slot: threading.Event() for slot in menu._slots}
        menu._logging_in = 1
        menu._render()
        self.assertFalse(add.sensitive or refresh.sensitive)
        menu._finished(1, None, "已取消", True)
        self.assertTrue(add.sensitive and refresh.sensitive)
        callback, args = controls.signals["destroy"]
        callback(controls, *args)
        self.assertIsNone(menu._management_controls)
        self.assertFalse(menu._closed)
        menu._render()
        reopened = menu.build_management_controls().get_children()
        self.assertIsNot(add, reopened[0])
        self.assertTrue(reopened[0].sensitive and reopened[1].sensitive)

    def test_progress_tick_moves_marker_without_fetching_or_closing_actions(self):
        now = datetime.now(timezone.utc)
        data = {"rateLimits": {"primary": {"windowDurationMins": 300, "usedPercent": 55,
                                            "resetsAt": (now + timedelta(hours=3)).timestamp()}}}
        menu = CodexUsageMenu(Gtk, None)
        panel = menu.build_account_panel()
        menu._snapshots[1] = UsageSnapshot("test", "a", quota_lines(data), now, "plus", quota_windows(data))
        with patch("vibe_monitor.codex_usage_menu.datetime") as clock, patch.object(menu, "refresh") as query:
            clock.now.return_value = now
            menu._render()
            self.assertIn("5h 余 45%\n预计已用 40% · 实际已用 55%", menu._items[0].label)
            self.assertTrue(any("超出预计 15 个百分点" in line for line in menu._slot_lines(1)))
            header, actions = panel.children[0].children[:2]
            self.assertTrue(actions.no_show_all)
            toggle = next(child for child in header.children if child.label == "•••")
            toggle.set_active(True)
            toggle.signals["toggled"][0](toggle)
            clock.now.return_value = now + timedelta(minutes=15)
            menu._update_progress()
            query.assert_not_called()
            self.assertFalse(panel.children[0].children[1].no_show_all)
            self.assertIn("预计已用 45% · 实际已用 55%", menu._items[0].label)
            self.assertTrue(any("超出预计 10 个百分点" in line for line in menu._slot_lines(1)))

    def test_initial_refresh_then_hourly_timer_and_close_cleanup(self):
        glib = Mock()
        glib.timeout_add_seconds.side_effect = [51, 52]
        menu = CodexUsageMenu(Gtk, glib)
        with patch.object(menu, "refresh", return_value=True) as refresh:
            menu.start()
            refresh.assert_called_once_with()
            hourly, local = glib.timeout_add_seconds.call_args_list
            self.assertEqual((3600, refresh), hourly.args)
            self.assertEqual((60, menu._update_progress), local.args)
            self.assertTrue(local.args[1]())
            refresh.assert_called_once_with()
            self.assertTrue(hourly.args[1]())
            self.assertEqual(2, refresh.call_count)
        menu.close()
        self.assertEqual([(51,), (52,)], [call.args for call in glib.source_remove.call_args_list])
        self.assertFalse(menu._update_progress())
        self.assertFalse(menu.refresh())

    def test_unreadable_name_is_visible_and_does_not_hide_account(self):
        prepare_directory(slot_directory(1))
        (slot_directory(1) / "display-name.txt").write_bytes(b"\xff")
        menu = CodexUsageMenu(Gtk, None)
        self.assertEqual("账户 1", menu._name(1))
        self.assertTrue(any("名称读取失败" in line for line in menu._slot_lines(1, in_settings=True)))

    def test_failed_refresh_hides_old_percent_and_marks_last_success(self):
        menu = CodexUsageMenu(Gtk, None)
        menu._snapshots[1] = UsageSnapshot("test", "a", ("每周：剩余 98%",), datetime.now())
        menu._finished(1, None, "请求失败", False)
        labels = menu._slot_lines(1)
        self.assertIn("请求失败", labels)
        self.assertTrue(any("当前额度未知" in label for label in labels))
        self.assertFalse(any("98%" in label for label in labels))
        self.assertEqual("账户 1 · 套餐未知 · 额度未知", menu.menu.get_children()[0].label)

    def test_plan_is_never_inferred_from_name_or_quota(self):
        save_slot_name(1, "Pro 工作")
        menu = CodexUsageMenu(Gtk, None)
        for plan, expected in ((None, "套餐未知"), ("plus", "Plus"), ("pro", "Pro 200"),
                               ("prolite", "Pro 100"), ("promax", "Pro 500")):
            with self.subTest(plan=plan):
                menu._snapshots[1] = UsageSnapshot("test", "a", ("每周：剩余 100%",), datetime.now(), plan)
                menu._render()
                self.assertEqual(f"Pro 工作 · {expected} · 每周剩余 100%", menu.menu.get_children()[0].label)

    def test_quota_times_use_utc8_across_date_boundary_in_menu_and_cards(self):
        instant = datetime(2026, 10, 14, 20, 5, 6, tzinfo=timezone.utc)
        payload = {"rateLimits": {"primary": {**WEEK, "resetsAt": instant.timestamp()}}}
        menu = CodexUsageMenu(Gtk, None)
        panel = menu.build_account_panel()
        snapshot = UsageSnapshot("test", "a", quota_lines(payload), instant, "prolite", quota_windows(payload))
        menu._finished(1, snapshot, None, False)
        expected_update = "更新：10-15 04:05:06 UTC+8"
        expected_reset = "10-15 04:05 UTC+8 重置"
        self.assertIn(expected_update, menu._slot_lines(1))
        self.assertIn(expected_reset, snapshot.lines[0])

        def labels(widget):
            return [widget.label] + [s for child in getattr(widget, "children", ()) for s in labels(child)]

        self.assertIn(expected_update, labels(panel))
        self.assertIn(expected_reset, labels(panel))
        self.assertIn("Pro 100", labels(panel))
        menu._finished(1, None, "请求失败", False)
        self.assertIn("上次成功：10-15 04:05 UTC+8（当前额度未知）", menu._slot_lines(1))

    def test_settings_panel_tracks_completion_errors_recovery_and_close(self):
        menu = CodexUsageMenu(Gtk, None)
        panel = menu.build_account_panel()
        payload = {"rateLimits": {"primary": WEEK}}
        snapshot = UsageSnapshot("te***@example.com", "a", quota_lines(payload), datetime.now(),
                                 "pro", quota_windows(payload))

        def descendants(widget):
            yield widget
            for child in getattr(widget, "children", ()):
                yield from descendants(child)

        def bars():
            return [w.fraction for w in descendants(panel) if isinstance(w, ProgressBar)]

        self.assertEqual([], bars())
        menu._finished(1, snapshot, None, False)
        self.assertEqual([0.02], bars())
        self.assertIn("Pro 200", [w.label for w in descendants(panel)])
        menu._busy[1] = threading.Event()
        menu._render()
        self.assertEqual([], bars())
        menu._finished(1, None, "请求失败", False)
        self.assertEqual([], bars())
        labels = [w.label for w in descendants(panel)]
        self.assertIn("请求失败", labels)
        self.assertFalse(any("98%" in label for label in labels))
        menu._finished(1, snapshot, None, False)
        self.assertEqual([0.02], bars())
        panel.destroy()
        self.assertIsNone(menu._account_panel)
        self.assertFalse(menu._closed)
        menu._render()
        panel = menu.build_account_panel()
        self.assertEqual([0.02], bars())

    def test_panel_does_not_draw_unknown_or_restricted_quota_as_available(self):
        menu = CodexUsageMenu(Gtk, None)
        panel = menu.build_account_panel()
        def bars(widget):
            return ([widget.fraction] if isinstance(widget, ProgressBar) else []) + [
                v for child in getattr(widget, "children", ()) for v in bars(child)]
        for extra, used, expected in (({}, None, []), ({}, 100, [1]), ({}, 0, [0]),
                                     ({"ordinaryUsageAllowed": False}, 1, [])):
            payload = {**extra, "rateLimits": {"primary": {**WEEK, "usedPercent": used}}}
            menu._finished(1, UsageSnapshot("test", "a", quota_lines(payload), datetime.now(),
                           "plus", quota_windows(payload)), None, False)
            self.assertEqual(expected, bars(panel))

    def test_duplicate_accounts_are_identified_by_backend_id(self):
        menu = CodexUsageMenu(Gtk, None)
        snapshot = UsageSnapshot("test", "same-account", ("每周：剩余 98%",), datetime.now())
        menu._snapshots = {1:snapshot, 2:snapshot}
        menu._render()
        self.assertEqual(2, sum("相同账户" in line for slot in (1, 2) for line in menu._slot_lines(slot)))
        self.assertTrue(all("重复登录" in item.label for item in menu.menu.get_children()[:2]))

    def test_refresh_does_not_overlap_login_or_other_requests(self):
        menu = CodexUsageMenu(Gtk, None)
        menu._busy[2] = threading.Event()
        with patch.object(menu, "_run") as run:
            self.assertTrue(menu.refresh())
            self.assertEqual([1,3], [call.args[0] for call in run.call_args_list])

    def test_late_login_url_cannot_replace_another_slots_dialog(self):
        menu = CodexUsageMenu(Gtk, None)
        menu._dialog = object()
        menu._dialog_slot = 2
        self.assertFalse(menu._show_url(1, "https://auth.openai.com/old-login"))

    def test_second_login_waits_until_cancellation_has_finished(self):
        menu = CodexUsageMenu(Gtk, None)
        menu._logging_in = 1
        with patch.object(menu, "_run") as run:
            menu._login(None, 2)
        run.assert_not_called()


class AdaptiveAccountTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {"VIBE_MONITOR_STATE_DIR": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def test_empty_monitor_has_no_placeholder_or_separator_and_settings_can_add_accounts(self):
        menu = CodexUsageMenu(Gtk, None)
        self.assertEqual([], menu._slots)
        self.assertEqual([], menu.menu.get_children())
        actions = menu.build_management_controls().get_children()
        self.assertTrue(actions[0].sensitive)
        self.assertEqual("添加账户…", actions[0].label)
        with patch.object(menu, "_run") as run:
            menu.refresh()
        run.assert_not_called()

    def test_only_login_stores_appear_empty_and_named_directories_do_not(self):
        saved_account(1)
        prepare_directory(slot_directory(2))
        save_slot_name(3, "没有登录的名称")
        self.assertEqual((1,), saved_slots())
        menu = CodexUsageMenu(Gtk, None)
        self.assertEqual([1], menu._slots)

    def test_more_than_three_accounts_are_loaded_and_refreshed(self):
        for slot in (1, 2, 4, 7, 12):
            saved_account(slot)
            save_slot_name(slot, f"自定义 {slot}")
        menu = CodexUsageMenu(Gtk, None)
        self.assertEqual([1, 2, 4, 7, 12], menu._slots)
        self.assertEqual("自定义 12", menu._name(12))
        with patch.object(menu, "_run") as run:
            menu.refresh()
        self.assertEqual([1, 2, 4, 7, 12], [call.args[0] for call in run.call_args_list])

    def test_adding_fifth_account_preserves_existing_stores(self):
        for slot in range(1, 5):
            saved_account(slot)
        menu = CodexUsageMenu(Gtk, None)
        with patch.object(menu, "_login") as login:
            menu._add_account()
        login.assert_called_once_with(None, 5)
        self.assertEqual((1, 2, 3, 4), saved_slots())
        for slot in range(1, 5):
            self.assertEqual(b"synthetic opaque credentials", (slot_directory(slot) / "auth.json").read_bytes())

    def test_cancelled_new_login_removes_pending_row_and_keeps_saved_name(self):
        saved_account(1)
        save_slot_name(1, "主力")
        save_slot_name(2, "备用")
        menu = CodexUsageMenu(Gtk, None)
        menu._slots.append(2)
        menu._busy[2] = threading.Event()
        menu._logging_in = 2
        menu._finished(2, None, "登录已取消", True)
        self.assertEqual([1], menu._slots)
        self.assertEqual("主力", menu._name(1))
        with patch.object(menu, "_login") as login:
            menu._add_account()
        login.assert_called_once_with(None, 2)
        self.assertEqual("备用", menu._name(2))

    def test_discovery_failure_is_visible_and_keeps_existing_accounts(self):
        saved_account(1)
        menu = CodexUsageMenu(Gtk, None)
        with patch("vibe_monitor.codex_usage_menu.saved_slots", side_effect=PermissionError):
            menu._sync_slots()
            menu._render()
        self.assertEqual([1], menu._slots)
        self.assertIn("账户列表读取失败", menu._accounts_error)


if __name__ == "__main__":
    unittest.main()
