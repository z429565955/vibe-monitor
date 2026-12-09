from __future__ import annotations

import concurrent.futures
import asyncio
import logging
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from ..config import (
    FeishuConfig, FeishuProjectConfig, load_config, project_notification_keys,
    project_routing_keys, save_config,
)
from ..codex_reply import submit_codex_reply
from ..claude_channel import submit_claude_reply
from ..feishu_reply import FeishuReplyBridge, ReplyError
from .feishu_discovery import discover_group_roots, new_project_for_event, registered_worktrees
from .feishu_worktrees import (
    ensure_worktree_chat, invite_project_bots, orca_worktree_names, project_bot_ids, sync_worktree_chat_name,
    worktree_needing_chat,
)
from ..integrations.antigravity import recover_orca_stop_reply, recover_stop_reply
from ..model import AgentEvent, EventType, REPLY_EVENTS
from ..paths import state_dir
from .base import (
    BaseNotifier,
    NotificationError,
    format_event,
    needs_summary_attachment,
)
from .html_summary import format_html_summary_attachment


LOGGER = logging.getLogger(__name__)
ChannelFactory = Callable[[FeishuConfig], Any]
_ATTACHMENT_FALLBACK_SUMMARY_CHARACTERS = 500
_PROVIDER_STYLES = {
    "deepseek": ("🔵", "DeepSeek Harness", "blue"),
    "antigravity": ("🔷", "Antigravity", "blue"),
    "codex": ("🟦", "Codex", "blue"),
    "claude": ("🟧", "Claude", "orange"),
    "cursor": ("🟪", "Cursor", "purple"),
    "hermes": ("🟩", "Hermes", "green"),
    "devin": ("🟦", "Devin", "turquoise"),
}
_EVENT_LABELS = {
    EventType.RUN_STARTED: ("⏳ 进行中", "开始时间"),
    EventType.USER_ACTION_REQUIRED: ("🙋 待处理", "通知时间"),
    EventType.RUN_COMPLETED: ("✅ 已完成", "完成时间"),
    EventType.RUN_PROGRESS: ("📣 进度汇报", "汇报时间"),
    EventType.RUN_WAITING: ("⏳ 等待后续", "汇报时间"),
    EventType.REPLY_RECEIVED: ("💬 新回复", "回复时间"),
    EventType.RUN_FAILED: ("❌ 失败", "失败时间"),
    EventType.SESSION_IDLE: ("💤 空闲", "通知时间"),
}


class FeishuNotifier(BaseNotifier):
    """Send notifications and route ordinary replies to their original sessions."""

    def __init__(
        self,
        config: FeishuConfig,
        *,
        channel_factory: ChannelFactory | None = None,
        outbound_only: bool = False,
        reply_bridge: FeishuReplyBridge | None = None,
    ) -> None:
        if not config.app_id or not config.app_secret or not config.receive_id:
            raise ValueError("Feishu requires app_id, app_secret, and receive_id")
        self._config = config
        self._reply_bridges = {reply_bridge.provider: reply_bridge} if reply_bridge else {}
        for provider, enabled, submit in (
            ("codex", config.codex_reply_all_projects, submit_codex_reply),
            ("claude", config.claude_reply_default_enabled, submit_claude_reply),
        ):
            if not enabled or reply_bridge is not None:
                continue
            try:
                self._reply_bridges[provider] = FeishuReplyBridge(
                    None, None, config.app_id, config.allowed_operator_open_ids,
                    chat_ids=(config.receive_id,) if config.receive_id_type == "chat_id" else (),
                    allow_dm=config.receive_id_type != "chat_id",
                    path=state_dir() / f"{provider}-default-reply-bindings.json",
                    provider=provider, submit=submit,
                )
            except (ReplyError, OSError) as error:
                LOGGER.error("Default-bot %s Feishu replies disabled: %s", provider, error)
        self._channel_factory = channel_factory or (
            lambda channel_config: _create_channel(
                channel_config, outbound_only=outbound_only,
                # Default-bot providers share the same app, chats and operators.
                reply_bridge=next(iter(self._reply_bridges.values()), None),
            )
        )
        self._channel: Any | None = None
        self._antigravity_icon_key: str | None = None
        self._next_icon_attempt = 0.0
        self._icon_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._routing_lock = threading.Lock()
        self._name_sync_stop = threading.Event()
        self._name_sync_thread: threading.Thread | None = None
        self._synced_worktree_names: dict[tuple[str, str], str] = {}
        self._invited_chats: set[str] = set()
        self._invitation_lock = threading.Lock()
        self._closed = False
        self._start_error: str | None = None
        self._provider_notifiers = {}
        for bot in config.bots:
            bridge = None
            if bot.provider == "codex" and (config.codex_reply_project or config.codex_reply_all_projects):
                try:
                    bridge = FeishuReplyBridge(
                        None if config.codex_reply_all_projects else config.codex_reply_project,
                        None if config.codex_reply_all_projects else config.project_chat(config.codex_reply_project),
                        bot.app_id, config.codex_reply_operator_open_ids,
                        chat_ids=tuple(route.chat_id for route in config.projects),
                        provider="codex", submit=submit_codex_reply,
                    )
                except (ReplyError, OSError) as error:
                    LOGGER.error("Codex Feishu replies disabled: %s", error)
            if bot.provider == "claude" and (config.claude_reply_project or config.claude_reply_all_project_groups):
                try:
                    bridge = FeishuReplyBridge(
                        None if config.claude_reply_all_project_groups else config.claude_reply_project,
                        None if config.claude_reply_all_project_groups else config.project_chat(config.claude_reply_project),
                        bot.app_id, config.claude_reply_operator_open_ids,
                        chat_ids=tuple(route.chat_id for route in config.projects),
                        provider="claude", submit=submit_claude_reply,
                    )
                except (ReplyError, OSError) as error:
                    LOGGER.error("Claude Feishu replies disabled: %s", error)
            self._provider_notifiers[bot.provider] = FeishuNotifier(
                replace(
                    config, app_id=bot.app_id, app_secret=bot.app_secret,
                    bots=(), projects=(), auto_worktree_groups=False, allowed_operator_open_ids=(),
                    codex_reply_project=None, codex_reply_all_projects=False,
                    codex_reply_operator_open_ids=(),
                    claude_reply_project=None, claude_reply_all_project_groups=False,
                    claude_reply_default_enabled=False,
                    claude_reply_operator_open_ids=(),
                ),
                channel_factory=channel_factory,
                outbound_only=bridge is None, reply_bridge=bridge,
            )

    def start(self) -> None:
        for notifier in self._provider_notifiers.values():
            notifier.start()
        with self._lock:
            if self._thread is not None or self._closed:
                return
            try:
                channel = self._channel_factory(self._config)
                channel.on("cardAction", self._handle_card_action)
                if self._reply_bridges:
                    channel.on("message", self._handle_reply_message)
                self._channel = channel
            except Exception as error:
                self._start_error = self._redact(error)
                LOGGER.error("could not initialize Feishu channel: %s", self._start_error)
                return
            self._thread = threading.Thread(
                target=self._run_channel,
                name="vibe-monitor-feishu-channel",
                daemon=False,
            )
            self._thread.start()
            if self._config.auto_worktree_groups:
                self._name_sync_thread = threading.Thread(
                    target=self._run_name_sync, name="vibe-monitor-project-groups", daemon=True,
                )
                self._name_sync_thread.start()

    def close(self) -> bool:
        self._name_sync_stop.set()
        if self._name_sync_thread is not None:
            self._name_sync_thread.join(timeout=6.0)
        children_closed = [notifier.close() for notifier in self._provider_notifiers.values()]
        with self._lock:
            if self._closed:
                return True
            self._closed = True
            channel = self._channel
            thread = self._thread
        if channel is not None:
            try:
                channel.stop(join_timeout=5.0)
            except TypeError:
                channel.stop()
            except Exception as error:
                LOGGER.warning("Feishu channel stop failed: %s", self._redact(error))
        if thread is not None and thread.is_alive():
            thread.join(timeout=6.0)
        return ((thread is None or not thread.is_alive()) and all(children_closed)
                and (self._name_sync_thread is None or not self._name_sync_thread.is_alive()))

    def _run_name_sync(self) -> None:
        delay = 1
        while not self._name_sync_stop.wait(delay):
            if not self._channel_ready():
                continue
            delay = 30
            try:
                self._sync_worktree_names()
            except Exception as error:
                LOGGER.warning("Feishu project group sync failed: %s", self._redact(error))

    def _sync_worktree_names(self) -> None:
        with self._routing_lock:
            if not self._config.auto_worktree_groups or not self._channel_ready():
                return
            current = load_config().notifications.feishu
            if replace(current, projects=()) != replace(self._config, projects=()):
                raise NotificationError("Feishu settings changed; restart before syncing project groups")
            if current.projects != self._config.projects:
                self._enable_project_replies(current)
                self._config = current
        chats = {route.chat_id for route in current.projects}
        with self._invitation_lock:
            self._invited_chats.intersection_update(chats)
        for chat_id in sorted(chats):
            if self._name_sync_stop.is_set():
                return
            self._invite_bots(chat_id)
        discover_group_roots(current, "git", registered_worktrees(current), self._discover_worktree)
        main_projects: set[Path] = set()
        names = orca_worktree_names(main_projects=main_projects)
        discover_group_roots(current, "orca", main_projects, self._discover_project)
        # HTTP name changes must not hold up notification routing.
        for route in current.projects:
            if self._name_sync_stop.is_set():
                return
            path = str(Path(route.path).expanduser().resolve())
            name = names.get(path)
            key = (path, route.chat_id)
            if not name or self._synced_worktree_names.get(key) == name:
                continue
            try:
                sync_worktree_chat_name(self._channel.client, current, Path(path), route.chat_id, name)
            except Exception as error:
                LOGGER.warning("Worktree group name update failed: %s", self._redact(error))
            else:
                self._synced_worktree_names[key] = name

    def _invite_bots(self, chat_id: str) -> None:
        with self._invitation_lock:
            if chat_id in self._invited_chats or not self._channel_ready():
                return
            try:
                invite_project_bots(self._channel.client, chat_id, project_bot_ids(self._config))
            except Exception as error:
                # One unavailable app must not suppress another bot's notifications.
                LOGGER.warning("Feishu project bot invitation will retry for %s: %s", chat_id, self._redact(error))
            else:
                self._invited_chats.add(chat_id)

    def _discover_worktree(self, root: Path) -> None:
        self._project_chat(project_notification_keys(str(root)))
        if not any(Path(route.path).expanduser().resolve() == root for route in self._config.projects):
            raise NotificationError("Worktree route changed during discovery")

    def _discover_project(self, root: Path) -> None:
        self._project_chat(project_routing_keys(str(root)), main_project=root)

    def send(self, event: AgentEvent) -> None:
        keys = project_notification_keys(event.project)
        # Filter before group creation, provider routing and attachment upload.
        # Pending actions, failures and inbound replies use their existing paths.
        if event.event_type in REPLY_EVENTS and not self._config.completion_enabled_from_keys(keys):
            return
        if keys and self._config.auto_worktree_groups and self._config.project_chat_from_keys(keys) is None:
            try:
                newly_registered = new_project_for_event(self._config, keys)
            except (OSError, ValueError, NotificationError) as error:
                LOGGER.warning("Unable to check new Orca projects: %s", self._redact(error))
            else:
                if newly_registered is not None:
                    self._discover_project(newly_registered)
        chat_id = self._project_chat(keys)
        notifier = self
        if chat_id is not None:
            if self._config.auto_worktree_groups:
                self._invite_bots(chat_id)
            notifier = self._provider_notifiers.get(event.provider.strip().lower(), self)
        notifier._send_notification(event, chat_id=chat_id)

    def _project_chat(self, keys: tuple[str, ...], *, main_project: Path | None = None) -> str | None:
        # Notifications from several sessions can arrive together.
        with self._routing_lock:
            if self._closed:
                raise NotificationError("Feishu channel is shutting down")
            root = main_project or worktree_needing_chat(self._config, keys)
            if root is None:
                return self._config.project_chat_from_keys(keys)
            # Preserve settings edited since this daemon started. The final
            # compare-and-save also prevents overwriting a concurrent UI save.
            disk = load_config(apply_environment=False)
            current = load_config().notifications.feishu
            if replace(current, projects=()) != replace(self._config, projects=()):
                raise NotificationError("Feishu settings changed; restart the daemon before creating worktree groups")
            if main_project is not None:
                exact = any(project_routing_keys(route.path)[0] == keys[0] for route in current.projects)
                root = None if exact else main_project
            else:
                root = worktree_needing_chat(current, keys)
            if root is None:
                self._enable_project_replies(current)
                self._config = current
                return current.project_chat_from_keys(keys)
            if not self._channel_ready():
                raise NotificationError("Feishu is not ready to create a worktree group")
            chat_id = ensure_worktree_chat(self._channel.client, self._config, root)
            route = FeishuProjectConfig(str(root), chat_id)
            feishu = replace(disk.notifications.feishu, projects=disk.notifications.feishu.projects + (route,))
            save_config(replace(disk, notifications=replace(disk.notifications, feishu=feishu)), expected=disk)
            current = replace(current, projects=feishu.projects)
            self._enable_project_replies(current)
            self._config = current
            with self._invitation_lock:
                self._invited_chats.add(chat_id)
            return route.chat_id

    def _enable_project_replies(self, config: FeishuConfig) -> None:
        for notifier in self._provider_notifiers.values():
            chat_ids = []
            for bridge in notifier._reply_bridges.values():
                if bridge.project is None:
                    bridge.chat_ids = tuple(dict.fromkeys(route.chat_id for route in config.projects))
                chat_ids.extend(bridge.chat_ids)
            if notifier._channel is not None and chat_ids:
                notifier._channel.update_policy(group_policy="allowlist", group_allowlist=list(dict.fromkeys(chat_ids)))

    def _send_notification(self, event: AgentEvent, *, chat_id: str | None = None) -> None:
        notice = None
        if (self._config.include_summary and event.provider == "antigravity"
                and event.event_type is EventType.RUN_COMPLETED and event.metadata.get("source_event") == "Stop"):
            source = event.metadata.get("summary_source", "hook")
            if not event.summary:
                # Only the delivery worker waits for a flush. Hooks return promptly.
                for delay in (0, 0.2, 0.4):
                    if delay:
                        time.sleep(delay)
                    summary = recover_stop_reply(event)
                    if summary:
                        source = "delivery_transcript"
                        break
                if not summary:
                    summary = recover_orca_stop_reply(event)
                    source = "orca_completed_turn" if summary else "missing"
                event = replace(event, summary=summary)
            if not event.summary:
                notice = "未能读取 Antigravity 本轮的最终回复。"
            LOGGER.log(logging.INFO if event.summary else logging.WARNING,
                       "Antigravity stop %s at %s: hook=%s summary=%s characters=%d",
                       event.session_id, event.occurred_at, event.metadata.get("summary_lookup", "unknown"),
                       source, len(event.summary or ""))
        icon_key = self._antigravity_icon() if event.provider.lower() == "antigravity" else None
        message = format_event(
            event,
            include_summary=self._config.include_summary,
            project_basename_only=True,
        )
        rendered = f"{message.title}\n{message.body}"
        if self._config.include_summary and needs_summary_attachment(event, rendered):
            attachment = format_html_summary_attachment(event)
            try:
                self._send_payload(
                    {
                        "file": {
                            "source": attachment.content,
                            "file_name": attachment.filename,
                        }
                    },
                    chat_id=chat_id,
                    event=event,
                )
            except NotificationError as error:
                LOGGER.warning(
                    "Feishu HTML attachment failed; using a truncated preview: %s",
                    self._redact(error),
                )
                # Never follow a failed attachment with the complete summary:
                # Feishu's sender would split it into many chat messages. A
                # bounded preview keeps the notification useful without
                # flooding the conversation or claiming a file was attached.
                self._send_payload({
                    "card": _notification_card(
                        event,
                        summary=_attachment_summary_preview(event),
                        notice="HTML 附件未能送达，以下为摘要预览。",
                        icon_key=icon_key,
                    ),
                }, chat_id=chat_id, event=event)
                return

            # Send the notice only after Feishu has accepted the file message.
            # If this optional cue fails, the attachment is already visible;
            # retrying the whole event would duplicate the file.
            try:
                self._send_payload({
                    "card": _notification_card(
                        event, summary=None, notice="完整任务摘要已作为 HTML 附件发送。", icon_key=icon_key,
                    ),
                }, chat_id=chat_id, event=event)
            except NotificationError as error:
                LOGGER.warning(
                    "Feishu HTML attachment delivered without its notice: %s",
                    self._redact(error),
                )
            return
        self._send_payload({
            "card": _notification_card(
                event, summary=event.summary if self._config.include_summary else None, notice=notice, icon_key=icon_key,
            ),
        }, chat_id=chat_id, event=event)

    def _antigravity_icon(self) -> str | None:
        from lark_channel.channel.types import MediaSource

        # Feishu media keys belong to the sending app. Each routed notifier
        # therefore keeps its own key, including the default bot.
        with self._icon_lock:
            if self._antigravity_icon_key or time.monotonic() < self._next_icon_attempt:
                return self._antigravity_icon_key
            if not self._channel_ready():
                return None
            self._next_icon_attempt = time.monotonic() + 60
            path = Path(__file__).resolve().parents[1] / "assets" / "antigravity.png"
            async def upload() -> str:
                return await self._channel.upload_media(
                    MediaSource(kind="buffer", buffer=path.read_bytes()), kind="image",
                    file_name="antigravity.png",
                )

            task = upload()
            try:
                future = self._channel.schedule(task)
            except Exception:
                task.close()
                return None
            try:
                self._antigravity_icon_key = future.result(timeout=min(3, self._config.timeout_seconds))
            except Exception as error:
                future.cancel()
                LOGGER.warning("Antigravity card icon unavailable: %s", self._redact(error))
            return self._antigravity_icon_key


    def _run_channel(self) -> None:
        channel = self._channel
        if channel is None:
            return
        try:
            channel.start()
        except Exception as error:
            self._start_error = self._redact(error)
            if not self._closed:
                LOGGER.error("Feishu channel stopped: %s", self._start_error)

    def _channel_ready(self) -> bool:
        channel = self._channel
        if channel is None or self._closed:
            return False
        try:
            snapshot = channel.connection_snapshot()
            return bool(getattr(snapshot, "ready", False))
        except Exception:
            return bool(getattr(channel, "is_ready", False))

    def _send_payload(
        self, payload: Mapping[str, Any], *, chat_id: str | None = None,
        event: AgentEvent | None = None,
    ) -> Any:
        channel = self._channel
        if channel is None or not self._channel_ready():
            detail = self._start_error or "channel is not connected"
            raise NotificationError(
                f"Feishu notification unavailable: {detail}",
                retryable=True,
            )
        target_chat_id = chat_id or (
            self._config.receive_id if self._config.receive_id_type == "chat_id" else None
        )
        bridge = self._reply_bridges.get(event.provider) if event else None
        bind_reply = bool(bridge and event and bridge.eligible(event, target_chat_id))
        coroutine = channel.send(
            chat_id or self._config.receive_id,
            dict(payload),
            {"receive_id_type": "chat_id" if chat_id else self._config.receive_id_type},
        )
        try:
            future = channel.schedule(coroutine)
        except Exception as error:
            close_coroutine = getattr(coroutine, "close", None)
            if callable(close_coroutine):
                close_coroutine()
            raise NotificationError(
                f"Feishu notification failed: {self._redact(error)}",
                retryable=True,
            ) from error
        try:
            result = future.result(timeout=self._config.timeout_seconds)
        except concurrent.futures.TimeoutError as error:
            future.cancel()
            raise NotificationError(
                "Feishu notification timed out",
                retryable=True,
            ) from error
        except Exception as error:
            raise NotificationError(
                f"Feishu notification failed: {self._redact(error)}",
                retryable=True,
            ) from error
        if not bool(getattr(result, "success", False)):
            detail = self._redact(getattr(result, "error", None) or "request rejected")
            raise NotificationError(
                f"Feishu rejected the notification: {detail}",
                retryable=False,
            )
        if bind_reply:
            assert bridge is not None and event is not None
            try:
                raw = getattr(result, "raw", None)
                data = raw.get("data", {}) if isinstance(raw, dict) else {}
                delivered_chat = target_chat_id or (data.get("chat_id") if isinstance(data, dict) else None)
                bridge.bind(
                    str(getattr(result, "message_id", "") or ""), event.session_id,
                    chat_id=delivered_chat,
                    project_key=bridge.project_key or project_routing_keys(event.project)[0],
                    chat_type="group" if target_chat_id else "p2p",
                )
            except (ReplyError, OSError) as error:
                # Delivery already succeeded. A local binding error must not
                # duplicate a file or claim that its upload failed.
                LOGGER.error("Feishu notification delivered, but reply binding failed: %s", error)
        return result

    async def _handle_reply_message(self, message: Any) -> None:
        channel = self._channel
        bridges = [bridge for bridge in self._reply_bridges.values() if bridge.accepts(message)]
        if not bridges or channel is None:
            return
        matches = [bridge for bridge in bridges if bridge.has_quote(message)]
        bridge = None
        if len(matches) > 1:
            result = ("这条通知关联到多个 AI，无法确定原会话；请在电脑检查 Vibe Monitor。", None)
        elif matches or len(bridges) == 1:
            bridge = (matches or bridges)[0]
            result = await asyncio.to_thread(bridge.handle, message)
        else:
            labels = " 或 ".join(item.label for item in bridges)
            result = (f"请引用回复已关联的 {labels} 通知；这条消息没有对应会话。", None)
        if result is None:
            return
        text, source_id = result
        try:
            sent = await channel.reply(message, {"text": text})
            if not bool(getattr(sent, "success", False)):
                raise NotificationError("Feishu rejected reply error feedback", retryable=False)
            if source_id:
                assert bridge is not None
                bridge.copy_binding(str(getattr(sent, "message_id", "") or ""), source_id)
        except Exception as error:
            LOGGER.warning("could not report Feishu reply error: %s", self._redact(error))

    async def _handle_card_action(self, event: Any) -> None:
        # Old cards remain in chat history after the decision feature is removed.
        # Retire them visibly without forwarding any answer to an AI session.
        operator = str(getattr(getattr(event, "operator", None), "open_id", ""))
        if operator not in self._config.allowed_operator_open_ids:
            return
        value = getattr(getattr(event, "action", None), "value", None)
        if not isinstance(value, Mapping) or not isinstance(value.get("approval_id"), str):
            return
        channel = self._channel
        message_id = str(getattr(event, "message_id", ""))
        if channel is None or not message_id:
            return
        try:
            await channel.update_card(message_id, {
                "schema": "2.0",
                "header": {"title": {"tag": "plain_text", "content": "手机作答已停用"},
                           "template": "grey"},
                "body": {"elements": [{"tag": "div", "text": {
                    "tag": "plain_text",
                    "content": "此卡片不再接受选择或审批。请在原 AI 客户端处理待办。",
                }}]},
            })
        except Exception as error:
            LOGGER.warning("could not retire a legacy Feishu card: %s", self._redact(error))

    def _redact(self, value: Any) -> str:
        detail = str(value).strip() or type(value).__name__
        if self._config.app_secret:
            detail = detail.replace(self._config.app_secret, "<redacted>")
        for bot in self._config.bots:
            detail = detail.replace(bot.app_secret, "<redacted>")
        return detail


def _create_channel(
    config: FeishuConfig, *, outbound_only: bool = False, reply_bridge: FeishuReplyBridge | None = None,
) -> Any:
    from lark_channel import (
        FeishuChannel,
        InboundConfig,
        PolicyConfig,
        SecurityConfig,
        SafetyConfig,
        TextBatchConfig,
        ChatQueueConfig,
    )

    return FeishuChannel(
        app_id=config.app_id,
        app_secret=config.app_secret,
        domain=config.domain,
        # The SDK's webhook mode initializes its HTTPS sender without opening
        # a socket or HTTP server. The default bot and enabled reply bots use WebSocket connections.
        transport="webhook" if outbound_only else "ws",
        policy=PolicyConfig(
            dm_policy="disabled" if reply_bridge and not reply_bridge.allow_dm else "allowlist",
            group_policy="allowlist" if reply_bridge and reply_bridge.chat_ids else "disabled",
            group_allowlist=list(reply_bridge.chat_ids) if reply_bridge else None,
            allow_from=list(reply_bridge.operators if reply_bridge else config.allowed_operator_open_ids),
        ),
        inbound=InboundConfig(
            expand_merge_forward=False,
            fetch_interactive_card=False,
            include_raw=reply_bridge is not None,
            emit_raw_events=False,
        ),
        # Never merge replies to different Codex conversations in the same chat.
        safety=SafetyConfig(
            text_batch=TextBatchConfig(delay_ms=0, long_delay_ms=0, max_messages=1),
            chat_queue=ChatQueueConfig(merge_while_busy=False),
        ) if reply_bridge else SafetyConfig(),
        security=SecurityConfig(
            mode="strict",
            max_ws_fragment_parts=64,
            max_ws_fragment_bytes=2 * 1024 * 1024,
            max_concurrent_ws_handlers=32,
            resource_overflow_policy="drop",
        ),
    )


def _provider_header(provider: str, status: str, icon_key: str | None = None) -> dict[str, Any]:
    icon, name, template = _PROVIDER_STYLES.get(
        provider.strip().lower(), ("⬜", provider.strip().upper(), "grey"),
    )
    header = {
        "title": {"tag": "plain_text", "content": f"{name} · {status}" if icon_key else f"{icon} {name} · {status}"},
        "template": template,
    }
    if icon_key:
        header["icon"] = {"tag": "custom_icon", "img_key": icon_key}
    return header


def _notification_card(
    event: AgentEvent, *, summary: str | None, notice: str | None = None, icon_key: str | None = None,
) -> dict[str, Any]:
    status, time_label = _EVENT_LABELS[event.event_type]
    if (
        event.event_type is EventType.RUN_COMPLETED
        and event.provider.strip().lower() in {"claude", "codex", "devin", "antigravity", "deepseek"}
    ):
        status, time_label = "✅ 本轮结束", "回复时间"
    project = event.project.strip() if event.project else ""
    project = re.split(r"[/\\]", project.rstrip("/\\"))[-1] if project else ""
    try:
        occurred_at = datetime.fromisoformat(event.occurred_at).astimezone().strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    except ValueError:
        occurred_at = event.occurred_at
    details = [
        f"项目　{project}" if project else f"会话　{event.session_id}",
        f"{time_label}　{occurred_at}",
    ]
    elements: list[dict[str, Any]] = [
        {"tag": "div", "text": {"tag": "plain_text", "content": "\n".join(details)}},
    ]
    if event.event_type is EventType.USER_ACTION_REQUIRED:
        elements.append({"tag": "div", "text": {
            "tag": "plain_text", "content": "请在原 AI 客户端处理此待办；飞书回复不代替选择或审批。",
        }})
    if notice or (summary and summary.strip()):
        elements.append({"tag": "hr"})
    if notice:
        elements.append({"tag": "div", "text": {"tag": "plain_text", "content": notice}})
    if summary and summary.strip():
        elements.extend([
            {"tag": "markdown", "content": "**任务摘要**"},
            {"tag": "div", "text": {"tag": "plain_text", "content": summary.strip()}},
        ])
    return {
        "schema": "2.0",
        "config": {},
        "header": _provider_header(event.provider, status, icon_key),
        "body": {"elements": elements},
    }


def _attachment_summary_preview(event: AgentEvent) -> str:
    """Bound the summary when Feishu cannot deliver the HTML file."""

    summary = event.summary.strip() if event.summary else ""
    if len(summary) > _ATTACHMENT_FALLBACK_SUMMARY_CHARACTERS:
        summary = (
            summary[: _ATTACHMENT_FALLBACK_SUMMARY_CHARACTERS - 1].rstrip()
            + "…"
        )
    return summary
