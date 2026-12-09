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
    account_key, account_root, collect_status_line, display_preferences_path, install_status_line, read_accounts,
    read_account_order, read_display_preferences, save_account_order, save_display_preferences,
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
        self.assertEqual('主力 · Ultra 5x（$100）',menu._title(accounts[first]))
        self.assertEqual('工作 · Ultra 20x（$200）',menu._title(accounts[second]))
        self.assertEqual(2,len(panel.get_children()))
        self.assertFalse(any('主力' in item.label for item in menu.menu.get_children()))
        menu._toggle_visibility(None,first)
        self.assertTrue(any('主力 · Ultra 5x（$100）' in item.label for item in menu.menu.get_children()))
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
        self.assertTrue(any('未标注' in line for line in menu._lines(menu._accounts[0])))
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
        self.assertTrue(any('读取失败' in line for line in menu._lines(menu._accounts[0])))
        save_display_preferences(key,'恢复','20x');menu.refresh()
        self.assertFalse(menu._display_errors)
        self.assertIn('恢复 · Ultra 20x（$200）',menu._items[0].label)

    def test_edit_dialog_saves_or_cancels_and_reports_save_failure(self):
        collect_status_line(self.payload(plan_tier='Google AI Ultra'))
        key=account_key('first@example.test');menu=AntigravityUsageMenu(Gtk,None)
        entry=Mock();entry.get_text.return_value='工作';choice=Mock();choice.get_active_id.return_value='20x'
        with patch.object(Gtk,'Entry',return_value=entry,create=True),patch.object(Gtk,'ComboBoxText',return_value=choice,create=True):
            menu._edit_account(None,key);dialog=menu._edit_dialog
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
            self.assertIn('工作 · Ultra 20x（$200）',menu._items[0].label)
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
