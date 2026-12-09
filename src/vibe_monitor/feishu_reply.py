"""Exact Feishu quote targets shared by the Codex and Claude reply transports."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any, Callable
from uuid import UUID

from .config import project_routing_keys
from .model import AgentEvent, EventType, REPLY_EVENTS
from .paths import state_dir


class ReplyError(RuntimeError):
    """An error safe to display in the project group."""


def session_id(value: object) -> str:
    try:
        return str(UUID(str(value)))
    except ValueError as error:
        raise ReplyError("这条通知没有可接续的会话 ID。") from error


class FeishuReplyBridge:
    """One bot's exact quote targets and sender checks; no prompt text is saved."""

    def __init__(
        self, project: str | None, chat_id: str | None, app_id: str, operators: tuple[str, ...],
        *, chat_ids: tuple[str, ...] = (), allow_dm: bool = False, path: Path | None = None,
        provider: str, submit: Callable[[str, str, str, str], None],
    ) -> None:
        if provider not in {"codex", "claude"}:
            raise ValueError("Unsupported reply provider")
        self.provider = provider
        self.label = {"codex": "Codex", "claude": "Claude"}[provider]
        self.project = Path(project).expanduser().resolve() if project else None
        self.project_key = project_routing_keys(str(self.project))[0] if self.project else None
        self.chat_id = chat_id
        self.chat_ids = (chat_id,) if self.project and chat_id else tuple(dict.fromkeys(chat_ids))
        self.allow_dm = allow_dm and self.project is None
        self.operators = operators
        self.path = path or state_dir() / f"{provider}-reply-bindings.json"
        self._submit = submit
        self._lock = threading.RLock()
        self._scope = [app_id]
        self._bindings: dict[str, list[Any]] = {}
        self._attempted: dict[str, float] = {}
        if self.path.is_symlink():
            raise ReplyError("飞书回复状态文件不能是符号链接。")
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                scope = raw["scope"]
                if scope == self._scope or (isinstance(scope, list) and len(scope) == 3 and scope[0] == app_id):
                    for key, value in raw["bindings"].items():
                        # Preserve existing single-project notifications when
                        # enabling all projects; never infer another thread.
                        if len(scope) == 3:
                            if len(value) != 2:
                                raise ValueError("Invalid legacy binding")
                            value = [*value, scope[1], scope[2], "group"]
                        if (len(value) != 5 or not isinstance(value[2], str)
                                or not value[2].startswith("oc_")
                                or not isinstance(value[3], str) or len(value[3]) != 64
                                or any(char not in "0123456789abcdef" for char in value[3])
                                or value[4] not in {"group", "p2p"}):
                            raise ValueError("Invalid reply binding")
                        self._bindings[str(key)] = [session_id(value[0]), float(value[1]), *value[2:]]
                    self._attempted = {str(k): float(v) for k, v in raw["attempted"].items()}
            except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
                raise ReplyError("飞书回复状态文件损坏，回复入口未启用。") from error

    def eligible(self, event: AgentEvent, chat_id: str | None) -> bool:
        try:
            session_id(event.session_id)
        except ReplyError:
            return False
        return (
            event.provider == self.provider
            and event.event_type in (REPLY_EVENTS if self.provider == "claude" else {EventType.RUN_COMPLETED})
            and (chat_id in self.chat_ids or (chat_id is None and self.allow_dm))
            and bool(event.project)
            and Path(event.project).is_absolute()
            and (self.project is None or Path(event.project).resolve().is_relative_to(self.project))
            and not event.metadata.get("session_id_inferred")
        )

    def bind(
        self, message_id: str, thread_id: str, *, chat_id: str | None = None,
        project_key: str | None = None, chat_type: str = "group",
    ) -> None:
        thread_id = session_id(thread_id)
        if not message_id:
            raise ReplyError("飞书未返回通知 ID，无法关联回复。")
        chat_id = chat_id or self.chat_id
        project_key = project_key or self.project_key
        if (not isinstance(chat_id, str) or not chat_id.startswith("oc_")
                or not isinstance(project_key, str) or len(project_key) != 64
                or any(char not in "0123456789abcdef" for char in project_key)
                or chat_type not in {"group", "p2p"}):
            raise ReplyError("缺少通知的准确群聊或项目关联，回复入口未建立。")
        with self._lock:
            self._bindings[message_id] = [thread_id, time.time(), chat_id, project_key, chat_type]
            self._save()

    def copy_binding(self, message_id: str, source_id: str) -> None:
        """Let error feedback reference the same target as the quoted notification."""
        with self._lock:
            binding = self._bindings[source_id]
            self.bind(message_id, binding[0], chat_id=binding[2],
                      project_key=binding[3], chat_type=binding[4])

    def _save(self) -> None:
        # Keep quote bindings and deduplication records for this scope without
        # age/count eviction, so old notifications remain usable after restart.
        if self.path.parent.is_symlink() or self.path.is_symlink():
            raise ReplyError("飞书回复状态路径不能是符号链接。")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor, name = tempfile.mkstemp(prefix=f".{self.provider}-replies-", dir=self.path.parent)
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump({"scope": self._scope, "bindings": self._bindings,
                           "attempted": self._attempted}, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def accepts(self, message: Any) -> bool:
        """Check this bot's sender and destination before selecting a provider."""
        sender = getattr(message, "sender", None)
        chat_id = getattr(message, "chat_id", None)
        chat_type = getattr(message, "chat_type", None)
        allowed_chat = (
            chat_type == "group" and chat_id in self.chat_ids
            and getattr(message, "mentioned_bot", False)
        ) or (chat_type == "p2p" and self.allow_dm)
        return (allowed_chat and getattr(sender, "sender_type", None) == "user"
                and not getattr(sender, "is_bot", True)
                and getattr(sender, "open_id", None) in self.operators)

    @staticmethod
    def quoted_message_id(message: Any) -> str | None:
        raw = getattr(message, "raw", {})
        parent = getattr(message, "reply_to_message_id", None)
        if not parent and isinstance(raw, dict):
            # The SDK omits ReplyRef when parent_id == root_id (topic roots).
            parent = raw.get("parent_id") or raw.get("root_id")
        return parent if isinstance(parent, str) else None

    def has_quote(self, message: Any) -> bool:
        with self._lock:
            return self.quoted_message_id(message) in self._bindings

    def handle(self, message: Any) -> tuple[str, str | None] | None:
        """Return error text and its source binding ID; successful queueing is silent."""
        if not self.accepts(message):
            return None
        chat_id = getattr(message, "chat_id", None)
        chat_type = getattr(message, "chat_type", None)
        parent = self.quoted_message_id(message)
        text = getattr(message, "body_text", "").strip()
        if (getattr(message, "raw_content_type", "") not in {"text", "post"}
                or getattr(message, "resources", None) or not text or len(text) > 4000):
            return ("试用入口只接受 1–4000 字的文字回复，暂不接收附件。", None)
        message_id = getattr(message, "message_id", "")
        if not isinstance(message_id, str) or not message_id:
            return ("缺少飞书消息 ID，消息未提交。", None)
        with self._lock:
            binding = self._bindings.get(parent)
            if (not binding or binding[2] != chat_id or binding[4] != chat_type
                    or (self.project_key and binding[3] != self.project_key)):
                return (f"请引用回复已关联的 {self.label} 通知；这条消息没有对应会话。", None)
            thread_id = binding[0]
            if message_id in self._attempted:
                return ("这条飞书消息已处理过，不会重复提交；请在原对话查看状态。", parent)
            # Mark before RPC: a timeout must never cause automatic duplicate work.
            self._attempted[message_id] = time.time()
            try:
                self._save()
            except (OSError, ReplyError):
                return ("无法保存回复去重记录，消息未提交，请在电脑检查 Vibe Monitor。", None)
        try:
            self._submit(thread_id, binding[3], text, message_id)
        except ReplyError as error:
            return (str(error), parent)
        except OSError:
            return (f"无法连接本机 {self.label}，请在电脑上检查；消息不会自动重试。", parent)
        return None
