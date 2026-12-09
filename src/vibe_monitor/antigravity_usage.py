"""Passive quota snapshots from the official Antigravity CLI statusLine."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import shlex

from .codex_usage import QUOTA_TIMEZONE, UsageError, UsageSnapshot, UsageWindow, _number, _validated_name, prepare_directory
from .integration_setup import _atomic_write_json, _exclusive_lock, _read_json_object
from .paths import state_dir


def account_root() -> Path:
    return state_dir() / "antigravity-accounts"


def account_key(email: str) -> str:
    return hashlib.sha256(email.casefold().encode("utf-8")).hexdigest()


def _preference_path(key: str, prefix: str) -> Path:
    if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("invalid Antigravity account key")
    return account_root() / f"{prefix}-{key}.json"


def visibility_path(key: str) -> Path:
    return _preference_path(key, "hidden")


def display_preferences_path(key: str) -> Path:
    return _preference_path(key, "display")


def _display_preferences(name: object, ultra_tier: object) -> tuple[str, str]:
    if not isinstance(name, str) or ultra_tier not in ("", "5x", "20x"):
        raise UsageError("账户名称或 Ultra 档位格式异常")
    return _validated_name(name), ultra_tier


def read_display_preferences(key: str) -> tuple[str, str]:
    path = display_preferences_path(key)
    if path.parent.is_symlink() or path.is_symlink():
        raise UsageError("账户显示设置不能使用符号链接")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "", ""
    except (ValueError, UnicodeError) as error:
        raise UsageError("账户显示设置格式异常") from error
    if not isinstance(value, dict) or "name" not in value or "ultra_tier" not in value:
        raise UsageError("账户显示设置格式异常")
    return _display_preferences(value["name"], value["ultra_tier"])


def save_display_preferences(key: str, name: str, ultra_tier: str) -> tuple[str, str]:
    name, ultra_tier = _display_preferences(name, ultra_tier)
    path = display_preferences_path(key)
    prepare_directory(path.parent)
    if path.is_symlink():
        raise UsageError("账户显示设置不能使用符号链接")
    _atomic_write_json(path, {"name": name, "ultra_tier": ultra_tier}, mode=0o600)
    return name, ultra_tier


def _validated_account_order(value: object) -> tuple[str, ...]:
    if (not isinstance(value, (list, tuple))
            or any(not isinstance(key, str) or len(key) != 64
                   or any(c not in "0123456789abcdef" for c in key) for key in value)
            or len(set(value)) != len(value)):
        raise UsageError("账户排序格式异常，请检查 display-order.json")
    return tuple(value)


def read_account_order() -> tuple[str, ...]:
    path = account_root() / "display-order.json"
    if path.parent.is_symlink() or path.is_symlink():
        raise UsageError("账户排序不能使用符号链接")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ()
    except (ValueError, UnicodeError) as error:
        raise UsageError("账户排序格式异常，请检查 display-order.json") from error
    if not isinstance(value, dict) or "order" not in value:
        raise UsageError("账户排序格式异常，请检查 display-order.json")
    return _validated_account_order(value["order"])


def save_account_order(keys: list[str]) -> None:
    order = _validated_account_order(keys)
    path = account_root() / "display-order.json"
    prepare_directory(path.parent)
    if path.is_symlink():
        raise UsageError("账户排序不能使用符号链接")
    _atomic_write_json(path, {"order": order}, mode=0o600)


def _text(value: object, limit: int) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if len(value) > limit or any(not c.isprintable() for c in value):
        raise UsageError("Antigravity 额度字段格式异常")
    return value


def _timestamp(value: object) -> datetime | None:
    try:
        result = datetime.fromisoformat(value) if isinstance(value, str) else None
        return result if result is not None and result.tzinfo is not None else None
    except ValueError:
        return None


def collect_status_line(payload: object, *, now: datetime | None = None) -> bool:
    """Persist only identity, plan and quota fields; output no status-line text."""
    if not isinstance(payload, Mapping):
        raise UsageError("Antigravity 状态栏输入必须是 JSON 对象")
    email = _text(payload.get("email"), 320)
    if not email:
        # The official client may call us before login/initialization completes.
        return False
    if "@" not in email:
        raise UsageError("Antigravity 未提供有效的账户标识")
    quota = payload.get("quota")
    if quota is not None and not isinstance(quota, Mapping):
        raise UsageError("Antigravity 额度数据格式异常")
    now = now or datetime.now(timezone.utc)
    windows = []
    for key, bucket in sorted((quota or {}).items(), key=lambda item: (
            list(_LABELS).index(item[0]) if item[0] in _LABELS else len(_LABELS), str(item[0]))):
        label = _text(key, 100)
        if label is None or not isinstance(bucket, Mapping):
            raise UsageError("Antigravity 额度窗口格式异常")
        fraction, amount = bucket.get("remaining_fraction"), bucket.get("remaining_amount")
        remaining = round(fraction * 100, 2) if _number(fraction) and 0 <= fraction <= 1 else None
        amount = amount if _number(amount) and amount >= 0 else None
        disabled = bucket.get("disabled", False)
        if type(disabled) is not bool:
            raise UsageError("Antigravity 额度窗口状态异常")
        reset = _timestamp(bucket.get("reset_time"))
        if reset is not None and reset.timestamp() <= 0:
            reset = None
        seconds = bucket.get("reset_in_seconds")
        if reset is None and _number(seconds) and 0 < seconds <= 366 * 86400:
            reset = now + timedelta(seconds=seconds)
        windows.append({"key": label, "remaining": remaining, "amount": amount,
                        "disabled": disabled, "reset_at": reset.isoformat() if reset else None})
    record = {"account": email, "plan": _text(payload.get("plan_tier"), 80),
              "initializing": payload.get("agent_state") in ("initializing", "authenticating"),
              "windows": windows, "received_at": now.isoformat()}
    root = account_root()
    prepare_directory(root)
    path = root / f"account-{account_key(email)}.json"
    if path.is_symlink():
        raise UsageError("Antigravity 额度快照不能使用符号链接")
    # The client may call every 300 ms. Write changed quotas immediately and
    # otherwise at most once a minute, without treating callbacks as API reads.
    previous = None
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        pass
    except (ValueError, UnicodeError):
        pass  # A newly validated export replaces a damaged cache.
    if isinstance(previous, dict):
        received = _timestamp(previous.get("received_at"))
        old_data = {k: v for k, v in previous.items() if k != "received_at"}
        if (received and 0 <= (now - received).total_seconds() < 60
                and old_data == {k: v for k, v in record.items() if k != "received_at"}):
            return False
    _atomic_write_json(path, record, mode=0o600)
    return True


@dataclass(frozen=True)
class AntigravityAccount:
    key: str
    snapshot: UsageSnapshot
    initializing: bool

    def warning(self, now: datetime | None = None) -> str | None:
        age = ((now or datetime.now(timezone.utc)) - self.snapshot.fetched_at).total_seconds()
        if age < -300:
            return "接收时间异常，当前额度未知"
        if age >= 3600:
            return "超过 1 小时未收到 CLI 数据，当前额度未知"
        if self.initializing:
            return "CLI 正在初始化，当前额度待确认"
        return None


_LABELS = {"gemini-5h": "Gemini · 5 小时", "gemini-weekly": "Gemini · 每周",
           "3p-5h": "第三方模型 · 5 小时", "3p-weekly": "第三方模型 · 每周"}


def read_accounts() -> tuple[list[AntigravityAccount], list[str]]:
    root = account_root()
    if root.is_symlink():
        raise UsageError("Antigravity 额度目录不能使用符号链接")
    accounts, errors = [], []
    if not root.exists():
        return accounts, errors
    for path in sorted(p for p in root.iterdir() if p.name.startswith("account-") and p.suffix == ".json"):
        try:
            if path.is_symlink():
                raise ValueError("symlink")
            data = json.loads(path.read_text(encoding="utf-8"))
            email = _text(data["account"], 320)
            received = _timestamp(data["received_at"])
            if not email or "@" not in email or received is None or type(data["initializing"]) is not bool:
                raise ValueError("invalid metadata")
            key = account_key(email)
            if path.name != f"account-{key}.json" or not isinstance(data["windows"], list):
                raise ValueError("invalid identity or windows")
            windows = []
            for bucket in data["windows"]:
                label = _text(bucket["key"], 100)
                remaining, amount = bucket["remaining"], bucket["amount"]
                if (not label or type(bucket["disabled"]) is not bool
                        or (remaining is not None and (not _number(remaining) or not 0 <= remaining <= 100))
                        or (amount is not None and (not _number(amount) or amount < 0))):
                    raise ValueError("invalid quota")
                reset = _timestamp(bucket["reset_at"])
                reset_text = reset.astimezone(QUOTA_TIMEZONE).strftime("重置：%m-%d %H:%M %Z") if reset else "重置时间未知"
                windows.append(UsageWindow(_LABELS.get(label, label), remaining, reset_text,
                                           amount=amount, disabled=bucket["disabled"]))
            snapshot = UsageSnapshot(email, key, tuple(w.line for w in windows), received,
                                     _text(data.get("plan"), 80), tuple(windows))
            accounts.append(AntigravityAccount(key, snapshot, data["initializing"]))
        except (OSError, ValueError, TypeError, KeyError, UsageError):
            errors.append("一个 Antigravity 账户快照无法读取，请在 CLI 中刷新后重试")
    return accounts, errors


def install_status_line(*, home: Path | None = None, executable: str = "/usr/bin/vibe-monitor") -> bool:
    """Merge the official statusLine setting; preserve any custom renderer."""
    path = (home or Path.home()) / ".gemini/antigravity-cli/settings.json"
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise UsageError("Antigravity 设置不能使用符号链接")
    command = f"{shlex.quote(executable)} antigravity-usage"
    with _exclusive_lock(path.with_name(".settings.json.vibe-monitor.lock")):
        data, mode = _read_json_object(path)
        existing = data.get("statusLine")
        if existing is not None:
            if isinstance(existing, dict) and existing.get("type") == "command" and existing.get("command") == command:
                return False
            raise UsageError("Antigravity 已有自定义状态栏，未覆盖；请将额度采集命令接入现有脚本")
        data["statusLine"] = {"type": "command", "command": command, "stack_with_default": True}
        _atomic_write_json(path, data, mode=mode or 0o600)
    return True


def status_line_problem(*, home: Path | None = None) -> str | None:
    path = (home or Path.home()) / ".gemini/antigravity-cli/settings.json"
    try:
        if path.is_symlink():
            return "Antigravity 设置是符号链接，未自动接入额度采集"
        data, _mode = _read_json_object(path)
    except (OSError, ValueError, RuntimeError):
        return "无法读取 Antigravity 状态栏配置，请检查设置文件"
    setting = data.get("statusLine")
    if setting is None:
        return "尚未接入额度采集，请安装 agy 后重启 Vibe Monitor 后台"
    if (isinstance(setting, dict) and setting.get("type") == "command"
            and setting.get("command") == "/usr/bin/vibe-monitor antigravity-usage"):
        return None
    return "已有自定义状态栏，未自动覆盖；请将 vibe-monitor antigravity-usage 接入现有脚本"
