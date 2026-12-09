from __future__ import annotations

import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from vibe_monitor.notifiers.base import NotificationError
from vibe_monitor.notifiers.feishu import FeishuNotifier
from vibe_monitor.notifiers.feishu_worktrees import orca_worktree_names, sync_worktree_chat_name
import test_worktree_groups as groups


class OrcaNamesTests(unittest.TestCase):
    def invoke(self, rows, **overrides):
        result = {"worktrees": rows, "truncated": False, **overrides}
        output = json.dumps({"ok": True, "result": result})
        with patch("vibe_monitor.notifiers.feishu_worktrees.shutil.which", return_value="/bin/orca-ide"), \
                patch("vibe_monitor.notifiers.feishu_worktrees.subprocess.run", return_value=SimpleNamespace(
                    stdout=output, returncode=0)) as run:
            names = orca_worktree_names()
            self.assertEqual(["/bin/orca-ide", "worktree", "list", "--json"], run.call_args.args[0])
            self.assertEqual(5, run.call_args.kwargs["timeout"])
            return names

    def test_only_local_linked_worktrees_have_names(self):
        row = dict(hostId="local", isMainWorktree=False, path="/tmp/worktree", displayName="新名字")
        self.assertEqual({"/tmp/worktree": "新名字"}, self.invoke([
            row, {**row, "path": "/tmp/main", "isMainWorktree": True},
            {**row, "path": "/tmp/remote", "hostId": "remote"},
            {**row, "path": "relative"}, {**row, "displayName": " "}, None,
        ]))

    def test_incomplete_or_ambiguous_names_are_rejected(self):
        row = dict(hostId="local", isMainWorktree=False, path="/tmp/worktree", displayName="Name")
        with self.assertRaisesRegex(NotificationError, "incomplete"):
            self.invoke([row], truncated=True)
        with self.assertRaisesRegex(NotificationError, "ambiguous"):
            self.invoke([row, row])

    def test_missing_orca_never_launches_the_screen_reader(self):
        with patch("vibe_monitor.notifiers.feishu_worktrees.shutil.which", return_value=None), \
                patch.object(Path, "is_file", return_value=False), \
                patch("vibe_monitor.notifiers.feishu_worktrees.subprocess.run") as run:
            self.assertEqual({}, orca_worktree_names())
            run.assert_not_called()

    def test_failure_is_visible_without_disclosing_cli_output(self):
        for value in ["[]", "not-json", '{"ok":false,"error":"private-token"}']:
            with self.subTest(value=value), patch("vibe_monitor.notifiers.feishu_worktrees.shutil.which", return_value="orca-ide"), \
                    patch("vibe_monitor.notifiers.feishu_worktrees.subprocess.run", return_value=SimpleNamespace(
                        stdout=value, returncode=0)):
                with self.assertRaises(NotificationError) as error:
                    orca_worktree_names()
                self.assertNotIn("private-token", str(error.exception))
        with patch("vibe_monitor.notifiers.feishu_worktrees.shutil.which", return_value="orca-ide"), \
                patch("vibe_monitor.notifiers.feishu_worktrees.subprocess.run", side_effect=subprocess.TimeoutExpired("orca-ide", 5)):
            with self.assertRaisesRegex(NotificationError, "TimeoutExpired"):
                orca_worktree_names()


class ChatNameTests(unittest.TestCase):
    setUp = groups.WorktreeChatApiTests.setUp
    request = groups.WorktreeChatApiTests.request

    def test_rename_updates_only_name_and_keeps_chat(self):
        self.details.update(description=self.marker, name="Old")
        self.assertTrue(sync_worktree_chat_name(self.client, self.config, self.root, "oc_created", "新名字"))
        update = self.calls[-1]
        self.assertEqual("PUT", update.http_method.name)
        self.assertEqual("/open-apis/im/v1/chats/oc_created", update.uri)
        self.assertEqual({"name": "新名字 · AI 通知"}, update.body)
        self.assertFalse(any(call.http_method.name == "POST" for call in self.calls))

    def test_manual_route_wrong_marker_and_changed_owner_never_renamed(self):
        for marker in (None, "manual", "Vibe Monitor worktree " + "a" * 64):
            self.details.update(description=marker)
            self.assertFalse(sync_worktree_chat_name(self.client, self.config, self.root, "oc_created", "New"))
        self.assertTrue(all(call.http_method.name == "GET" for call in self.calls))
        self.details.update(description=self.marker, owner_id="ou_other")
        with self.assertRaisesRegex(NotificationError, "owner changed"):
            sync_worktree_chat_name(self.client, self.config, self.root, "oc_created", "New")

    def test_same_name_needs_no_write_and_long_names_are_bounded(self):
        self.details.update(description=self.marker, name="New · AI 通知")
        sync_worktree_chat_name(self.client, self.config, self.root, "oc_created", "  New\n")
        self.assertEqual(1, len(self.calls))
        sync_worktree_chat_name(self.client, self.config, self.root, "oc_created", "长名字 " * 50)
        self.assertLessEqual(len(self.calls[-1].body["name"]), 60)
        self.assertNotIn("\n", self.calls[-1].body["name"])


class NameSyncRoutingTests(unittest.TestCase):
    git = groups.WorktreeGroupTests.git
    notifier = groups.WorktreeGroupTests.notifier
    factory = groups.WorktreeGroupTests.factory
    event = groups.WorktreeGroupTests.event

    def test_display_rename_keeps_route_and_quote_identity(self):
        notifier = self.notifier()
        notifier.send(self.event())
        bridge = notifier._provider_notifiers["claude"]._reply_bridges["claude"]
        before = bridge._bindings.copy()
        with patch("vibe_monitor.notifiers.feishu.orca_worktree_names", return_value={str(self.worktree): "Renamed"}) as names, \
                patch("vibe_monitor.notifiers.feishu.sync_worktree_chat_name", return_value=True) as rename:
            notifier._sync_worktree_names()
            notifier._sync_worktree_names()
            rename.assert_called_once()
            self.assertEqual((self.worktree, "oc_worktree", "Renamed"), rename.call_args.args[-3:])
            names.return_value = {str(self.worktree): "Renamed again"}
            notifier._sync_worktree_names()
            self.assertEqual(2, rename.call_count)
        self.assertEqual(before, bridge._bindings)
        self.assertEqual("oc_worktree", notifier._config.project_chat(str(self.child)))
        self.creator.assert_called_once()

    def test_background_name_failure_does_not_break_notifications_or_retry_success(self):
        notifier = self.notifier()
        notifier.send(self.event())
        with patch("vibe_monitor.notifiers.feishu.orca_worktree_names", return_value={str(self.worktree): "Renamed"}), \
                patch("vibe_monitor.notifiers.feishu.sync_worktree_chat_name", side_effect=NotificationError("missing scope")):
            with patch.object(notifier, "_name_sync_stop") as stop:
                stop.wait.side_effect = [False, True]
                stop.is_set.return_value = False
                with self.assertLogs(level="WARNING"):
                    self.run_sync(notifier)
            self.assertEqual({}, notifier._synced_worktree_names)
            notifier.send(self.event())
            self.assertEqual("oc_worktree", self.channels["cli_claude"].sent[-1][0])
    def setUp(self):
        groups.WorktreeGroupTests.setUp(self)
        self.run_sync = FeishuNotifier._run_name_sync
        # The normal thread waits 30s; these checks explicitly call one pass.
        self.enterContext(patch("vibe_monitor.notifiers.feishu.FeishuNotifier._run_name_sync"))


if __name__ == "__main__":
    unittest.main()
