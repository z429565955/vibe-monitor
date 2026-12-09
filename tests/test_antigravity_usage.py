from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from vibe_monitor.antigravity_usage import (
    account_key, account_root, collect_status_line, install_status_line, read_accounts, status_line_problem, visibility_path,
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
        self.assertIn('Gemini Pro · 5小时 未知 · 1周 未知',labels)
        self.assertNotIn('97.5%',labels)
        self.assertTrue(any('超过 1 小时' in item.label for item in menu._items[0].submenu.get_children()))
        def descendants(node):
            yield node
            for child in getattr(node, 'children', []):yield from descendants(child)
        self.assertFalse(any(isinstance(node,Gtk.ProgressBar) for node in descendants(panel)))

    def test_antigravity_top_menu_summarizes_account_and_quotas_in_one_row(self):
        collect_status_line(self.payload(plan_tier='Google AI Ultra'))
        menu=AntigravityUsageMenu(Gtk,None)
        items=menu.menu.get_children()
        self.assertEqual('Gemini Ultra · 5小时 25% · 1周 97.5%',items[0].label)
        self.assertEqual([],items[1:-1])
        self.assertTrue(all(item.sensitive for item in items))
        self.assertIsNotNone(items[0].submenu)
        self.assertEqual('账户：fi***@example.test',items[0].submenu.get_children()[0].label)
        self.assertTrue(any('每周' in item.label for item in items[0].submenu.get_children()))
        self.assertTrue(any('第三方模型' in item.label for item in items[0].submenu.get_children()))
