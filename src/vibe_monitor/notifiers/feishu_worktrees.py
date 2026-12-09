"""Create private chats for registered worktrees of configured Feishu projects."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from ..config import FeishuConfig, git_worktree_roots, project_routing_keys
from .base import NotificationError

_MAX_BOTS_PER_INVITATION = 5

def orca_worktree_names(*, main_projects: set[Path] | None = None) -> dict[str, str]:
    """Read local Orca display names; never launch Orca or mutate a checkout."""
    executable = shutil.which("orca-ide")
    if executable is None:
        candidate = Path.home() / ".local/bin/orca-ide"
        executable = str(candidate) if candidate.is_file() else None
    if executable is None:
        if main_projects is not None:
            raise NotificationError("Orca project inventory unavailable")
        return {}
    # Bare `orca` on Linux is the GNOME screen reader, not this CLI.
    try:
        result = subprocess.run(
            [executable, "worktree", "list", "--json"],
            capture_output=True, text=True, timeout=5,
        )
        payload = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        raise NotificationError(f"Orca worktree names unavailable ({type(error).__name__})") from error
    data = payload.get("result", {}) if isinstance(payload, dict) else {}
    if (result.returncode or not isinstance(payload, dict) or payload.get("ok") is not True or not isinstance(data, dict)
            or data.get("truncated") is not False or not isinstance(data.get("worktrees"), list)):
        raise NotificationError("Orca worktree names unavailable or incomplete; keeping existing group names")
    names = {}
    for item in data["worktrees"]:
        if not isinstance(item, dict) or item.get("hostId") != "local":
            continue
        path, name = item.get("path"), item.get("displayName")
        if not isinstance(path, str) or not Path(path).is_absolute():
            continue
        if item.get("isMainWorktree") is True and main_projects is not None:
            main_projects.add(Path(path).resolve())
        if item.get("isMainWorktree") is not False or not isinstance(name, str) or not name.strip():
            continue
        path = str(Path(path).resolve())
        if path in names:
            raise NotificationError("Orca returned ambiguous worktree names; keeping existing group names")
        names[path] = name
    return names


def worktree_chat_name(name: str) -> str:
    return " ".join(name.split())[:49] + " · AI 通知"


def sync_worktree_chat_name(client: Any, config: FeishuConfig, root: Path, chat_id: str, name: str) -> bool:
    """Rename only a chat we created for this exact directory, never a manual route."""
    details = _request(client, "GET", f"/open-apis/im/v1/chats/{chat_id}",
                       queries=(("user_id_type", "open_id"),))
    marker = "Vibe Monitor worktree " + project_routing_keys(str(root))[0]
    if details.get("description") != marker:
        return False
    if details.get("owner_id") not in config.allowed_operator_open_ids or details.get("chat_type") != "private":
        raise NotificationError("Worktree chat owner changed; group name was not updated")
    target = worktree_chat_name(name)
    if details.get("name") != target:
        _request(client, "PUT", f"/open-apis/im/v1/chats/{chat_id}", body={"name": target})
    return True


def worktree_needing_chat(config: FeishuConfig, keys: tuple[str, ...]) -> Path | None:
    if not config.auto_worktree_groups:
        return None
    routes = {project_routing_keys(route.path)[0]: route for route in config.projects}
    match = next((key for key in keys if key in routes), None)
    if match is None:
        return None
    parent = Path(routes[match].path).expanduser().resolve()
    roots = git_worktree_roots(str(parent))
    if not roots or not roots[0].is_relative_to(parent):
        return None  # An explicit worktree/subdirectory route already wins.
    for root in roots[1:]:
        key = project_routing_keys(str(root))[0]
        if root.is_dir() and key in keys and keys.index(key) < keys.index(match):
            return root
    return None


def _request(client: Any, method: str, uri: str, *, queries=(), body=None) -> dict:
    from lark_channel.core.enum import AccessTokenType, HttpMethod
    from lark_channel.core.model import BaseRequest

    request = (BaseRequest.builder().http_method(HttpMethod[method]).uri(uri)
               .token_types({AccessTokenType.TENANT}).queries(list(queries))
               .headers({"Content-Type": "application/json; charset=utf-8"})
               .body(body).build())
    response = client.request(request)
    if not response.success():
        # SDK error messages can contain IDs/URLs; only the operation and code
        # are needed to diagnose missing scopes or invalid group membership.
        raise NotificationError(f"Feishu worktree chat {method} failed (code {response.code})")
    payload = json.loads(response.raw.content)
    if not isinstance(payload.get("data"), dict):
        raise NotificationError("Feishu worktree chat response has no data")
    return payload["data"]


def project_bot_ids(config: FeishuConfig) -> tuple[str, ...]:
    return tuple(dict.fromkeys(bot.app_id for bot in config.bots if bot.app_id != config.app_id))


def invite_project_bots(client: Any, chat_id: str, bots: tuple[str, ...]) -> None:
    failures = []
    for start in range(0, len(bots), _MAX_BOTS_PER_INVITATION):
        batch = bots[start:start + _MAX_BOTS_PER_INVITATION]
        try:
            result = _request(client, "POST", f"/open-apis/im/v1/chats/{chat_id}/members",
                              queries=(("member_id_type", "app_id"),), body={"id_list": list(batch)})
        except NotificationError as error:
            failures.append(str(error))
            continue
        for field in ("invalid_id_list", "not_existed_id_list", "pending_approval_id_list"):
            if result.get(field) != []:
                failures.append(field)
    if failures:
        raise NotificationError(f"Feishu bot invitation incomplete ({', '.join(failures)})", retryable=True)


def ensure_worktree_chat(client: Any, config: FeishuConfig, root: Path) -> str:
    """Reuse our exact marker after a crash; never identify a group by its name."""
    operators = tuple(dict.fromkeys(config.allowed_operator_open_ids))
    if not operators:
        raise NotificationError("Worktree groups require a configured human operator")
    bots = project_bot_ids(config)
    key = project_routing_keys(str(root))[0]
    marker = f"Vibe Monitor worktree {key}"
    matches = []
    page_token = ""
    while True:
        data = _request(client, "GET", "/open-apis/im/v1/chats", queries=(
            ("page_size", "100"), ("page_token", page_token),
        ))
        matches.extend(item["chat_id"] for item in data.get("items", [])
                       if item.get("description") == marker)
        if not data.get("has_more"):
            break
        token = data.get("page_token")
        if not token or token == page_token:
            raise NotificationError("Feishu worktree chat list has an invalid page token")
        page_token = token
    if len(matches) > 1:
        raise NotificationError("Multiple Feishu chats claim this worktree; configure its chat explicitly")
    if matches:
        chat_id = matches[0]
    else:
        # Feishu's UUID de-duplicates concurrent creates for ten hours. The
        # description lookup above also covers a later retry after a crash.
        data = _request(client, "POST", "/open-apis/im/v1/chats", queries=(
            ("user_id_type", "open_id"), ("set_bot_manager", "true"),
            ("uuid", str(uuid5(NAMESPACE_URL, f"{config.app_id}:{marker}"))),
        ), body={
            "name": worktree_chat_name(root.name),
            "description": marker,
            "owner_id": operators[0], "user_id_list": list(operators),
            "bot_id_list": list(bots[:_MAX_BOTS_PER_INVITATION]), "chat_mode": "group", "chat_type": "private",
            "group_message_type": "chat", "join_message_visibility": "not_anyone",
            "leave_message_visibility": "not_anyone",
        })
        chat_id = data.get("chat_id")
    if not isinstance(chat_id, str) or not chat_id.startswith("oc_"):
        raise NotificationError("Feishu did not return a worktree chat ID")
    details = _request(client, "GET", f"/open-apis/im/v1/chats/{chat_id}",
                       queries=(("user_id_type", "open_id"),))
    if (details.get("owner_id") not in operators or details.get("chat_type") != "private"
            or int(details.get("user_count", 0)) < len(operators)):
        raise NotificationError("Worktree chat owner or membership is incomplete; route not enabled")
    # A total bot count can include unrelated apps. Confirm the exact requested IDs,
    # including when recovering a previously created chat after an interrupted save.
    invite_project_bots(client, chat_id, bots)
    return chat_id
