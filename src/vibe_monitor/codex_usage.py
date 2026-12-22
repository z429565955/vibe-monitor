"""Read Codex quotas through the documented, local app-server protocol.

Each monitor slot has its own official Codex login store. This module never
reads tokens, copies the desktop login, starts an agent turn, or resets a limit.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import select
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from . import __version__
from .paths import state_dir


QUOTA_TIMEZONE = timezone(timedelta(hours=8), name="UTC+8")
CODEX_PRO_PLANS = {"prolite": "Pro 100", "pro": "Pro 200", "promax": "Pro 500"}


class UsageError(RuntimeError):
    """A display-safe error; backend messages and tokens are never included."""


class LoginCancelled(UsageError):
    pass


@dataclass(frozen=True)
class UsageProgress:
    remaining: float
    expected: float | None

    @property
    def used(self) -> float:
        return round(100 - self.remaining, 2)

    @property
    def expected_text(self) -> str:
        return f"{self.expected:g}%" if self.expected is not None else "—"

    @property
    def difference(self) -> str:
        if self.expected is None:
            return "无法确定周期进度"
        delta = round(self.used - self.expected, 2)
        if not delta:
            return "与预计一致"
        return f"{'超出' if delta > 0 else '低于'}预计 {abs(delta):g} 个百分点"

    def summary(self, *, compact: bool = False, legacy_layout: bool = False, week: str = "") -> str:
        remaining = "余" if compact else "剩余"
        weekly = f" · 周余 {week}" if week else ""
        balance = f"{remaining} {self.remaining:g}%{weekly}"
        usage = f"预计已用 {self.expected_text} · 实际已用 {self.used:g}%"
        return f"{usage} · {balance}" if legacy_layout else f"{balance}\n{usage}"


@dataclass(frozen=True)
class UsageWindow:
    label: str
    remaining: float | None
    reset_text: str
    amount: float | None = None
    disabled: bool = False
    reset_at: datetime | None = None
    duration_minutes: float | None = None

    def progress(self, now: datetime) -> UsageProgress | None:
        if self.disabled or self.remaining is None:
            return None
        expected = None
        if self.reset_at is not None and self.duration_minutes:
            left = (self.reset_at - now).total_seconds()
            duration = self.duration_minutes * 60
            if 0 < left <= duration:
                expected = round(100 * (1 - left / duration), 1)
        return UsageProgress(round(self.remaining, 2), expected)

    def detail_lines(self, now: datetime, *, legacy_layout: bool = False) -> tuple[str, ...]:
        progress = self.progress(now)
        if progress is None:
            return (self.line,)
        return (f"{self.label} · {progress.summary(legacy_layout=legacy_layout)}", f"{self.reset_text} · {progress.difference}")

    @property
    def value_text(self) -> str:
        if self.disabled:
            return "暂不可用"
        if self.remaining is not None:
            return f"{self.remaining:g}% 剩余"
        return f"剩余数量 {self.amount:g}" if self.amount is not None else "额度未知"

    @property
    def line(self) -> str:
        quota = ("暂不可用" if self.disabled else f"剩余 {self.remaining:g}%" if self.remaining is not None
                 else f"剩余数量 {self.amount:g}" if self.amount is not None else "剩余额度未知")
        return f"{self.label}：{quota} · {self.reset_text}"


@dataclass(frozen=True)
class UsageSnapshot:
    account: str
    account_id: str | None
    lines: tuple[str, ...]
    fetched_at: datetime
    plan: str | None = None
    windows: tuple[UsageWindow, ...] = ()

    @property
    def plan_label(self) -> str:
        if self.plan in CODEX_PRO_PLANS:
            return CODEX_PRO_PLANS[self.plan]
        return self.plan.replace("_", " ").title() if self.plan else "套餐未知"


def slot_directory(slot: int) -> Path:
    if type(slot) is not int or slot < 1:
        raise ValueError("Unknown Codex account slot")
    return state_dir() / "codex-accounts" / f"account-{slot}"


def saved_slots() -> tuple[int, ...]:
    """Discover official login stores by file presence, without reading tokens."""
    root = state_dir() / "codex-accounts"
    if root.is_symlink():
        raise UsageError("账户目录不能使用符号链接")
    if not root.exists():
        return ()
    slots = []
    for directory in root.iterdir():
        suffix = directory.name.removeprefix("account-")
        if (not directory.name.startswith("account-") or not suffix.isascii()
                or not suffix.isdecimal() or suffix.startswith("0")):
            continue
        if (directory / "auth.json").is_file():
            slots.append(int(suffix))
    return tuple(sorted(slots))


def _validated_slot_order(value: object) -> tuple[int, ...]:
    if (not isinstance(value, (list, tuple))
            or any(type(slot) is not int or slot < 1 for slot in value)
            or len(set(value)) != len(value)):
        raise UsageError("账户排序格式异常，请检查 display-order.json")
    return tuple(value)


def read_slot_order() -> tuple[int, ...]:
    path = state_dir() / "codex-accounts" / "display-order.json"
    if path.parent.is_symlink() or path.is_symlink():
        raise UsageError("账户排序不能使用符号链接")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ()
    except (ValueError, UnicodeError) as exc:
        raise UsageError("账户排序格式异常，请检查 display-order.json") from exc
    return _validated_slot_order(value)


def save_slot_order(slots: list[int]) -> None:
    """Save display order separately; account directories never move."""
    order = _validated_slot_order(slots)
    path = state_dir() / "codex-accounts" / "display-order.json"
    prepare_directory(path.parent)
    if path.is_symlink():
        raise UsageError("账户排序不能使用符号链接")
    descriptor, name = tempfile.mkstemp(prefix=".display-order-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(order, handle)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def prepare_directory(directory: Path) -> None:
    for path in (directory.parent, directory):
        if path.is_symlink():
            raise UsageError("账户目录不能使用符号链接")
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.stat().st_uid != os.getuid():
            raise UsageError("账户目录不属于当前用户")
        path.chmod(0o700)


def _validated_name(name: str) -> str:
    if any(not char.isprintable() for char in name):
        raise UsageError("名称不能包含换行或控制字符")
    name = name.strip()
    if len(name) > 32:
        raise UsageError("名称最多 32 个字符")
    return name


def read_slot_name(slot: int) -> str:
    directory = slot_directory(slot)
    path = directory / "display-name.txt"
    if directory.parent.is_symlink() or directory.is_symlink() or path.is_symlink():
        raise UsageError("账户名称不能使用符号链接")
    try:
        return _validated_name(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ""


def save_slot_name(slot: int, name: str) -> str:
    name = _validated_name(name)
    directory = slot_directory(slot)
    prepare_directory(directory)
    path = directory / "display-name.txt"
    if path.is_symlink():
        raise UsageError("账户名称不能使用符号链接")
    with path.open("w", encoding="utf-8") as handle:
        os.fchmod(handle.fileno(), 0o600)
        handle.write(name)
    return name


def remove_slot(slot: int) -> None:
    """Remove only this monitor slot's local login, name and Codex cache."""
    directory = slot_directory(slot)
    if directory.parent.is_symlink() or directory.is_symlink():
        raise UsageError("账户目录不能使用符号链接")
    if not directory.is_dir():
        raise UsageError("账户目录已不存在或格式异常，请刷新后重试")
    if any(path.stat().st_uid != os.getuid() for path in (directory.parent, directory)):
        raise UsageError("账户目录不属于当前用户")
    shutil.rmtree(directory)


def _number(value: object) -> bool:
    return (
        type(value) in (int, float)
        and math.isfinite(value)
        and value >= 0
    )


def _window_label(minutes: object) -> str:
    if not _number(minutes) or minutes == 0:
        return "未知窗口"
    if minutes == 10080:
        return "每周"
    if minutes % 1440 == 0:
        return f"{minutes / 1440:g} 天"
    if minutes % 60 == 0:
        return f"{minutes / 60:g} 小时"
    return f"{minutes:g} 分钟"


def _usage_window(window: Mapping[str, Any], prefix: str) -> UsageWindow:
    used = window.get("usedPercent")
    remaining = max(0, 100 - used) if _number(used) else None
    reset = window.get("resetsAt")
    minutes = window.get("windowDurationMins")
    reset_at = None
    reset_text = "重置时间未知"
    if _number(reset) and reset > 0:
        try:
            reset_at = datetime.fromtimestamp(reset, QUOTA_TIMEZONE)
            reset_text = reset_at.strftime("%m-%d %H:%M %Z 重置")
        except (OSError, OverflowError, ValueError):
            pass  # Explicitly display unknown, never infer that a reset happened.
    return UsageWindow(prefix + _window_label(minutes), remaining, reset_text, reset_at=reset_at,
                       duration_minutes=minutes if _number(minutes) and minutes > 0 else None)


def quota_windows(result: Mapping[str, Any]) -> tuple[UsageWindow, ...]:
    buckets = result.get("rateLimitsByLimitId")
    if buckets is None:
        legacy = result.get("rateLimits")
        buckets = {"codex": legacy} if isinstance(legacy, Mapping) else {}
    if not isinstance(buckets, Mapping):
        raise UsageError("官方额度数据格式异常")
    windows = []
    for key, bucket in buckets.items():
        if not isinstance(bucket, Mapping):
            raise UsageError("官方额度数据格式异常")
        prefix = "" if key == "codex" else f"{str(bucket.get('limitName') or key)[:60]} · "
        for field in ("primary", "secondary"):
            window = bucket.get(field)
            if window is None:
                continue
            if not isinstance(window, Mapping):
                raise UsageError("官方额度窗口格式异常")
            windows.append(_usage_window(window, prefix))
    return tuple(windows)


def quota_lines(result: Mapping[str, Any]) -> tuple[str, ...]:
    lines = [window.line for window in quota_windows(result)]
    if result.get("ordinaryUsageAllowed") is False:
        lines.insert(0, "官方当前不允许使用套餐内额度")
    return tuple(lines or ["官方未返回额度窗口（不代表额度充足）"])


def _account_label(account: Mapping[str, Any]) -> str:
    email = account.get("email")
    if isinstance(email, str) and "@" in email:
        local, domain = email.rsplit("@", 1)
        label = f"{local[:2]}***@{domain}"
    else:
        label = "ChatGPT 账户"
    return label


class CodexUsageClient:
    """One short-lived stdio connection; only account operations are exposed."""

    def __init__(self, directory: Path, cancel: threading.Event | None = None):
        executable = shutil.which("codex")
        if executable is None:
            raise UsageError("未找到 Codex CLI，请先安装官方 Codex")
        self.cancel = cancel or threading.Event()
        self._buffer = b""
        self._notifications: deque[dict[str, Any]] = deque()
        self._request_id = 0
        # CODEX_HOME is the official per-client data directory. Set it only in
        # this child's environment, never mutate this process or the user shell.
        child_env = dict(os.environ, CODEX_HOME=str(directory))
        self.process = subprocess.Popen(
            [executable, "app-server", "--listen", "stdio://",
             "-c", 'cli_auth_credentials_store="file"',
             "-c", 'forced_login_method="chatgpt"'],
            cwd=directory, env=child_env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        try:
            self.request("initialize", {"clientInfo": {
                "name": "vibe_monitor_usage", "title": "Vibe Monitor",
                "version": __version__,
            }})
            self._send({"method": "initialized", "params": {}})
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> CodexUsageClient:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        if self.process.stdin and not self.process.stdin.closed:
            try:
                self.process.stdin.close()
            except BrokenPipeError:
                pass  # The child already exited; still reap it below.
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
        except BrokenPipeError as exc:
            raise UsageError("Codex 额度查询进程已退出") from exc

    def _receive(self, deadline: float, cancellable: bool = True) -> dict[str, Any]:
        assert self.process.stdout is not None
        while True:
            if cancellable and self.cancel.is_set():
                raise LoginCancelled("已取消登录")
            if time.monotonic() >= deadline:
                raise UsageError("Codex 请求超时，请稍后重试")
            if b"\n" in self._buffer:
                line, self._buffer = self._buffer.split(b"\n", 1)
                try:
                    message = json.loads(line)
                except (ValueError, UnicodeError) as exc:
                    raise UsageError("Codex 返回了无效的协议消息") from exc
                if not isinstance(message, dict):
                    raise UsageError("Codex 返回了无效的协议消息")
                return message
            ready, _, _ = select.select([self.process.stdout], [], [], 0.2)
            if ready:
                chunk = os.read(self.process.stdout.fileno(), 65536)
                if not chunk:
                    raise UsageError("Codex 额度查询进程已退出")
                self._buffer += chunk
                if len(self._buffer) > 2 * 1024 * 1024:
                    raise UsageError("Codex 额度响应过大")

    def request(self, method: str, params: dict[str, Any] | None = None,
                *, timeout: float = 25, cancellable: bool = True) -> dict[str, Any]:
        if method not in {"initialize", "account/read", "account/rateLimits/read",
                          "account/login/start", "account/login/cancel"}:
            raise ValueError("Unsupported account operation")
        self._request_id += 1
        request_id = self._request_id
        self._send({"id": request_id, "method": method, "params": params or {}})
        deadline = time.monotonic() + timeout
        while True:
            message = self._receive(deadline, cancellable)
            if message.get("id") == request_id:
                if "error" in message:
                    error = message["error"]
                    code = error.get("code") if isinstance(error, dict) else None
                    suffix = f"（错误码 {code}）" if type(code) is int else ""
                    operation = {
                        "initialize": "启动", "account/read": "读取账户",
                        "account/rateLimits/read": "读取额度",
                        "account/login/start": "开始登录", "account/login/cancel": "取消登录",
                    }[method]
                    raise UsageError(f"Codex {operation}失败{suffix}；请检查网络或重新登录")
                result = message.get("result")
                if not isinstance(result, dict):
                    raise UsageError("Codex 返回了无效的账户数据")
                return result
            if message.get("method") == "account/login/completed":
                self._notifications.append(message)

    def read(self) -> UsageSnapshot:
        account = self.request("account/read", {"refreshToken": False}).get("account")
        if account is None:
            raise UsageError("未登录，请先登录此监控账户")
        if not isinstance(account, dict) or account.get("type") != "chatgpt":
            raise UsageError("需要使用 ChatGPT 账户登录；API Key 没有此套餐额度")
        result = self.request("account/rateLimits/read")
        account_id = result.get("accountId")
        plan = account.get("planType")
        return UsageSnapshot(
            _account_label(account), account_id if isinstance(account_id, str) else None,
            quota_lines(result), datetime.now(QUOTA_TIMEZONE),
            plan.strip() if isinstance(plan, str) and plan.strip() else None,
            quota_windows(result),
        )

    def login(self, show_url: Callable[[str], None]) -> UsageSnapshot:
        result = self.request("account/login/start", {"type": "chatgpt"})
        url, login_id = result.get("authUrl"), result.get("loginId")
        if not isinstance(url, str) or not isinstance(login_id, str):
            raise UsageError("Codex 未返回官方登录地址")
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.hostname not in {"auth.openai.com", "chatgpt.com"}
                or parsed.username or parsed.password or parsed.port not in (None, 443)):
            raise UsageError("Codex 返回的登录地址不在官方域名范围内")
        show_url(url)
        deadline = time.monotonic() + 300
        try:
            while True:
                message = (self._notifications.popleft() if self._notifications
                           else self._receive(deadline))
                if message.get("method") != "account/login/completed":
                    continue
                params = message.get("params", {})
                if not isinstance(params, dict):
                    raise UsageError("Codex 返回了无效的登录结果")
                if params.get("loginId") != login_id:
                    continue
                if params.get("success") is not True:
                    raise UsageError("官方登录未完成，请重新登录")
                return self.read()
        except LoginCancelled:
            self.request("account/login/cancel", {"loginId": login_id},
                         timeout=2, cancellable=False)
            raise


def read_slot(slot: int, cancel: threading.Event | None = None) -> UsageSnapshot:
    directory = slot_directory(slot)
    if not (directory / "auth.json").is_file():
        raise UsageError("未登录，请先登录此监控账户")
    prepare_directory(directory)
    with CodexUsageClient(directory, cancel) as client:
        return client.read()


def login_slot(slot: int, cancel: threading.Event, show_url: Callable[[str], None]) -> UsageSnapshot:
    directory = slot_directory(slot)
    prepare_directory(directory)
    with CodexUsageClient(directory, cancel) as client:
        return client.login(show_url)
