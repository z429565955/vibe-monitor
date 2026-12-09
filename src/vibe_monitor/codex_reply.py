"""Route explicitly quoted Feishu messages to Codex's official user queue.

This client never resumes a thread, starts a turn, or answers an approval.
The process already holding the conversation consumes the queued input.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import time
from typing import Any

from .config import project_routing_keys
from .feishu_reply import ReplyError


class CodexQueueClient:
    """A short-lived stdio client restricted to metadata and queue operations."""

    def __init__(self) -> None:
        executable = shutil.which("codex")
        if not executable:
            raise ReplyError("未找到 Codex CLI，消息未提交。")
        self._buffer = b""
        self._sequence = 0
        # Use the normal Codex home through the official binary. Do not read or
        # copy authentication files, or use a quota-monitor account directory.
        self.process = subprocess.Popen(
            [executable, "app-server", "--listen", "stdio://"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        try:
            self.request("initialize", {
                "clientInfo": {"name": "vibe_monitor_reply", "version": "1"},
                "capabilities": {"experimentalApi": True},
            })
            self._send({"method": "initialized"})
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> CodexQueueClient:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        if self.process.stdin:
            try:
                self.process.stdin.close()
            except BrokenPipeError:
                pass
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        if self.process.stdout:
            self.process.stdout.close()

    def _send(self, message: dict[str, Any]) -> None:
        assert self.process.stdin is not None
        try:
            self.process.stdin.write((json.dumps(message) + "\n").encode())
            self.process.stdin.flush()
        except (BrokenPipeError, OSError) as error:
            raise ReplyError("Codex 连接已中断，请在电脑上检查会话。") from error

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method not in {"initialize", "thread/read", "thread/queue/add"}:
            raise ValueError("Unsupported Codex reply operation")
        self._sequence += 1
        request_id = self._sequence
        self._send({"id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + 20
        assert self.process.stdout is not None
        while time.monotonic() < deadline:
            if b"\n" not in self._buffer:
                ready, _, _ = select.select([self.process.stdout], [], [], 0.2)
                if not ready:
                    continue
                chunk = os.read(self.process.stdout.fileno(), 65536)
                if not chunk:
                    raise ReplyError("Codex 连接已中断，请在电脑上检查会话。")
                self._buffer += chunk
                if len(self._buffer) > 2 * 1024 * 1024:
                    raise ReplyError("Codex 返回的数据过大，已停止处理。")
                continue
            line, self._buffer = self._buffer.split(b"\n", 1)
            try:
                message = json.loads(line)
            except (ValueError, UnicodeError) as error:
                raise ReplyError("Codex 返回的协议数据无效。") from error
            if not isinstance(message, dict):
                raise ReplyError("Codex 返回的协议数据无效。")
            if "id" in message and "method" in message:
                self._send({"id": message["id"], "error": {
                    "code": -32601, "message": "This client cannot handle server requests",
                }})
                continue
            if message.get("id") != request_id:
                continue
            if "error" in message:
                error = message["error"]
                code = error.get("code") if isinstance(error, dict) else None
                suffix = f"（{code}）" if type(code) is int else ""
                raise ReplyError(f"Codex 拒绝了请求{suffix}，请在电脑上确认会话仍可用且版本支持消息队列。")
            result = message.get("result")
            if not isinstance(result, dict):
                raise ReplyError("Codex 返回的协议数据无效。")
            return result
        raise ReplyError("Codex 请求超时；提交状态可能未知，请先在电脑上检查，避免重复执行。")


def submit_codex_reply(thread_id: str, project_key: str, text: str, message_id: str) -> None:
    with CodexQueueClient() as client:
        result = client.request("thread/read", {"threadId": thread_id, "includeTurns": False})
        thread = result.get("thread", {})
        cwd = thread.get("cwd") if isinstance(thread, dict) else None
        if (not isinstance(cwd, str) or not Path(cwd).is_absolute()
                or project_key not in project_routing_keys(cwd)):
            raise ReplyError("该 Codex 对话的项目已变化，消息未提交。")
        if thread.get("id") != thread_id:
            raise ReplyError("Codex 会话校验失败，消息未提交。")
        result = client.request("thread/queue/add", {
            "threadId": thread_id,
            "clientUserMessageId": "feishu:" + message_id,
            "input": [{"type": "text", "text": text}],
        })
        queued = result.get("queuedSubmission")
        if not isinstance(queued, dict) or not isinstance(queued.get("id"), str):
            raise ReplyError("Codex 未确认入队，请先在电脑上检查提交状态。")
