import os
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from vibe_monitor.notifiers.base import NotificationError
from vibe_monitor.notifiers.feishu_discovery import discover_group_roots, registered_worktrees
from vibe_monitor.config import FeishuBotConfig, FeishuProjectConfig, save_config
from vibe_monitor.notifiers.feishu_worktrees import ensure_worktree_chat, invite_project_bots
from test_feishu_routing import routing_config
import test_worktree_groups as groups


class ProjectDiscoveryTests(unittest.TestCase):
    def test_baseline_restart_offline_additions_and_partial_failure(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, VIBE_MONITOR_STATE_DIR=folder):
            config = routing_config()
            old, a, b = (Path(folder) / name for name in ('old', 'first', 'second'))
            for root in (old, a, b):
                root.mkdir()
            invited = []
            def provision(root):
                if root == a:
                    raise NotificationError("temporarily unavailable")
                invited.append(root)
            discover_group_roots(config, "orca", {old}, provision)
            with self.assertLogs(level="WARNING"):
                discover_group_roots(config, "orca", {old, a, b}, provision)
            discover_group_roots(config, "orca", {old, a, b}, invited.append)
            discover_group_roots(config, "orca", {old, a, b}, invited.append)
            self.assertEqual([b, a], invited)

    def test_partial_or_pending_invitation_is_not_success(self):
        for field in ("invalid_id_list", "not_existed_id_list", "pending_approval_id_list"):
            reply = dict(invalid_id_list=[], not_existed_id_list=[], pending_approval_id_list=[])
            reply[field] = ["cli_claude"]
            with patch("vibe_monitor.notifiers.feishu_worktrees._request", return_value=reply) as request:
                with self.assertRaisesRegex(NotificationError, field):
                    invite_project_bots(Mock(), "oc_group", ("cli_codex", "cli_claude"))
                self.assertEqual(["cli_codex", "cli_claude"], request.call_args.kwargs["body"]["id_list"])

    def test_create_and_invite_seven_bots_with_five_per_request(self):
        config = replace(routing_config(), bots=tuple(FeishuBotConfig(str(i), f"cli_{i}", "secret")
                                                     for i in range(7)))
        accepted = dict(invalid_id_list=[], not_existed_id_list=[], pending_approval_id_list=[])
        responses = [{"items": []}, {"chat_id": "oc_all"},
                     {"owner_id": config.allowed_operator_open_ids[0], "chat_type": "private",
                      "user_count": "1", "bot_count": "6"}, accepted, accepted]
        with patch("vibe_monitor.notifiers.feishu_worktrees._request", side_effect=responses) as request:
            self.assertEqual("oc_all", ensure_worktree_chat(Mock(), config, Path("/project")))
        create = request.call_args_list[1].kwargs["body"]
        batches = [c.kwargs["body"]["id_list"] for c in request.call_args_list[-2:]]
        self.assertEqual(create["bot_id_list"], batches[0])
        self.assertEqual([5, 2], list(map(len, batches)))
        self.assertEqual([bot.app_id for bot in config.bots], batches[0] + batches[1])

    def test_second_batch_is_invited_when_the_first_has_a_pending_app(self):
        ok = dict(invalid_id_list=[], not_existed_id_list=[], pending_approval_id_list=[])
        bots = tuple(f"cli_{i}" for i in range(7))
        with patch("vibe_monitor.notifiers.feishu_worktrees._request",
                   side_effect=[{**ok, "pending_approval_id_list": [bots[0]]}, ok]) as request:
            with self.assertRaisesRegex(NotificationError, "pending_approval"):
                invite_project_bots(Mock(), "oc_group", bots)
        self.assertEqual(list(bots[5:]), request.call_args.kwargs["body"]["id_list"])


class GroupSyncTests(unittest.TestCase):
    setUp = groups.WorktreeGroupTests.setUp
    git = groups.WorktreeGroupTests.git
    factory = groups.WorktreeGroupTests.factory
    notifier = groups.WorktreeGroupTests.notifier

    def test_new_git_and_orca_projects_create_without_a_notification(self):
        n = self.notifier()
        self.assertIn(self.worktree, registered_worktrees(self.config))
        new_project = self.folder / "New Orca project"
        new_project.mkdir()
        mains = set()
        def inventory(*, main_projects):
            main_projects.update(mains)
            return {}
        with patch("vibe_monitor.notifiers.feishu.orca_worktree_names", side_effect=inventory), \
             patch("vibe_monitor.notifiers.feishu.invite_project_bots") as invite:
            self.creator.side_effect = ["oc_new_worktree", "oc_new_main"]
            n._sync_worktree_names()
            self.creator.assert_not_called()
            linked = self.folder / "another tree"
            self.git(self.main, "worktree", "add", "--detach", "-q", str(linked))
            mains.add(new_project)
            n._sync_worktree_names()
            n._sync_worktree_names()
            self.assertEqual([linked, new_project], [call.args[-1] for call in self.creator.call_args_list])
            self.assertEqual("oc_new_worktree", n._config.project_chat(str(linked)))
            self.assertEqual("oc_new_main", n._config.project_chat(str(new_project)))
            self.assertEqual(1, invite.call_count)

    def test_failed_invitation_retries_and_success_is_cached(self):
        n = self.notifier()
        with patch("vibe_monitor.notifiers.feishu.invite_project_bots", side_effect=[NotificationError("pending"), None]) as invite:
            with self.assertLogs(level="WARNING"):
                n._invite_bots("oc_group")
            n._invite_bots("oc_group")
            n._invite_bots("oc_group")
            self.assertEqual(2, invite.call_count)

    def test_new_manual_group_without_orca_invited_once_across_paths(self):
        n = self.notifier()
        routes = self.config.projects + tuple(FeishuProjectConfig(str(self.folder / name), "oc_manual")
                                             for name in ("A", "B"))
        cfg = replace(self.config, projects=routes)
        save_config(replace(self.original, notifications=replace(self.original.notifications, feishu=cfg)), self.path)
        with patch("vibe_monitor.notifiers.feishu.orca_worktree_names", side_effect=NotificationError("offline")), \
             patch("vibe_monitor.notifiers.feishu.invite_project_bots") as invite:
            for _ in range(2):
                with self.assertRaisesRegex(NotificationError, "offline"):
                    n._sync_worktree_names()
        self.assertCountEqual(["oc_manual", "oc_main"], [call.args[1] for call in invite.call_args_list])
        self.assertEqual("oc_manual", n._config.project_chat(str(self.folder / "B")))

    def test_first_notification_can_precede_next_orca_scan(self):
        n = self.notifier()
        project = self.folder / "new main"
        project.mkdir()
        discover_group_roots(self.config, "orca", set(), self.fail)
        with patch("vibe_monitor.notifiers.feishu_discovery.orca_worktree_names",
                   side_effect=lambda *, main_projects: main_projects.add(project)):
            n.send(groups.WorktreeGroupTests.event(self, path=project))
        self.creator.assert_called_once()
        self.assertEqual("oc_worktree", self.channels["cli_claude"].sent[0][0])
