"""Local display preferences; never change an account's login or quota."""

import json
from pathlib import Path

from .codex_usage import UsageError, prepare_directory
from .integration_setup import _atomic_write_json


def read_hidden(path: Path) -> bool:
    if path.parent.is_symlink() or path.is_symlink():
        raise UsageError("账户显示设置不能使用符号链接")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (ValueError, UnicodeError) as error:
        raise UsageError("账户显示设置格式异常") from error
    if not isinstance(value, dict) or type(value.get("hidden")) is not bool:
        raise UsageError("账户显示设置格式异常")
    return value["hidden"]


def save_hidden(path: Path, hidden: bool) -> None:
    if type(hidden) is not bool:
        raise ValueError("hidden must be a boolean")
    prepare_directory(path.parent)
    if path.is_symlink():
        raise UsageError("账户显示设置不能使用符号链接")
    _atomic_write_json(path, {"hidden": hidden}, mode=0o600)
