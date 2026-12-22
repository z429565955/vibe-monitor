from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
from queue import SimpleQueue
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from vibe_monitor.antigravity_usage import (
    account_key, account_root, collect_status_line, display_preferences_path, install_status_line, read_accounts,
    has_removed_accounts, read_account_order, read_display_preferences, refresh_current_account,
    remove_account, save_account_order, save_display_preferences,
    status_line_problem, visibility_path,
)
from vibe_monitor.antigravity_usage_menu import AntigravityUsageMenu
from vibe_monitor.cli import main
from vibe_monitor.codex_usage import UsageError, read_slot_name, read_slot_order, save_slot_name, save_slot_order, slot_directory
from vibe_monitor.codex_usage_menu import CodexUsageMenu
from vibe_monitor.quota_preferences import read_hidden, save_hidden
from test_codex_usage import Gtk, MenuItem, saved_account


class QuotaTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"VIBE_MONITOR_STATE_DIR": str(self.root / "state")})
        env.start(); self.addCleanup(env.stop)
        self.now = datetime.now(timezone.utc)

    def payload(self, email="first@example.test", **extra):
        return {"email": email, "plan_tier": "Pro", "agent_state": "idle", "quota": {
            "3p-5h": {"remaining_fraction": 1, "reset_time": "1970-01-01T00:00:00Z"},
            "gemini-weekly": {"remaining_fraction": .975, "reset_time": "2026-12-02T04:00:00Z"},
            "gemini-5h": {"remaining_fraction": .25, "reset_time": "2026-11-25T09:00:00Z"},
        }, **extra}


class AntigravityQuotaTests(QuotaTestCase):
    def test_progress_matches_gemini_and_third_party_window_ids(self):
        collect_status_line(self.payload(quota={
            "gemini-5h": {"remaining_fraction": .72, "reset_in_seconds": 3*3600},
            "gemini-weekly": {"remaining_fraction": .38, "reset_in_seconds": 84*3600},
            "3p-5h": {"remaining_fraction": .31, "reset_in_seconds": 3600},
            "3p-weekly": {"remaining_fraction": .2, "reset_in_seconds": 42*3600},
        }), now=self.now)
        with patch("vibe_monitor.antigravity_usage_menu.datetime") as clock:
            clock.now.return_value = self.now
            menu = AntigravityUsageMenu(Gtk, None)
        self.assertIn("5h 预计 40% · 已用 28% · 余 72%\n每周 预计 50% · 已用 62% · 余 38%", menu._items[0].label)
        details = [child.label for child in menu._items[0].submenu.get_children()]
        self.assertIn("Gemini · 每周 · 剩余 38%\n预计已用 50% · 实际已用 62%", details)
        self.assertIn("第三方模型 · 5 小时 · 剩余 31%\n预计已用 80% · 实际已用 69%", details)
        self.assertIn("第三方模型 · 每周 · 剩余 20%\n预计已用 75% · 实际已用 80%", details)
        def descendants(widget):
            yield widget
            for child in getattr(widget, "children", []):
                yield from descendants(child)
        widgets = list(descendants(menu.build_account_panel()))
        self.assertEqual([.28, .62, .69, .8], [w.fraction for w in widgets if isinstance(w, Gtk.ProgressBar)])
        self.assertIn("低于预计 12 个百分点", [w.label for w in widgets])
        self.assertIn("超出预计 12 个百分点", [w.label for w in widgets])

    def test_weekly_data_survives_a_missing_or_disabled_five_hour_window(self):
        for extra, short in (({}, "额度未知"), ({"gemini-5h": {"disabled": True}}, "暂不可用")):
            with self.subTest(short=short):
                collect_status_line(self.payload(quota={
                    "gemini-weekly": {"remaining_fraction": .625},
                    "3p-weekly": {"remaining_fraction": .09}, **extra,
                }))
                menu = AntigravityUsageMenu(Gtk, None, extension_version=6)
                self.assertEqual(["Gemini Pro", f"5h {short}", "每周 预计 — · 已用 37.5% · 余 62.5%"],
                                 menu._items[0].label.splitlines())
                self.assertEqual(1, sum(item.submenu is not None for item in menu._items))
                menu.close()

    def test_five_hours_without_weekly_quota_keeps_missing_week_unknown(self):
        collect_status_line(self.payload(quota={"gemini-5h": {"remaining_fraction": 1}}))
        menu = AntigravityUsageMenu(Gtk, None)
        self.assertEqual("Gemini Pro\n5h 预计 — · 已用 0% · 余 100%\n每周 额度未知", menu._items[0].label)

    def test_already_loaded_single_bar_extensions_retain_their_native_format(self):
        collect_status_line(self.payload(plan_tier="Google AI Ultra"))
        save_display_preferences(account_key("first@example.test"), "工作", "20x")
        for version in (2, 3, 4, 5):
            with self.subTest(version=version):
                menu = AntigravityUsageMenu(Gtk, None, extension_version=version)
                title = "工作 · Ultra 20x · 5h "
                usage = "预计已用 — · 实际已用 75%"
                balance = "余 25% · 周余 97.5%"
                expected = usage + " · " + balance if version < 4 else balance + "\n" + usage
                self.assertEqual(title + expected, menu._items[0].label)
                menu.close()

    def test_collects_only_allowlisted_local_quota_fields(self):
        private = "PRIVATE-DO-NOT-STORE"
        data = self.payload(transcript_path=private, cwd=private, context_window={"remaining_percentage": 99},
                            token=private, conversation_id=private, model={"id": private})
        self.assertTrue(collect_status_line(data, now=self.now))
        path, = account_root().glob("account-*.json")
        self.assertNotIn(private, path.read_text())
        self.assertNotIn("context_window", path.read_text())
        self.assertEqual(0o600, path.stat().st_mode & 0o777)
        self.assertEqual(0o700, account_root().stat().st_mode & 0o777)
        accounts, errors = read_accounts()
        self.assertFalse(errors)
        self.assertEqual(["Gemini · 5 小时", "Gemini · 每周", "第三方模型 · 5 小时"],
                         [w.label for w in accounts[0].snapshot.windows])
        self.assertEqual([25, 97.5, 100], [w.remaining for w in accounts[0].snapshot.windows])
        self.assertIn("17:00 UTC+8", accounts[0].snapshot.windows[0].reset_text)
        self.assertEqual("重置时间未知", accounts[0].snapshot.windows[-1].reset_text)

    def test_never_turns_missing_invalid_or_disabled_quota_into_available(self):
        for fraction in (None, True, "1", -1, 1.2, float("inf"), float("nan")):
            data = self.payload(quota={"gemini-5h": {"remaining_fraction": fraction}})
            collect_status_line(data)
            window = read_accounts()[0][0].snapshot.windows[0]
            self.assertIsNone(window.remaining)
            self.assertEqual("额度未知", window.value_text)
        collect_status_line(self.payload(quota={"credits": {"remaining_amount": 12},
                                               "blocked": {"remaining_fraction": 1, "disabled": True}}))
        windows = {w.label: w for w in read_accounts()[0][0].snapshot.windows}
        self.assertEqual("剩余数量 12", windows["credits"].value_text)
        self.assertEqual("暂不可用", windows["blocked"].value_text)
        self.assertTrue(all(w.progress(self.now) is None for w in windows.values()))

    def test_multiple_accounts_keep_independent_snapshots_and_case_identity(self):
        collect_status_line(self.payload())
        collect_status_line(self.payload("second@example.test", quota={"gemini-5h": {"remaining_fraction": .8}}))
        collect_status_line(self.payload("FIRST@example.test"))
        accounts, errors = read_accounts()
        self.assertEqual(2, len(accounts));self.assertFalse(errors)
        self.assertEqual(2, len({a.key for a in accounts}))
        second = next(a for a in accounts if a.snapshot.account.startswith("second"))
        self.assertEqual(80, second.snapshot.windows[0].remaining)

    def test_unchanged_callbacks_are_coalesced_but_changes_are_immediate(self):
        self.assertTrue(collect_status_line(self.payload(), now=self.now))
        self.assertFalse(collect_status_line(self.payload(), now=self.now + timedelta(seconds=1)))
        self.assertTrue(collect_status_line(self.payload(), now=self.now + timedelta(seconds=61)))
        changed = self.payload(quota={"gemini-5h": {"remaining_fraction": .1}})
        self.assertTrue(collect_status_line(changed, now=self.now + timedelta(seconds=62)))

    def test_initialization_and_stale_exports_never_claim_current_usage(self):
        collect_status_line(self.payload(agent_state="initializing"), now=self.now)
        account = read_accounts()[0][0]
        self.assertIn("初始化", account.warning(self.now))
        collect_status_line(self.payload(), now=self.now)
        account = read_accounts()[0][0]
        self.assertIsNone(account.warning(self.now))
        self.assertIn("1 小时", account.warning(self.now + timedelta(hours=1)))
        self.assertIn("时间异常", account.warning(self.now - timedelta(hours=1)))

    def test_unknown_login_and_bad_payloads_do_not_create_accounts(self):
        self.assertFalse(collect_status_line({"agent_state": "initializing"}))
        self.assertFalse(account_root().exists())
        for bad in ([], self.payload(quota=[]), self.payload(quota={"g": []}), self.payload(email="bad")):
            with self.assertRaises(UsageError):collect_status_line(bad)
        self.assertFalse(account_root().exists())

    def test_malformed_cache_is_visible_and_another_account_stays_available(self):
        collect_status_line(self.payload())
        (account_root()/"account-broken.json").write_text('{broken')
        accounts, errors = read_accounts()
        self.assertEqual(1, len(accounts));self.assertEqual(1, len(errors))

    def test_cache_and_preferences_refuse_symlinks(self):
        account_root().mkdir(parents=True)
        target=self.root/"protected";target.write_text('do not touch')
        path=account_root()/f"account-{account_key('first@example.test')}.json"
        path.symlink_to(target)
        with self.assertRaises(UsageError):collect_status_line(self.payload())
        hidden=visibility_path(account_key('first@example.test'));hidden.symlink_to(target)
        with self.assertRaises(UsageError):save_hidden(hidden,True)
        with self.assertRaises(UsageError):read_hidden(hidden)
        self.assertEqual('do not touch',target.read_text())

    def test_official_settings_merge_is_idempotent_and_preserves_custom_commands(self):
        path=self.root/".gemini/antigravity-cli/settings.json";path.parent.mkdir(parents=True)
        original={"model":"keep-model","trustedWorkspaces":["/keep/worktree"]}
        path.write_text(json.dumps(original));path.chmod(0o640)
        self.assertTrue(install_status_line(home=self.root))
        self.assertFalse(install_status_line(home=self.root))
        self.assertIsNone(status_line_problem(home=self.root))
        data=json.loads(path.read_text());self.assertEqual(original,{k:v for k,v in data.items() if k!='statusLine'})
        self.assertTrue(data['statusLine']['stack_with_default']);self.assertEqual(0o640,path.stat().st_mode&0o777)
        data['statusLine']['command']='custom-renderer';path.write_text(json.dumps(data));before=path.read_bytes()
        with self.assertRaises(UsageError):install_status_line(home=self.root)
        self.assertEqual(before,path.read_bytes())
        self.assertIn('自定义状态栏',status_line_problem(home=self.root))

    def test_collector_command_keeps_stdout_empty_and_errors_private(self):
        for data, code in ((json.dumps(self.payload()),0),('PRIVATE-BROKEN-JSON',1)):
            out,err=io.StringIO(),io.StringIO()
            with patch('sys.stdin',io.StringIO(data)),redirect_stdout(out),redirect_stderr(err):
                self.assertEqual(code,main(['antigravity-usage']))
            self.assertEqual('',out.getvalue());self.assertNotIn('PRIVATE',err.getvalue())


class AntigravityRefreshTests(QuotaTestCase):
    def setUp(self):
        super().setUp()
        self.key = account_key("first@example.test")
        self.file = account_root() / f"account-{self.key}.json"
        collect_status_line(self.payload(plan_tier="Google AI Ultra"))
        save_display_preferences(self.key, "工作", "5x")
        self.login = b"Signed in as FIRST@example.test (Google OAuth).\n"
        self.usage = json.dumps({
            "status": "SUCCESS", "response": "PRIVATE", "command": {"name": "usage", "data": {
                "groups": [
                    {"buckets": [{"id": "gemini-5h", "remaining_fraction": .4},
                                 {"id": "gemini-weekly", "remaining_fraction": 0}]},
                    {"buckets": [{"id": "3p-weekly", "disabled": True},
                                 {"id": "3p-5h", "remaining_amount": 21}]},
                ]
            }}
        }).encode()
        self.enterContext(patch("vibe_monitor.antigravity_usage.shutil.which", return_value="/bin/agy"))
        self.run_cli = self.enterContext(patch("vibe_monitor.antigravity_usage.subprocess.run"))

    def replies(self, *outputs):
        self.run_cli.side_effect = [subprocess.CompletedProcess([], 0, output)
                                    if isinstance(output, bytes) else output for output in outputs]

    def test_manual_refresh_only_updates_verified_account_and_keeps_tier(self):
        collect_status_line(self.payload("other@example.test"))
        other = account_root() / f"account-{account_key('other@example.test')}.json"
        before = other.read_bytes()
        self.replies(self.login, self.usage, self.login.replace(b"FIRST", b"first"))
        self.assertEqual(self.key, refresh_current_account())
        self.assertEqual([["/bin/agy", "login", "--status"], ["/bin/agy", "usage", "--json"],
                          ["/bin/agy", "login", "--status"]], [c.args[0] for c in self.run_cli.call_args_list])
        for call in self.run_cli.call_args_list:
            self.assertEqual(subprocess.DEVNULL, call.kwargs["stdin"])
            self.assertGreater(call.kwargs["timeout"], 0)
        self.assertEqual(before, other.read_bytes())
        record = json.loads(self.file.read_text())
        self.assertNotIn("PRIVATE", self.file.read_text())
        self.assertEqual("Google AI Ultra", record["plan"])
        self.assertEqual(("工作", "5x"), read_display_preferences(self.key))
        self.assertEqual([40, 0, None, None], [w["remaining"] for w in record["windows"]])
        self.assertEqual(21, record["windows"][2]["amount"])
        self.assertTrue(record["windows"][3]["disabled"])
        self.replies(self.login, self.usage, self.login)
        refresh_current_account()
        self.assertNotEqual(record["received_at"], json.loads(self.file.read_text())["received_at"])

    def test_unknown_or_changed_login_never_guesses_identity(self):
        before = self.file.read_bytes()
        for outputs in [(b"Signed in via API key",), (b"PRIVATE@example.test",),
                        (self.login, self.usage, b"Signed in as other@example.test (Google OAuth).")]:
            self.replies(*outputs)
            with self.assertRaises(UsageError):
                refresh_current_account()
            self.assertEqual(before, self.file.read_bytes())
            self.assertEqual([self.file], list(account_root().glob("account-*.json")))

    def test_cli_failure_and_malformed_usage_preserve_snapshot(self):
        before = self.file.read_bytes()
        for output in (b"PRIVATE", b"{}", b"null", self.usage.replace(b"SUCCESS", b"ERROR"),
                       self.usage.replace(b"gemini-weekly", b"gemini-5h"), self.usage.replace(b"0.4", b"1.4"),
                       self.usage.replace(b'"groups":', b'"groups": [], "bad":'),
                       subprocess.CompletedProcess([], 1, b"PRIVATE"), subprocess.TimeoutExpired("PRIVATE", 15)):
            self.replies(self.login, output, self.login)
            with self.assertRaises(UsageError) as error:
                refresh_current_account()
            self.assertNotIn("PRIVATE", str(error.exception))
            self.assertEqual(before, self.file.read_bytes())
        with patch("vibe_monitor.antigravity_usage.shutil.which", return_value=None):
            with self.assertRaisesRegex(UsageError, "未找到"):
                refresh_current_account()

    def test_removal_purges_one_record_and_blocks_automatic_recreation(self):
        others = ["second@example.test", "third@example.test"]
        for email in others:
            collect_status_line(self.payload(email))
        a, b = map(account_key, others)
        save_account_order([b, self.key, a])
        save_hidden(visibility_path(self.key), True)
        save_hidden(visibility_path(a), True)
        untouched = {p: p.read_bytes() for p in account_root().iterdir() if a in p.name or b in p.name}
        remove_account(self.key)
        self.assertEqual((b, a), read_account_order())
        self.assertTrue(has_removed_accounts())
        self.assertFalse(collect_status_line(self.payload("FIRST@example.test")))
        self.replies(self.login)
        with self.assertRaisesRegex(UsageError, "已从列表移除"):
            refresh_current_account()
        self.assertEqual(1, self.run_cli.call_count)
        self.assertEqual(untouched, {p: p.read_bytes() for p in untouched})
        for path in (self.file, display_preferences_path(self.key), visibility_path(self.key)):
            self.assertFalse(path.exists())
        marker, = account_root().glob("removed-*.json")
        self.assertEqual({"removed": True}, json.loads(marker.read_text()))
        self.assertEqual(0o600, marker.stat().st_mode & 0o777)
        self.replies(self.login, b"{}", self.login)
        with self.assertRaises(UsageError):
            refresh_current_account(restore=True)
        self.assertTrue(has_removed_accounts())
        self.replies(self.login, self.usage, self.login)
        refresh_current_account(restore=True)
        self.assertFalse(has_removed_accounts())
        self.assertEqual(("", ""), read_display_preferences(self.key))
        self.assertTrue(self.file.exists())
        self.assertTrue(collect_status_line(self.payload()))

    def test_late_query_cannot_recreate_a_removed_card(self):
        def run(args, **_kwargs):
            if args[1] == "usage":
                remove_account(self.key)
                return subprocess.CompletedProcess(args, 0, self.usage)
            return subprocess.CompletedProcess(args, 0, self.login)
        self.run_cli.side_effect = run
        with self.assertRaisesRegex(UsageError, "已从列表移除"):
            refresh_current_account()
        self.assertFalse(self.file.exists())

    def test_restore_rejects_different_current_account_before_request(self):
        remove_account(self.key)
        self.replies(b"Signed in as other@example.test (Google OAuth).")
        with self.assertRaisesRegex(UsageError, "要重新添加"):
            refresh_current_account(restore=True)
        self.assertTrue(has_removed_accounts())
        self.assertEqual(([], []), read_accounts())
        self.assertEqual(1, self.run_cli.call_count)

    def test_bad_key_symlink_and_corrupt_order_never_remove_data(self):
        before = self.file.read_bytes()
        with self.assertRaises(ValueError):
            remove_account("../escape")
        link = visibility_path(self.key)
        link.symlink_to(self.file)
        with self.assertRaises(UsageError):
            remove_account(self.key)
        link.unlink()
        (account_root() / "display-order.json").write_text("bad")
        with self.assertRaises(UsageError):
            remove_account(self.key)
        self.assertEqual(before, self.file.read_bytes())
        self.assertEqual(("工作", "5x"), read_display_preferences(self.key))
        self.assertFalse(has_removed_accounts())

    def test_remove_dialog_requires_confirmation_even_when_hidden(self):
        menu = AntigravityUsageMenu(Gtk, None)
        panel = menu.build_account_panel()
        details = menu._items[0].submenu.get_children()
        self.assertTrue(all("activate" not in item.signals for item in details))
        actions = {item.label: item.signals["clicked"] for row in panel.children[0].children
                   for item in getattr(row, "children", []) if "clicked" in item.signals}
        self.assertEqual((menu._edit_account, (self.key,)), actions["名称与档位…"])
        self.assertEqual((menu._toggle_visibility, (self.key,)), actions["从顶栏隐藏"])
        self.assertEqual((menu._remove, (self.key,)), actions["从列表移除…"])
        menu._toggle_visibility(None, self.key)
        button = next(item for row in panel.children[0].children for item in getattr(row, "children", [])
                      if item.label == "从列表移除…")
        callback, args = button.signals["clicked"]
        callback(button, *args)
        self.assertEqual(Gtk.ResponseType.CANCEL, menu._edit_dialog.default_response)
        menu._edit_dialog.response(Gtk.ResponseType.CANCEL)
        self.assertTrue(self.file.exists())
        callback(button, *args)
        with patch("vibe_monitor.antigravity_usage_menu.remove_account", side_effect=OSError("PRIVATE")):
            menu._edit_dialog.response(Gtk.ResponseType.OK)
        self.assertNotIn("PRIVATE", menu._edit_dialog.content.children[-1].label)
        self.assertTrue(self.file.exists())
        menu._edit_dialog.response(Gtk.ResponseType.OK)
        self.assertFalse(menu._accounts)
        self.assertFalse(self.file.exists())
        self.run_cli.assert_not_called()

    def test_only_user_actions_query_and_repeated_clicks_share_one_request(self):
        pending = SimpleQueue()
        glib = Mock()
        glib.idle_add.side_effect = lambda *args: pending.put(args)
        menu = AntigravityUsageMenu(Gtk, glib)
        menu.refresh()
        menu._changed_refresh()
        menu._toggle_visibility(None, self.key)
        menu._toggle_visibility(None, self.key)
        self.run_cli.assert_not_called()
        self.replies(self.login, self.usage, self.login)
        menu.refresh_now()
        menu.refresh_now()
        self.assertTrue(menu._refreshing)
        callback, *args = pending.get(timeout=3)
        self.assertFalse(callback(*args))
        self.assertFalse(menu._refreshing)
        self.assertIn("5h 预计 — · 已用 60% · 余 40%\n每周 预计 — · 已用 100% · 余 0%", menu._items[0].label)
        self.assertEqual(3, self.run_cli.call_count)
        menu._changed_refresh()
        self.assertEqual(3, self.run_cli.call_count)
        self.replies(self.login, subprocess.TimeoutExpired("PRIVATE", 15))
        menu.refresh_now()
        callback, *args = pending.get(timeout=3)
        callback(*args)
        self.assertIn("超时", menu._refresh_error)
        self.assertIn("5h 预计 — · 已用 60% · 余 40%\n每周 预计 — · 已用 100% · 余 0%", menu._items[0].label)
        menu.close()
        menu.refresh_now()
        self.assertEqual(5, self.run_cli.call_count)


class QuotaVisibilityTests(QuotaTestCase):
    def test_codex_hiding_preserves_credentials_names_order_and_management_cards(self):
        for slot in (1,2,3):saved_account(slot)
        save_slot_name(2,'备用');save_slot_order([3,2,1])
        before={slot:(slot_directory(slot)/'auth.json').read_bytes() for slot in (1,2,3)}
        menu=CodexUsageMenu(Gtk,None);panel=menu.build_account_panel()
        menu._toggle_visibility(None,2)
        self.assertEqual(3,len(panel.get_children()))
        self.assertFalse(any('备用' in i.label for i in menu.menu.get_children()))
        self.assertTrue(any(i.label=='恢复显示' for i in panel.get_children()[1].children[1].children))
        reloaded=CodexUsageMenu(Gtk,None);self.assertIn(2,reloaded._hidden)
        reloaded._toggle_visibility(None,2)
        self.assertTrue(any('备用' in i.label for i in reloaded.menu.get_children()))
        self.assertEqual('备用',read_slot_name(2));self.assertEqual((3,2,1),read_slot_order())
        self.assertEqual(before,{slot:(slot_directory(slot)/'auth.json').read_bytes() for slot in (1,2,3)})

    def test_all_hidden_accounts_remain_recoverable(self):
        for slot in (1,2):saved_account(slot)
        menu=CodexUsageMenu(Gtk,None);panel=menu.build_account_panel()
        menu._toggle_visibility(None,1);menu._toggle_visibility(None,2)
        self.assertEqual([],menu.menu.get_children());self.assertEqual(2,len(panel.get_children()))
        menu._toggle_visibility(None,1);self.assertTrue(menu.menu.get_children())

    def test_hidden_preference_failures_are_visible_without_changing_visibility(self):
        saved_account(1);menu=CodexUsageMenu(Gtk,None)
        with patch('vibe_monitor.codex_usage_menu.save_hidden',side_effect=OSError('permission')):
            menu._toggle_visibility(None,1)
        self.assertNotIn(1,menu._hidden);self.assertIn(1,menu._visibility_errors)
        path=slot_directory(1)/'display-hidden.json';path.write_text('broken')
        menu._sync_slots();self.assertIn(1,menu._hidden);self.assertIn(1,menu._visibility_errors)

    def test_antigravity_hiding_and_reload_do_not_modify_other_accounts(self):
        collect_status_line(self.payload());collect_status_line(self.payload('second@example.test'))
        menu=AntigravityUsageMenu(Gtk,None);panel=menu.build_account_panel();key=account_key('first@example.test')
        before={p.name:p.read_bytes() for p in account_root().glob('account-*.json')}
        menu._toggle_visibility(None,key);self.assertEqual(2,len(panel.get_children()))
        self.assertEqual(1,len([i for i in menu.menu.get_children() if i.submenu]))
        restored=AntigravityUsageMenu(Gtk,None);self.assertIn(key,restored._hidden)
        restored._toggle_visibility(None,key);self.assertEqual(2,len([i for i in restored.menu.get_children() if i.submenu]))
        self.assertEqual(before,{p.name:p.read_bytes() for p in account_root().glob('account-*.json')})

    def test_shared_top_menu_order_survives_codex_count_changes(self):
        saved_account(1);collect_status_line(self.payload())
        parent=Gtk.Menu();parent.append(MenuItem('status'))
        codex=CodexUsageMenu(Gtk,None,parent);refresh=MenuItem('refresh');parent.append(refresh)
        anti=AntigravityUsageMenu(Gtk,None,parent,before_item=refresh)
        for action in (lambda:codex._toggle_visibility(None,1),lambda:codex._toggle_visibility(None,1)):
            action();anti.refresh();children=parent.get_children()
            self.assertIs(children[-1],refresh)
            ai=next(i for i in children if i.label.startswith('Gemini '))
            if 1 not in codex._hidden:self.assertLess(children.index(codex._items[0]),children.index(ai))

    def test_stale_values_do_not_render_current_percentage_bars(self):
        collect_status_line(self.payload(),now=self.now-timedelta(hours=2))
        menu=AntigravityUsageMenu(Gtk,None);panel=menu.build_account_panel()
        labels='\n'.join(item.label for item in menu.menu.get_children())
        self.assertIn('Gemini Pro\n5h 额度未知\n每周 额度未知',labels)
        self.assertNotIn('97.5%',labels)
        self.assertTrue(any('超过 1 小时' in item.label for item in menu._items[0].submenu.get_children()))
        def descendants(node):
            yield node
            for child in getattr(node, 'children', []):yield from descendants(child)
        self.assertFalse(any(isinstance(node,Gtk.ProgressBar) for node in descendants(panel)))

    def test_antigravity_top_menu_has_one_account_and_two_independent_periods(self):
        collect_status_line(self.payload(plan_tier='Google AI Ultra'))
        menu=AntigravityUsageMenu(Gtk,None)
        items=menu.menu.get_children()
        self.assertEqual('Gemini Ultra\n5h 预计 — · 已用 75% · 余 25%\n每周 预计 — · 已用 2.5% · 余 97.5%',items[0].label)
        self.assertEqual([],items[1:-1])
        self.assertTrue(all(item.sensitive for item in items))
        self.assertIsNotNone(items[0].submenu)
        details = items[0].submenu.get_children()
        self.assertTrue(all('activate' not in item.signals for item in details))
        self.assertTrue(all(item.label.startswith(('Gemini · ', '第三方模型 · ', '接收：'))
                            or '重置' in item.label for item in details))
        self.assertTrue(any('每周' in item.label for item in items[0].submenu.get_children()))
        self.assertTrue(any('第三方模型' in item.label for item in items[0].submenu.get_children()))


class AntigravityDisplayTests(QuotaTestCase):
    def test_names_and_manual_tiers_are_independent_and_survive_quota_exports(self):
        for email in ('first@example.test','second@example.test'):
            collect_status_line(self.payload(email,plan_tier='Google AI Ultra'))
        first,second=account_key('first@example.test'),account_key('second@example.test')
        before={p.name:p.read_bytes() for p in account_root().glob('account-*.json')}
        save_hidden(visibility_path(first),True)
        self.assertEqual(('主力','5x'),save_display_preferences(first,' 主力 ','5x'))
        save_display_preferences(second,'工作','20x')
        self.assertEqual(before,{p.name:p.read_bytes() for p in account_root().glob('account-*.json')})
        self.assertEqual(0o600,display_preferences_path(first).stat().st_mode&0o777)
        self.assertTrue(read_hidden(visibility_path(first)))
        collect_status_line(self.payload('FIRST@example.test',plan_tier='Google AI Ultra',quota={
            'gemini-5h':{'remaining_fraction':.1}}))
        menu=AntigravityUsageMenu(Gtk,None);panel=menu.build_account_panel()
        accounts={account.key:account for account in menu._accounts}
        self.assertEqual('主力 · Ultra 5x',menu._title(accounts[first]))
        self.assertEqual('工作 · Ultra 20x',menu._title(accounts[second]))
        self.assertEqual(2,len(panel.get_children()))
        self.assertFalse(any('主力' in item.label for item in menu.menu.get_children()))
        menu._toggle_visibility(None,first)
        self.assertTrue(any('主力 · Ultra 5x' in item.label for item in menu.menu.get_children()))
        self.assertEqual(('工作','20x'),read_display_preferences(second))
        save_display_preferences(first,'   ','')
        menu.refresh()
        self.assertEqual('Gemini Ultra',menu._title(accounts[first]))

    def test_invalid_display_preferences_preserve_existing_file_and_reject_symlinks(self):
        key=account_key('first@example.test')
        self.assertEqual(('',''),read_display_preferences(key))
        self.assertFalse(account_root().exists())
        save_display_preferences(key,'原名称','5x');before=display_preferences_path(key).read_bytes()
        for name,tier in (('字'*33,'5x'),('a\nb',''),('a\u202eb',''),(123,'5x'),('name','200'),('name',None)):
            with self.subTest(name=name,tier=tier),self.assertRaises(UsageError):
                save_display_preferences(key,name,tier)
            self.assertEqual(before,display_preferences_path(key).read_bytes())
        display_preferences_path(key).unlink()
        target=self.root/'untouched';target.write_text('private target')
        display_preferences_path(key).symlink_to(target)
        with self.assertRaises(UsageError):save_display_preferences(key,'new','20x')
        with self.assertRaises(UsageError):read_display_preferences(key)
        self.assertEqual('private target',target.read_text())
        with self.assertRaises(ValueError):save_display_preferences('../outside','new','20x')

    def test_tier_is_not_inferred_from_name_or_quota_and_does_not_override_non_ultra(self):
        collect_status_line(self.payload(plan_tier='Google AI Ultra'))
        key=account_key('first@example.test');save_display_preferences(key,'Ultra $200','')
        menu=AntigravityUsageMenu(Gtk,None)
        self.assertEqual('Ultra',menu._plan_label(menu._accounts[0]))
        self.assertTrue(any('未标注' in line for line in menu._lines(menu._accounts[0], in_settings=True)))
        save_display_preferences(key,'主力','20x')
        collect_status_line(self.payload(plan_tier='Pro'))
        menu.refresh()
        self.assertEqual('Pro',menu._plan_label(menu._accounts[0]))
        self.assertNotIn('$200',menu._items[0].label)

    def test_corrupt_preferences_are_visible_and_can_be_saved_again(self):
        collect_status_line(self.payload(plan_tier='Google AI Ultra'))
        key=account_key('first@example.test');save_display_preferences(key,'主力','5x')
        menu=AntigravityUsageMenu(Gtk,None)
        display_preferences_path(key).write_text('{bad')
        menu.refresh()
        self.assertIn(key,menu._display_errors)
        self.assertIn('主力',menu._items[0].label)
        self.assertTrue(any('读取失败' in line for line in menu._lines(menu._accounts[0], in_settings=True)))
        save_display_preferences(key,'恢复','20x');menu.refresh()
        self.assertFalse(menu._display_errors)
        self.assertIn('恢复 · Ultra 20x',menu._items[0].label)

    def test_edit_dialog_saves_or_cancels_and_reports_save_failure(self):
        collect_status_line(self.payload(plan_tier='Google AI Ultra'))
        key=account_key('first@example.test');menu=AntigravityUsageMenu(Gtk,None)
        entry=Mock();entry.get_text.return_value='工作';choice=Mock();choice.get_active_id.return_value='20x'
        with patch.object(Gtk,'Entry',return_value=entry,create=True),patch.object(Gtk,'ComboBoxText',return_value=choice,create=True):
            menu._edit_account(None,key);dialog=menu._edit_dialog
            self.assertEqual([("", "未标注"), ("5x", "Ultra 5x"), ("20x", "Ultra 20x")],
                             [call.args for call in choice.append.call_args_list])
            dialog.response(Gtk.ResponseType.CANCEL)
            self.assertIsNone(menu._edit_dialog);self.assertEqual(('',''),read_display_preferences(key))
            menu._edit_account(None,key);dialog=menu._edit_dialog
            menu._edit_account(None,key);self.assertIs(dialog,menu._edit_dialog)
            with patch('vibe_monitor.antigravity_usage_menu.save_display_preferences',side_effect=OSError('SECRET')):
                dialog.response(Gtk.ResponseType.OK)
            self.assertIs(dialog,menu._edit_dialog)
            self.assertIn('保存失败',dialog.content.children[-1].label)
            self.assertNotIn('SECRET',dialog.content.children[-1].label)
            dialog.response(Gtk.ResponseType.OK)
            self.assertIsNone(menu._edit_dialog)
            self.assertEqual(('工作','20x'),read_display_preferences(key))
            self.assertIn('工作 · Ultra 20x',menu._items[0].label)
            menu._edit_account(None,key);menu.close();self.assertIsNone(menu._edit_dialog)

    def test_display_preference_changes_use_the_existing_file_watch(self):
        menu=AntigravityUsageMenu(Gtk,Mock());menu.GLib.timeout_add.return_value=17
        file=Mock();file.get_basename.return_value='display-'+account_key('first@example.test')+'.json'
        menu._changed(None,file,None,None);menu._changed(None,file,None,None)
        menu.GLib.timeout_add.assert_called_once_with(250,menu._changed_refresh)


class AntigravityOrderTests(QuotaTestCase):
    def setUp(self):
        super().setUp()
        self.keys=[account_key(email) for email in ('first@example.test','second@example.test','third@example.test')]
        for email,name,tier in (('first@example.test','主力','5x'),('second@example.test','工作','20x'),('third@example.test','备用','')):
            collect_status_line(self.payload(email,plan_tier='Google AI Ultra'))
            save_display_preferences(account_key(email),name,tier)
        save_account_order(self.keys)

    def test_buttons_move_cards_and_menu_and_persist_without_changing_account_data(self):
        before={p.name:p.read_bytes() for p in account_root().glob('*.json') if p.name!='display-order.json'}
        menu=AntigravityUsageMenu(Gtk,None);panel=menu.build_account_panel()
        for _ in range(2):
            card=next(card for card in panel.children if card.children[0].children[0].label=='备用')
            button=next(w for w in card.children[0].children if w.label=='↑ 上移')
            callback,args=button.signals['clicked'];callback(button,*args)
        expected=[self.keys[2],self.keys[0],self.keys[1]]
        self.assertEqual(expected,[account.key for account in menu._accounts])
        self.assertEqual(['备用','主力','工作'],[card.children[0].children[0].label for card in panel.children])
        self.assertEqual(['备用','主力','工作'],[item.label.split(' · ')[0] for item in menu._items if item.submenu])
        self.assertEqual(tuple(expected),read_account_order())
        self.assertEqual(expected,[account.key for account in AntigravityUsageMenu(Gtk,None)._accounts])
        self.assertEqual(0o600,(account_root()/'display-order.json').stat().st_mode&0o777)
        self.assertEqual(before,{p.name:p.read_bytes() for p in account_root().glob('*.json') if p.name!='display-order.json'})

    def test_boundaries_single_account_and_open_editor_never_save_invalid_moves(self):
        menu=AntigravityUsageMenu(Gtk,None);panel=menu.build_account_panel()
        def enabled():
            return [[w.sensitive for w in card.children[0].children if w.label in ('↑ 上移','↓ 下移')]
                    for card in panel.children]
        self.assertEqual([[False,True],[True,True],[True,False]],enabled())
        with patch('vibe_monitor.antigravity_usage_menu.save_account_order') as save:
            menu._move(None,self.keys[0],-1);menu._move(None,self.keys[2],1)
            menu._move(None,account_key('missing@example.test'),1)
            menu._edit_dialog=Mock();menu._move(None,self.keys[0],1);menu._edit_dialog=None
            save.assert_not_called()
        menu._move(None,self.keys[0],1)
        self.assertEqual([self.keys[1],self.keys[0],self.keys[2]],[account.key for account in menu._accounts])
        for key in self.keys[1:]: (account_root()/f'account-{key}.json').unlink()
        menu.refresh();self.assertEqual([[False,False]],enabled())

    def test_new_exports_and_hidden_accounts_keep_their_stable_order(self):
        menu=AntigravityUsageMenu(Gtk,None)
        menu._toggle_visibility(None,self.keys[1])
        menu._move(None,self.keys[1],-1)
        self.assertEqual(['主力','备用'],[item.label.split(' · ')[0] for item in menu._items if item.submenu])
        menu._toggle_visibility(None,self.keys[1])
        self.assertEqual(['工作','主力','备用'],[item.label.split(' · ')[0] for item in menu._items if item.submenu])
        collect_status_line(self.payload('SECOND@example.test',plan_tier='Google AI Ultra'))
        collect_status_line(self.payload('new@example.test'))
        menu.refresh()
        self.assertEqual([self.keys[1],self.keys[0],self.keys[2],account_key('new@example.test')],
                         [account.key for account in menu._accounts])
        file=Mock();file.get_basename.return_value='display-order.json'
        menu.GLib=Mock();menu._changed(None,file,None,None)
        menu.GLib.timeout_add.assert_called_once_with(250,menu._changed_refresh)

    def test_save_failure_preserves_order_and_can_be_retried(self):
        menu=AntigravityUsageMenu(Gtk,None);panel=menu.build_account_panel()
        with patch('vibe_monitor.integration_setup.os.replace',side_effect=PermissionError('SECRET')):
            menu._move(None,self.keys[1],-1)
        self.assertEqual(self.keys,[account.key for account in menu._accounts])
        self.assertEqual(tuple(self.keys),read_account_order())
        self.assertIn('排序保存失败',panel.children[0].label)
        self.assertNotIn('SECRET',menu._items[0].label)
        self.assertFalse(list(account_root().glob('.display-order.json.*.tmp')))
        menu._move(None,self.keys[1],-1)
        self.assertEqual((self.keys[1],self.keys[0],self.keys[2]),read_account_order())
        self.assertIsNone(menu._order_error)

    def test_corrupt_order_keeps_last_known_order_and_cannot_overwrite_it(self):
        menu=AntigravityUsageMenu(Gtk,None);menu.build_account_panel()
        order_file=account_root()/'display-order.json'
        for raw in ('{bad','[]','{"order":[true]}','{"order":[[1]]}','{"order":["SECRET"]}'):
            order_file.write_text(raw);menu.refresh()
            self.assertEqual(self.keys,[account.key for account in menu._accounts])
            self.assertIn('排序格式异常',menu._items[0].label)
            self.assertNotIn('SECRET',menu._items[0].label)
            menu._move(None,self.keys[1],-1)
            self.assertEqual(raw,order_file.read_text())
        order_file.unlink();self.assertEqual((),read_account_order())
        menu.refresh();self.assertIsNone(menu._order_error)

    def test_order_rejects_invalid_keys_duplicates_and_symlinks(self):
        path=account_root()/'display-order.json';before=path.read_bytes()
        for keys in ([True],[1],[[1]],['../outside'],[self.keys[0]]*2):
            with self.subTest(keys=keys),self.assertRaises(UsageError):save_account_order(keys)
            self.assertEqual(before,path.read_bytes())
        target=account_root()/f'account-{self.keys[0]}.json';snapshot=target.read_bytes()
        path.unlink();path.symlink_to(target)
        with self.assertRaises(UsageError):read_account_order()
        with self.assertRaises(UsageError):save_account_order(self.keys)
        self.assertEqual(snapshot,target.read_bytes())
