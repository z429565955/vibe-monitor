from __future__ import annotations

import os
import tempfile
from pathlib import Path


APP_NAME = "vibe-monitor"


def config_dir() -> Path:
    override = os.environ.get("VIBE_MONITOR_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / APP_NAME
    return Path.home() / ".config" / APP_NAME


def config_file() -> Path:
    override = os.environ.get("VIBE_MONITOR_CONFIG")
    if override:
        return Path(override).expanduser()
    return config_dir() / "config.toml"


def runtime_dir() -> Path:
    override = os.environ.get("VIBE_MONITOR_RUNTIME_DIR")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        return Path(xdg) / APP_NAME
    return Path(tempfile.gettempdir()) / f"{APP_NAME}-{_user_identifier()}"


def state_dir() -> Path:
    override = os.environ.get("VIBE_MONITOR_STATE_DIR")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg:
        return Path(xdg) / APP_NAME
    return Path.home() / ".local" / "state" / APP_NAME


def state_file() -> Path:
    return state_dir() / "state.json"


def _user_identifier() -> str:
    if hasattr(os, "getuid"):
        return str(os.getuid())
    return os.environ.get("USERNAME", "user").replace(" ", "_")
