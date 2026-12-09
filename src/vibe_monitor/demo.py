"""Transient cross-process state used by the panel's display-only demo."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile

from .model import MonitorState
from .paths import runtime_dir


def demo_state_file() -> Path:
    return runtime_dir() / "indicator-demo-state"


def read_demo_state(path: Path | None = None) -> MonitorState | None:
    source = path or demo_state_file()
    try:
        value = source.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, OSError, UnicodeError):
        return None
    try:
        return MonitorState(value)
    except ValueError:
        return None


def set_demo_state(state: MonitorState | None, path: Path | None = None) -> None:
    """Set or clear the transient indicator override without touching daemon state."""

    destination = path or demo_state_file()
    if state is None:
        try:
            destination.unlink()
        except FileNotFoundError:
            pass
        return

    if not isinstance(state, MonitorState):
        state = MonitorState(str(state))
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination.parent.chmod(0o700)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        dir=destination.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(state.value + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
        destination.chmod(0o600)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
