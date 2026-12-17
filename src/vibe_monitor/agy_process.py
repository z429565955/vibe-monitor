"""Bind Antigravity CLI hooks to their local Linux process."""

from __future__ import annotations

import os
from pathlib import Path
import sys

from .model import MonitorState


# Linux /proc/<pid>/stat fields 3, 4 and 22. The command can contain spaces
# and parentheses. Start time is measured in ticks since this boot.
def _stat(pid: int) -> tuple[bytes, int, int]:
    fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b")", 1)[1].split()
    return fields[0], int(fields[1]), int(fields[19])


def hook_owner() -> tuple[int, int] | None:
    """Follow the command shell to agy, never a terminal or an unrelated app."""
    if sys.platform != "linux":
        return None
    pid = os.getppid()
    try:
        for _ in range(12):
            if pid <= 1:
                break
            state, parent, started = _stat(pid)
            proc = Path(f"/proc/{pid}")
            if state in {b"Z", b"X"} or proc.stat().st_uid != os.getuid():
                break
            name = (proc / "exe").readlink().name.removesuffix(" (deleted)")
            if name == "agy":
                return pid, started
            if name not in {"sh", "dash", "bash", "zsh", "fish"}:
                break
            pid = parent
    except (OSError, ValueError, IndexError):
        return None
    return None


def session_owner(provider: str, state: str, value: object) -> tuple[int, int] | None:
    """Validate the private owner field on both IPC and same-boot restore."""
    if (provider == "antigravity" and state in {MonitorState.WORKING, MonitorState.NEEDS_ACTION}
            and isinstance(value, (list, tuple)) and len(value) == 2
            and type(value[0]) is int and value[0] > 1
            and type(value[1]) is int and value[1] > 0):
        return value[0], value[1]
    return None


def has_exited(owner: tuple[int, int]) -> bool:
    pid, started = owner
    try:
        state, _, current = _stat(pid)
    except (FileNotFoundError, ProcessLookupError):
        return Path("/proc/self/stat").is_file()
    except (OSError, ValueError, IndexError):
        return False
    return state in {b"Z", b"X"} or current != started
