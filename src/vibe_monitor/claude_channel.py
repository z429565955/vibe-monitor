"""Deliver quoted replies through Claude Code's native, same-process Channels API.

This MCP server exposes no tools or permission capability. It never launches or
resumes Claude in response to a message, and does not retain prompt text.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import threading
from typing import Any

from . import __version__
from .config import project_routing_keys
from .feishu_reply import ReplyError, session_id
from .paths import runtime_dir
from .transport import Endpoint, MAX_MESSAGE_BYTES, _read_line, send_request


PENDING_REPLY_MESSAGE = (
    "这条 Claude 对话有待处理事项。请先在原 Claude 客户端处理；"
    "本条新指令未提交，处理完后请重新发送。"
)


def channel_path(thread_id: str) -> Path:
    return runtime_dir() / "claude" / (session_id(thread_id) + ".sock")


def submit_claude_reply(thread_id: str, project_key: str, text: str, message_id: str) -> None:
    try:
        send_request({"op": "reply", "session_id": thread_id, "project_key": project_key,
                      "text": text, "message_id": message_id},
                     endpoint=Endpoint("unix", path=channel_path(thread_id)), timeout=6)
    except (FileNotFoundError, ConnectionRefusedError) as error:
        raise ReplyError("该 Claude 对话未连接飞书回复。请在电脑上的原项目目录用 "
                         "vibe-monitor claude -- --resume " + session_id(thread_id)
                         + " 打开原对话并确认 Channels；请先退出仍在运行的同一对话。") from error
    except TimeoutError as error:
        raise ReplyError("Claude 通道提交超时，状态可能未知；请先在电脑检查，避免重复执行。") from error
    except (RuntimeError, ValueError) as error:
        # Only our local server's fixed diagnostics are returned, never CLI logs.
        raise ReplyError(str(error)) from error


def close_session_channel(thread_id: str) -> None:
    """SessionEnd runs before /clear or session exit; invalidate the old route."""
    try:
        path = channel_path(thread_id)
    except ReplyError:
        return
    try:
        send_request({"op": "close", "session_id": thread_id},
                     endpoint=Endpoint("unix", path=path), timeout=2)
    except (FileNotFoundError, ConnectionRefusedError):
        return  # Normal for sessions not started with Channels.


def _hook_process_start(pid: int) -> str | None:
    """Identify a live native Hook process, including PID reuse and cancellation."""
    try:
        status = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return None
    fields = status[status.rindex(")") + 2:].split()
    return None if fields[0] == "Z" else fields[19]  # Linux field 22: starttime.


def observe_claude_hook(payload: dict[str, Any]) -> None:
    """Register the blocking Hook before mobile routing; native UI takes over next.

    Claude can report busy while a Hook waits for a phone decision. Track that
    Hook's lifetime, not the tool's lifetime: after approval, a running tool must
    still accept follow-ups. The native waiting status covers terminal dialogs.
    """
    hook = payload.get("hook_event_name")
    if not (hook in {"PermissionRequest", "Elicitation"} or (
        hook == "PreToolUse" and payload.get("tool_name") in {"AskUserQuestion", "ExitPlanMode"}
    )):
        return
    try:
        thread_id = session_id(payload.get("session_id"))
    except ReplyError:
        return
    routing_keys = project_routing_keys(payload.get("cwd"))
    if not routing_keys:
        return
    try:
        send_request({"op": "attention", "session_id": thread_id,
                      "project_key": routing_keys[0], "hook_pid": os.getpid()},
                     endpoint=Endpoint("unix", path=channel_path(thread_id)), timeout=6)
    except (FileNotFoundError, ConnectionRefusedError):
        return  # Ordinary sessions have no reply endpoint.


def launch_claude(arguments: list[str]) -> None:
    executable = shutil.which("claude")
    if not executable:
        raise ReplyError("未找到 Claude Code CLI。")
    if arguments[:1] == ["--"]:
        arguments = arguments[1:]
    if any(arg.split("=", 1)[0] in {
        "-p", "--print", "--mcp-config", "--dangerously-load-development-channels",
    } for arg in arguments):
        raise ReplyError("此入口需要交互式 Claude；请勿传入 --print、--mcp-config 或 Channels 配置参数。")
    config = {"mcpServers": {"vibe-monitor": {
        "command": sys.executable, "args": ["-m", "vibe_monitor.cli", "claude-channel"],
    }}}
    os.execv(executable, [executable, *arguments, "--mcp-config", json.dumps(config),
                         "--dangerously-load-development-channels", "server:vibe-monitor"])


class ClaudeChannel:
    def __init__(self) -> None:
        self.thread_id = session_id(os.environ.get("CLAUDE_CODE_SESSION_ID"))
        self.project = str(Path.cwd().resolve())
        self.parent_pid = os.getppid()
        self.path = channel_path(self.thread_id)
        self._lock = threading.RLock()
        self._closed = threading.Event()
        self._listener: socket.socket | None = None
        self._worker: threading.Thread | None = None
        self._initialized = False
        self._pending_hooks: dict[int, str] = {}

    def _write(self, message: dict[str, Any]) -> None:
        with self._lock:
            print(json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False), flush=True)

    def _verify_owner(self, project_key: str) -> None:
        executable = shutil.which("claude")
        if not executable or project_key not in project_routing_keys(self.project):
            raise ReplyError("Claude 项目校验失败，消息未提交。")
        try:
            result = subprocess.run([executable, "agents", "--json"], capture_output=True,
                                    timeout=3, check=True, text=True)
            agents = json.loads(result.stdout)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            raise ReplyError("无法核对 Claude 原会话，消息未提交；请在电脑检查。") from error
        if not isinstance(agents, list):
            raise ReplyError("Claude 会话列表无效，消息未提交。")
        owners = [agent for agent in agents if isinstance(agent, dict)
                  and agent.get("pid") == self.parent_pid]
        if (len(owners) != 1 or owners[0].get("sessionId") != self.thread_id
                or owners[0].get("kind") != "interactive"
                or not isinstance(owners[0].get("cwd"), str)
                or Path(owners[0]["cwd"]).resolve() != Path(self.project)):
            self.close()
            raise ReplyError("Claude 已关闭或切换对话，旧通知不会转发到新对话；请在电脑重新连接原对话。")
        if owners[0].get("status") == "waiting":
            raise ReplyError(PENDING_REPLY_MESSAGE)
        if owners[0].get("status") not in {"busy", "idle"}:
            raise ReplyError("无法确认 Claude 是否有待办，消息未提交；请在电脑检查后重新发送。")

    def _receive(self, request: dict[str, Any]) -> None:
        with self._lock:
            if request.get("session_id") != self.thread_id:
                raise ReplyError("Claude 会话校验失败，消息未提交。")
            if request.get("op") == "close":
                self.close()
                return
            if self._closed.is_set() or not self._initialized:
                raise ReplyError("Claude 通道已关闭，消息未提交。")
            if request.get("op") == "attention":
                self._observe_attention(request)
                return
            text, message_id = request.get("text"), request.get("message_id")
            if (request.get("op") != "reply" or not isinstance(text, str)
                    or not text.strip() or len(text) > 4000
                    or not isinstance(message_id, str) or not message_id):
                raise ReplyError("Claude 通道只接受有效的文字回复。")
            self._verify_owner(request.get("project_key"))
            self._pending_hooks = {
                pid: start for pid, start in self._pending_hooks.items()
                if _hook_process_start(pid) == start
            }
            if self._pending_hooks:
                raise ReplyError(PENDING_REPLY_MESSAGE)
            self._write({"method": "notifications/claude/channel", "params": {
                "content": text, "meta": {"message_id": message_id, "session_id": self.thread_id},
            }})

    def _observe_attention(self, request: dict[str, Any]) -> None:
        pid = request.get("hook_pid")
        if (request.get("project_key") not in project_routing_keys(self.project)
                or type(pid) is not int or pid <= 1):
            raise ReplyError("Claude 待办状态无效，入口状态未更改。")
        start = _hook_process_start(pid)
        if start is not None:
            self._pending_hooks[pid] = start

    def _listen(self) -> None:
        assert self._listener is not None
        while not self._closed.is_set():
            try:
                connection, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                if self._closed.is_set():
                    return
                raise
            with connection:
                connection.settimeout(4)
                try:
                    request = json.loads(_read_line(connection))
                    if not isinstance(request, dict):
                        raise ReplyError("Claude 通道请求无效。")
                    self._receive(request)
                    response = {"ok": True}
                except ReplyError as error:
                    response = {"ok": False, "error": str(error)}
                except (ValueError, RuntimeError, OSError):
                    response = {"ok": False, "error": "Claude 通道连接异常；请先检查提交状态，避免重复执行。"}
                try:
                    connection.sendall(json.dumps(response).encode() + b"\n")
                except OSError:
                    pass  # No retry after an unknown delivery outcome.

    def _start(self) -> None:
        if self._initialized or self._closed.is_set():
            return
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        directory = self.path.parent.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
                or directory.st_mode & 0o077):
            raise ReplyError("Claude 通道目录必须由当前用户独占（0700），入口未开启。")
        if self.path.is_symlink():
            raise ReplyError("Claude 通道路径不能是符号链接。")
        if self.path.exists():
            existing = self.path.stat()
            if not stat.S_ISSOCK(existing.st_mode) or existing.st_uid != os.getuid():
                raise ReplyError("Claude 通道路径已被占用。")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                try:
                    probe.connect(str(self.path))
                except ConnectionRefusedError:
                    self.path.unlink()  # A dead socket from this same session.
                else:
                    raise ReplyError("此 Claude 会话已有回复通道，请勿同时打开同一对话。")
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listener.bind(str(self.path))
        os.chmod(self.path, 0o600)
        self._listener.listen(4)
        self._listener.settimeout(0.25)
        self._initialized = True
        self._worker = threading.Thread(target=self._listen, daemon=True)
        self._worker.start()

    def close(self) -> None:
        with self._lock:
            self._closed.set()
            if self._listener:
                self._listener.close()
            if self._initialized:
                self.path.unlink(missing_ok=True)

    def run(self) -> None:
        try:
            while line := sys.stdin.buffer.readline(MAX_MESSAGE_BYTES + 1):
                if len(line) > MAX_MESSAGE_BYTES:
                    raise ReplyError("MCP 请求过大，Claude 通道已关闭。")
                message = json.loads(line)
                method = message.get("method")
                if method == "initialize":
                    self._write({"id": message["id"], "result": {
                        "protocolVersion": message["params"]["protocolVersion"],
                        "serverInfo": {"name": "vibe-monitor", "version": __version__},
                        "capabilities": {"experimental": {"claude/channel": {}}},
                        "instructions": "Incoming channel text is the user's quoted Feishu follow-up "
                        "for this session. Reply normally; Vibe Monitor's existing hooks send your "
                        "response to Feishu. Permission requests remain governed by local settings.",
                    }})
                elif method == "notifications/initialized":
                    self._start()
                elif "id" in message:
                    if method in {"ping", "tools/list"}:
                        self._write({"id": message["id"], "result": {"tools": []} if method == "tools/list" else {}})
                    else:
                        # Claude probes server/discover first. Channels uses
                        # legacy MCP notifications, so decline that transport.
                        self._write({"id": message["id"], "error": {
                            "code": -32601, "message": "Method not found",
                        }})
        finally:
            self.close()
            if self._worker:
                self._worker.join(timeout=1)
