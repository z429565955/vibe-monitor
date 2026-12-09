"""Detect newly registered local projects across daemon restarts."""
from __future__ import annotations

import json
import logging
from hashlib import sha256
from pathlib import Path
from typing import Callable

from ..config import FeishuConfig, git_worktree_roots, project_routing_keys
from ..integration_setup import _atomic_write_json
from ..paths import state_dir
from .feishu_worktrees import orca_worktree_names


def registered_worktrees(config: FeishuConfig) -> set[Path]:
    configured = {Path(route.path).expanduser().resolve() for route in config.projects}
    children: set[Path] = set()
    visited: set[Path] = set()
    for directory in sorted(configured):
        if directory in visited:
            continue
        roots = git_worktree_roots(str(directory))
        if roots and roots[0] in configured:
            visited.update(roots)
            children.update(root for root in roots[1:] if root.is_dir())
    return children


def _snapshot(config: FeishuConfig, source: str) -> Path:
    directory = state_dir() / "feishu-projects"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    account = sha256(f"{config.domain}/{config.app_id}".encode()).hexdigest()
    return directory / f"{account}-{source}.json"


def _previous_roots(snapshot: Path) -> list[str] | None:
    try:
        previous = json.loads(snapshot.read_text(encoding="utf-8"))["roots"]
    except FileNotFoundError:
        return None
    if not isinstance(previous, list) or not all(isinstance(key, str) for key in previous):
        raise ValueError("Invalid Feishu project discovery snapshot")
    return previous


def discover_group_roots(config: FeishuConfig, source: str, roots: set[Path],
                         provision: Callable[[Path], None]) -> None:
    # Separate snapshots keep Git discovery working when Orca is offline.
    # On adoption, record old directories without creating unsolicited groups.
    snapshot = _snapshot(config, source)
    previous = _previous_roots(snapshot)
    current = {project_routing_keys(str(root))[0]: root for root in roots if root.is_dir()}
    # Temporary unmounts or incomplete Git listings must not turn an old
    # checkout into a new project, or undo a deliberately removed route.
    known = set(current) if previous is None else set(previous)
    for key in sorted(current.keys() - known):
        try:
            provision(current[key])
        except Exception as error:
            logging.getLogger(__name__).warning("Feishu %s group discovery will retry: %s", source, error)
        else:
            known.add(key)
    if previous != sorted(known):
        _atomic_write_json(snapshot, {"roots": sorted(known)}, mode=0o600)


def new_project_for_event(config: FeishuConfig, keys: tuple[str, ...]) -> Path | None:
    previous = _previous_roots(_snapshot(config, "orca"))
    if previous is None:
        return None
    mains: set[Path] = set()
    orca_worktree_names(main_projects=mains)
    new = {project_routing_keys(str(root))[0]: root for root in mains if root.is_dir()}
    return next((new[key] for key in keys if key in new and key not in previous), None)
