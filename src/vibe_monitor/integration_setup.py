from __future__ import annotations

import copy
import json
import os
import shlex
import shutil
import stat
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from ruamel.yaml import YAML


_CODEX_HOOKS: tuple[tuple[str, str], ...] = (
    ("SessionStart", "startup|resume"),
    ("UserPromptSubmit", ""),
    ("PreToolUse", "^request_user_input$"),
    ("PermissionRequest", ""),
    ("PostToolUse", ""),
    ("Stop", ""),
    ("Interrupt", ""),
    ("SessionEnd", ""),
)

_DEFAULT_HOOK_TIMEOUT_SECONDS = 5

_CLAUDE_HOOKS: tuple[tuple[str, str], ...] = (
    ("SessionStart", ""),
    ("UserPromptSubmit", ""),
    ("PreToolUse", "AskUserQuestion|ExitPlanMode"),
    ("PermissionRequest", ""),
    ("Elicitation", ""),
    ("ElicitationResult", ""),
    ("Notification", "agent_needs_input"),
    ("PostToolUse", ""),
    ("PostToolUseFailure", ""),
    ("Stop", ""),
    ("StopFailure", ""),
    ("SessionEnd", ""),
)

_CURSOR_HOOKS: tuple[tuple[str, str], ...] = (
    ("sessionStart", ""),
    ("beforeSubmitPrompt", ""),
    ("preToolUse", ""),
    ("postToolUse", ""),
    ("postToolUseFailure", ""),
    ("afterAgentResponse", ""),
    ("stop", ""),
    ("sessionEnd", ""),
)

_HERMES_HOOKS: tuple[tuple[str, str], ...] = (
    ("pre_llm_call", ""),
    ("post_llm_call", ""),
    ("pre_approval_request", ""),
    ("post_approval_response", ""),
    ("on_session_end", ""),
)

_DIRECT_HOOK_FORMATS = {"cursor", "hermes"}

_DEVIN_HOOKS = tuple((event, "") for event in (
    "SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest",
    "PostToolUse", "Stop", "SessionEnd",
))

_ANTIGRAVITY_HOOKS = (
    ("SessionStart", ""), ("PreInvocation", ""),
    ("PreToolUse", "*"), ("PostToolUse", "*"), ("Stop", ""),
)


class IntegrationConfigError(RuntimeError):
    """Raised when an agent configuration cannot be merged safely."""


@dataclass(frozen=True, slots=True)
class IntegrationInstallResult:
    provider: str
    label: str
    detected: bool
    changed: bool
    configured: bool
    config_path: str
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class IntegrationStatus:
    key: str
    label: str
    state: str
    detail: str
    detected: bool
    configured: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class _HookTarget:
    provider: str
    label: str
    relative_path: str
    wrapped: bool
    hooks: tuple[tuple[str, str], ...]
    format: str = "claude"


_TARGETS: tuple[_HookTarget, ...] = (
    _HookTarget("codex", "Codex", ".codex/hooks.json", True, _CODEX_HOOKS),
    _HookTarget(
        "claude",
        "Claude Code",
        ".claude/settings.json",
        True,
        _CLAUDE_HOOKS,
    ),
    _HookTarget(
        "hermes",
        "Hermes Agent",
        ".hermes/config.yaml",
        True,
        _HERMES_HOOKS,
        format="hermes",
    ),
    _HookTarget(
        "cursor",
        "Cursor",
        ".cursor/hooks.json",
        True,
        _CURSOR_HOOKS,
        format="cursor",
    ),
    _HookTarget("devin", "Devin Local", ".config/devin/config.json", True, _DEVIN_HOOKS),
    _HookTarget("deepseek", "DeepSeek Harness", ".dsh/profiles/desktop/cordis.patch.yml", False, (), format="dsh"),
    _HookTarget("antigravity", "Antigravity", ".gemini/config/hooks.json", False,
                _ANTIGRAVITY_HOOKS, format="antigravity"),
)


def install_detected_integrations(
    *,
    home: Path | None = None,
    executable: str | None = None,
    detections: Mapping[str, bool] | None = None,
    command_finder: Callable[[str], str | None] = shutil.which,
) -> list[IntegrationInstallResult]:
    """Incrementally install hooks for tools already present for this user."""

    user_home = (home or Path.home()).expanduser()
    detected = dict(
        detect_tools(home=user_home, command_finder=command_finder)
        if detections is None
        else detections
    )
    hook_executable = executable or _monitor_executable(command_finder)
    results: list[IntegrationInstallResult] = []

    for target in _TARGETS:
        is_detected = bool(detected.get(target.provider))
        path = user_home / target.relative_path
        if not is_detected:
            results.append(
                IntegrationInstallResult(
                    provider=target.provider,
                    label=target.label,
                    detected=False,
                    changed=False,
                    configured=False,
                    config_path=str(path),
                )
            )
            continue

        try:
            path = _target_path(user_home, target)
            changed = _merge_hook_config(path, target, hook_executable)
            configured = _hook_config_complete(path, target)
            results.append(
                IntegrationInstallResult(
                    provider=target.provider,
                    label=target.label,
                    detected=True,
                    changed=changed,
                    configured=configured,
                    config_path=str(path),
                )
            )
        except (OSError, ValueError, IntegrationConfigError) as error:
            results.append(
                IntegrationInstallResult(
                    provider=target.provider,
                    label=target.label,
                    detected=True,
                    changed=False,
                    configured=False,
                    config_path=str(path),
                    error=_one_line(error),
                )
            )
    return results


def inspect_integration_statuses(
    *,
    home: Path | None = None,
    detections: Mapping[str, bool] | None = None,
    command_finder: Callable[[str], str | None] = shutil.which,
    proc_root: Path = Path("/proc"),
) -> list[IntegrationStatus]:
    """Report exact automatic-integration coverage for the indicator and CLI."""

    user_home = (home or Path.home()).expanduser()
    detected = dict(
        detect_tools(home=user_home, command_finder=command_finder)
        if detections is None
        else detections
    )
    checks: dict[str, tuple[bool, str | None, Path]] = {}
    for target in _TARGETS:
        path = user_home / target.relative_path
        try:
            path = _target_path(user_home, target)
            checks[target.provider] = (_hook_config_complete(path, target), None, path)
        except (OSError, ValueError, IntegrationConfigError) as error:
            checks[target.provider] = (False, _one_line(error), path)

    hermes_target = next(target for target in _TARGETS if target.provider == "hermes")
    hermes_approved = False
    hermes_approval_error: str | None = None
    if checks["hermes"][0]:
        try:
            hermes_approved = _hermes_hooks_approved(
                checks["hermes"][2],
                user_home / ".hermes" / "shell-hooks-allowlist.json",
                hermes_target,
            )
        except (OSError, ValueError, IntegrationConfigError) as error:
            hermes_approval_error = _one_line(error)

    statuses = [
        _direct_status(
            key="codex_cli",
            label="Codex",
            detected=bool(detected.get("codex_cli")),
            configured=checks["codex"][0],
            error=checks["codex"][1],
        ),
        _direct_status(
            key="claude_cli",
            label="Claude Code",
            detected=bool(detected.get("claude")),
            configured=checks["claude"][0],
            error=checks["claude"][1],
        ),
    ]

    statuses.insert(
        2,
        _hermes_status(
            detected=bool(detected.get("hermes")),
            configured=checks["hermes"][0],
            approved=hermes_approved,
            error=checks["hermes"][1] or hermes_approval_error,
            config_path=checks["hermes"][2],
            proc_root=proc_root,
        ),
    )
    statuses.append(
        _direct_status(
            key="cursor",
            label="Cursor",
            detected=bool(detected.get("cursor")),
            configured=checks["cursor"][0],
            error=checks["cursor"][1],
        )
    )
    statuses.append(_direct_status(
        key="devin", label="Devin Local", detected=bool(detected.get("devin")),
        configured=checks["devin"][0], error=checks["devin"][1],
    ))
    statuses.append(_direct_status(
        key="antigravity", label="Antigravity", detected=bool(detected.get("antigravity")),
        configured=checks["antigravity"][0], error=checks["antigravity"][1],
    ))
    configured, error, profile = checks["deepseek"]
    status = _direct_status(key="deepseek", label="DeepSeek Harness", detected=bool(detected.get("deepseek")),
                            configured=configured, error=error)
    if status.state == "ready" and _older_process_is_running(
        profile, proc_root=proc_root, markers=("dsh-desktop-next",),
    ):
        status = IntegrationStatus("deepseek", "DeepSeek Harness", "restart_required",
                                   "重新打开 DSH NEXT 后生效", True, True)
    statuses.append(status)
    return statuses


def _hermes_status(
    *,
    detected: bool,
    configured: bool,
    approved: bool,
    error: str | None,
    config_path: Path,
    proc_root: Path,
) -> IntegrationStatus:
    label = "Hermes Agent"
    if error and detected:
        return IntegrationStatus("hermes", label, "error", f"配置错误：{error}", True, False)
    if not detected:
        return IntegrationStatus("hermes", label, "not_detected", "未安装", False, False)
    if not configured:
        return IntegrationStatus(
            "hermes", label, "not_configured", "等待自动配置", True, False
        )
    if not approved:
        return IntegrationStatus(
            "hermes", label, "approval_required", "需在 Hermes 中确认 Hook", True, True
        )
    if _older_process_is_running(
        config_path,
        proc_root=proc_root,
        markers=(
            "hermes_cli.main gateway run",
            "hermes acp",
            "hermes serve",
            "hermes desktop",
        ),
    ):
        return IntegrationStatus(
            "hermes", label, "restart_required", "重启 Hermes 后生效", True, True
        )
    return IntegrationStatus("hermes", label, "ready", "已接入", True, True)


def detect_tools(
    *,
    home: Path | None = None,
    command_finder: Callable[[str], str | None] = shutil.which,
) -> dict[str, bool]:
    user_home = (home or Path.home()).expanduser()
    codex_cli = bool(command_finder("codex") or (user_home / ".codex").is_dir())
    cursor = bool(
        command_finder("cursor")
        or command_finder("cursor-agent")
        or (user_home / ".config" / "Cursor").is_dir()
        or (user_home / ".cursor").is_dir()
    )
    return {
        "codex_cli": codex_cli,
        "codex": codex_cli,
        "claude": bool(command_finder("claude") or (user_home / ".claude").is_dir()),
        "hermes": bool(
            command_finder("hermes")
            or (user_home / ".local" / "bin" / "hermes").is_file()
            or (user_home / ".hermes" / "hermes-agent").is_dir()
        ),
        "cursor": cursor,
        "devin": bool(command_finder("devin") or command_finder("devin-desktop")
                      or (user_home / ".config/Devin").is_dir()),
        "deepseek": bool(command_finder("dsh-desktop-next")
                        or (user_home / ".config/DSH NEXT").is_dir()
                        or (user_home / ".dsh/profiles/desktop/cordis.yml").is_file()),
        "antigravity": bool(command_finder("agy") or command_finder("antigravity")
                            or any((user_home / ".gemini" / name).is_dir() for name in
                                   ("antigravity", "antigravity-cli", "antigravity-ide"))),
    }


def format_status_line(status: IntegrationStatus) -> str:
    return f"{status.label}：{status.detail}"


def _direct_status(
    *,
    key: str,
    label: str,
    detected: bool,
    configured: bool,
    error: str | None,
) -> IntegrationStatus:
    if error and detected:
        return IntegrationStatus(key, label, "error", f"配置错误：{error}", True, False)
    if not detected:
        return IntegrationStatus(key, label, "not_detected", "未安装", False, False)
    if configured:
        return IntegrationStatus(key, label, "ready", "已接入", True, True)
    if key == "deepseek":
        return IntegrationStatus(key, label, "not_configured", "观察器未启用，或桌面配置尚未建立", True, False)
    if key == "antigravity":
        return IntegrationStatus(key, label, "not_configured", "Hooks 未启用或配置不完整", True, False)
    return IntegrationStatus(key, label, "not_configured", "等待自动配置", True, False)


def _target_path(home: Path, target: _HookTarget) -> Path:
    if target.format == "dsh":
        # Desktop NEXT can choose its own data directory in its home picker.
        marker = home / ".config/DSH NEXT/home/desktop-next-last-home.json"
        if marker.is_file():
            try:
                selected = json.loads(marker.read_text(encoding="utf-8"))["home"]
                if isinstance(selected, str) and Path(selected).is_absolute():
                    return Path(selected) / "profiles/desktop/cordis.patch.yml"
            except (ValueError, OSError, TypeError, KeyError) as error:
                raise IntegrationConfigError(f"无法读取 DSH NEXT 数据目录 {marker}") from error
            raise IntegrationConfigError(f"DSH NEXT 数据目录须为绝对路径 {marker}")
    return home / target.relative_path


_DSH_ID = "vibe-monitor-observer"
_DSH_MODULE = Path(__file__).with_name("integrations") / "deepseek.mjs"


def _dsh_profile(path: Path, executable: str | None = None) -> tuple[bool, bool]:
    """Inspect or incrementally add an observer to a Desktop NEXT profile."""
    if path.is_symlink():
        raise IntegrationConfigError(f"拒绝读取符号链接 {path}")
    if not path.parent.is_dir():
        return False, False
    mode = 0o600
    rows = []
    if path.exists():
        if not path.is_file():
            raise IntegrationConfigError(f"{path} 不是普通文件")
        mode = stat.S_IMODE(path.stat().st_mode)
        try:
            with path.open(encoding="utf-8") as stream:
                parsed = _round_trip_yaml().load(stream)
        except Exception as error:
            raise IntegrationConfigError(f"{path} 不是有效 YAML") from error
        rows = [] if parsed is None else parsed
    if not isinstance(rows, list) or not all(isinstance(row, Mapping) for row in rows):
        raise IntegrationConfigError(f"{path} 应为 DSH 配置列表")
    # Keep a self-contained module beside the profile. Removing the monitor
    # executable later must not leave an unresolvable DSH plugin at startup.
    module = path.with_name("vibe-monitor-observer.mjs")
    entry = None
    for row in rows:
        if row.get("id") == _DSH_ID:
            # Explicit overrides (including a user disable) take precedence.
            return False, False
        entries = row.get("insert", [])
        if not isinstance(entries, list):
            raise IntegrationConfigError(f"{path} 中的 insert 应为列表")
        for item in entries:
            if isinstance(item, Mapping) and item.get("id") == _DSH_ID:
                if entry is not None:
                    raise IntegrationConfigError(f"{path} 中有重复的 {_DSH_ID}")
                entry = item
    if entry is not None:
        if "disabled" in entry and not isinstance(entry["disabled"], bool):
            raise IntegrationConfigError(f"{path} 中的 disabled 必须是布尔值")
        if entry.get("disabled") is True:
            return False, False
        if entry.get("name") != module.as_uri() or not isinstance(entry.get("config"), Mapping):
            raise IntegrationConfigError(f"{path} 中的 {_DSH_ID} 与现有配置冲突")
        if not isinstance(entry["config"].get("executable"), str) or not entry["config"]["executable"]:
            raise IntegrationConfigError(f"{path} 中缺少 Vibe Monitor 命令")
    if module.is_symlink() or (module.exists() and not module.is_file()):
        raise IntegrationConfigError(f"无效的观察器路径 {module}")
    source = _DSH_MODULE.read_bytes()
    present = module.is_file()
    if present and module.read_bytes() != source:
        raise IntegrationConfigError(f"观察器文件内容不同，已保留 {module}")
    if executable is None:
        return False, entry is not None and present
    if not present:
        # Publish the complete module before a new profile can reference it.
        with tempfile.NamedTemporaryFile(dir=module.parent) as staged:
            staged.write(source)
            staged.flush()
            os.fsync(staged.fileno())
            os.link(staged.name, module)
    if entry is None:
        rows.append({"insert": [{"id": _DSH_ID, "name": module.as_uri(),
                                 "config": {"executable": executable}}]})
        _atomic_write_yaml(path, rows, mode=mode)
    return not present or entry is None, True


def _merge_hook_config(path: Path, target: _HookTarget, executable: str) -> bool:
    if target.format == "dsh":
        if not path.parent.is_dir():
            return False
        with _exclusive_lock(path.with_name(f".{path.name}.vibe-monitor.lock")):
            return _dsh_profile(path, executable)[0]
    if target.format == "hermes":
        return _merge_hermes_hook_config(path, target, executable)

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise IntegrationConfigError(f"拒绝修改符号链接 {path}")

    lock_path = path.with_name(f".{path.name}.vibe-monitor.lock")
    with _exclusive_lock(lock_path):
        document, existing_mode = _read_json_object(path)
        changed = False
        if target.format == "cursor":
            version = document.get("version")
            if version is None:
                document["version"] = 1
                changed = True
            elif isinstance(version, bool) or version != 1:
                raise IntegrationConfigError(
                    f"{path} 使用不支持的 Cursor Hook 版本 {version!r}"
                )
        hook_map = document.get("hooks") if target.wrapped else document
        if target.format == "antigravity":
            hook_map = document.setdefault("vibe-monitor", {"enabled": True})
            if not isinstance(hook_map, dict):
                raise IntegrationConfigError(f"{path} 中的 vibe-monitor 必须是 JSON 对象")
            if "enabled" in hook_map and not isinstance(hook_map["enabled"], bool):
                raise IntegrationConfigError(f"{path} 中的 vibe-monitor.enabled 必须是布尔值")
            if hook_map.get("enabled") is False:
                return False
        if target.wrapped:
            if hook_map is None:
                hook_map = {}
                document["hooks"] = hook_map
            elif not isinstance(hook_map, dict):
                raise IntegrationConfigError(f"{path} 中的 hooks 必须是 JSON 对象")

        for event_name, matcher in target.hooks:
            groups = hook_map.get(event_name)
            if groups is None:
                groups = []
                hook_map[event_name] = groups
            if not isinstance(groups, list):
                raise IntegrationConfigError(f"{path} 中的 {event_name} 必须是 JSON 数组")
            if _event_has_monitor_hook(
                groups,
                target.provider,
                format=target.format,
                matcher=matcher,
                event_name=event_name,
            ):
                if (
                    _former_mobile_hook(
                        target.provider,
                        event_name,
                        matcher,
                    )
                    and _set_monitor_hook_timeout(
                        groups,
                        target.provider,
                        _DEFAULT_HOOK_TIMEOUT_SECONDS,
                        format=target.format,
                        matcher=matcher,
                    )
                ):
                    changed = True
                continue
            groups.append(
                _hook_group(
                    target.provider,
                    executable,
                    event_name,
                    matcher,
                    format=target.format,
                )
            )
            changed = True

        if changed:
            _atomic_write_json(path, document, mode=existing_mode or 0o600)
        return changed


def _hook_config_complete(path: Path, target: _HookTarget) -> bool:
    if target.format == "dsh":
        return _dsh_profile(path)[1]
    if target.format == "hermes":
        return _hermes_hook_config_complete(path, target)

    if not path.exists():
        return False
    if path.is_symlink():
        raise IntegrationConfigError(f"拒绝读取符号链接 {path}")
    document, _mode = _read_json_object(path)
    if target.format == "cursor" and document.get("version") != 1:
        return False
    hook_map = document.get("hooks") if target.wrapped else document
    if target.format == "antigravity":
        hook_map = document.get("vibe-monitor")
        if isinstance(hook_map, dict) and "enabled" in hook_map and not isinstance(hook_map["enabled"], bool):
            raise IntegrationConfigError(f"{path} 中的 vibe-monitor.enabled 必须是布尔值")
        if isinstance(hook_map, dict) and hook_map.get("enabled") is False:
            return False
    if not isinstance(hook_map, dict):
        return False
    return all(
        isinstance(hook_map.get(event_name), list)
        and _event_has_monitor_hook(
            hook_map[event_name],
            target.provider,
            format=target.format,
            matcher=matcher,
            event_name=event_name,
        )
        for event_name, matcher in target.hooks
    )


def _hook_group(
    provider: str,
    executable: str,
    event_name: str,
    matcher: str,
    *,
    format: str,
) -> dict[str, Any]:
    if format == "antigravity":
        command = {
            "type": "command",
            "command": f"{shlex.quote(executable)} hook {provider} --event {event_name}",
            "timeout": _DEFAULT_HOOK_TIMEOUT_SECONDS,
        }
        return {"matcher": matcher, "hooks": [command]} if matcher else command
    if format == "cursor":
        return {
            "command": f"{shlex.quote(executable)} hook {provider}",
            "timeout": _DEFAULT_HOOK_TIMEOUT_SECONDS,
        }
    if format == "hermes":
        return {
            "command": f"{shlex.quote(executable)} hook {provider}",
            "timeout": _DEFAULT_HOOK_TIMEOUT_SECONDS,
        }
    command: dict[str, Any] = {
        "type": "command",
        "command": f"{shlex.quote(executable)} hook {provider}",
        "timeout": (
            3 if provider == "codex" and event_name in {"Interrupt", "SessionEnd"}
            else _DEFAULT_HOOK_TIMEOUT_SECONDS
        ),
    }
    if provider == "codex" and event_name == "SessionStart":
        command["statusMessage"] = "Updating AI status"
    return {"matcher": matcher, "hooks": [command]}


def _event_has_monitor_hook(
    groups: Sequence[Any],
    provider: str,
    *,
    format: str,
    matcher: str | None = None,
    event_name: str | None = None,
) -> bool:
    for group in groups:
        if not isinstance(group, Mapping):
            continue
        direct = format in _DIRECT_HOOK_FORMATS or (format == "antigravity" and not matcher)
        if matcher is not None and not direct:
            configured_matcher = group.get("matcher", "")
            if not isinstance(configured_matcher, str) or configured_matcher != matcher:
                continue
        commands = (
            [group] if direct else group.get("hooks")
        )
        if not isinstance(commands, list):
            continue
        for command in commands:
            if not isinstance(command, Mapping):
                continue
            raw = command.get("command")
            if not isinstance(raw, str):
                continue
            try:
                tokens = shlex.split(raw)
            except ValueError:
                continue
            if format == "antigravity":
                if (command.get("type") == "command" and len(tokens) >= 5
                        and Path(tokens[-5]).name == "vibe-monitor"
                        and tokens[-4:] == ["hook", provider, "--event", event_name]):
                    return True
                continue
            if (
                len(tokens) >= 3
                and Path(tokens[-3]).name == "vibe-monitor"
                and tokens[-2:] == ["hook", provider]
            ):
                return True
    return False


def _set_monitor_hook_timeout(
    groups: Sequence[Any],
    provider: str,
    timeout: int,
    *,
    format: str,
    matcher: str | None = None,
) -> bool:
    changed = False
    for group in groups:
        if not isinstance(group, Mapping):
            continue
        if (
            matcher is not None
            and format not in _DIRECT_HOOK_FORMATS
            and group.get("matcher", "") != matcher
        ):
            continue
        commands = [group] if format in _DIRECT_HOOK_FORMATS else group.get("hooks")
        if not isinstance(commands, list):
            continue
        for command in commands:
            if not isinstance(command, dict):
                continue
            value = command.get("command")
            if (
                isinstance(value, str)
                and _command_is_monitor_hook(value, provider)
                and command.get("timeout") == 620
            ):
                command["timeout"] = timeout
                changed = True
    return changed


def _former_mobile_hook(
    provider: str,
    event_name: str,
    matcher: str,
) -> bool:
    # Preserve existing Codex definitions: their timeout participates in native
    # Hook trust. The observer executable returns immediately regardless of the
    # old upper bound; changing it would disable an otherwise trusted Hook.
    return (
        event_name == "PermissionRequest" and provider == "claude"
    ) or (
        provider == "claude"
        and event_name == "PreToolUse"
        and matcher == "AskUserQuestion|ExitPlanMode"
    )


def _merge_hermes_hook_config(
    path: Path, target: _HookTarget, executable: str
) -> bool:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise IntegrationConfigError(f"拒绝修改符号链接 {path}")

    lock_path = path.with_name(f".{path.name}.vibe-monitor.lock")
    with _exclusive_lock(lock_path):
        document, existing_mode = _read_yaml_mapping(path)
        hook_map = document.get("hooks")
        if hook_map is None:
            hook_map = {}
            document["hooks"] = hook_map
        elif not isinstance(hook_map, Mapping):
            raise IntegrationConfigError(f"{path} 中的 hooks 必须是 YAML 对象")

        changed = False
        for event_name, matcher in target.hooks:
            entries = hook_map.get(event_name)
            if entries is None:
                entries = []
                hook_map[event_name] = entries
            if not isinstance(entries, list):
                raise IntegrationConfigError(
                    f"{path} 中的 {event_name} 必须是 YAML 数组"
                )
            if _event_has_monitor_hook(entries, target.provider, format="hermes"):
                continue
            entries.append(
                _hook_group(
                    target.provider,
                    executable,
                    event_name,
                    matcher,
                    format="hermes",
                )
            )
            changed = True

        if changed:
            _atomic_write_yaml(path, document, mode=existing_mode or 0o600)
        return changed


def _hermes_hook_config_complete(path: Path, target: _HookTarget) -> bool:
    if not path.exists():
        return False
    document, _mode = _read_yaml_mapping(path)
    hook_map = document.get("hooks")
    if not isinstance(hook_map, Mapping):
        return False
    return all(
        isinstance(hook_map.get(event_name), list)
        and _event_has_monitor_hook(
            hook_map[event_name], target.provider, format="hermes"
        )
        for event_name, _matcher in target.hooks
    )


def _hermes_hooks_approved(
    config_path: Path, allowlist_path: Path, target: _HookTarget
) -> bool:
    document, _mode = _read_yaml_mapping(config_path)
    hook_map = document.get("hooks")
    if not isinstance(hook_map, Mapping) or not allowlist_path.exists():
        return False
    allowlist, _allowlist_mode = _read_json_object(allowlist_path)
    raw_approvals = allowlist.get("approvals")
    if not isinstance(raw_approvals, list):
        return False
    approved = {
        (entry.get("event"), entry.get("command"))
        for entry in raw_approvals
        if isinstance(entry, Mapping)
        and isinstance(entry.get("event"), str)
        and isinstance(entry.get("command"), str)
    }

    for event_name, _matcher in target.hooks:
        entries = hook_map.get(event_name)
        if not isinstance(entries, list):
            return False
        commands = [
            entry.get("command")
            for entry in entries
            if isinstance(entry, Mapping)
            and isinstance(entry.get("command"), str)
            and _command_is_monitor_hook(entry["command"], target.provider)
        ]
        if not commands or not any((event_name, command) in approved for command in commands):
            return False
    return True


def _command_is_monitor_hook(command: str, provider: str) -> bool:
    try:
        tokens = shlex.split(command)
    except ValueError:
        return False
    return (
        len(tokens) >= 3
        and Path(tokens[-3]).name == "vibe-monitor"
        and tokens[-2:] == ["hook", provider]
    )


def _read_json_object(path: Path) -> tuple[dict[str, Any], int | None]:
    if not path.exists():
        return {}, None
    file_stat = path.lstat()
    if stat.S_ISLNK(file_stat.st_mode):
        raise IntegrationConfigError(f"拒绝修改符号链接 {path}")
    if not stat.S_ISREG(file_stat.st_mode):
        raise IntegrationConfigError(f"拒绝修改非普通文件 {path}")
    try:
        with path.open("r", encoding="utf-8") as handle:
            document = json.load(handle)
    except json.JSONDecodeError as error:
        raise IntegrationConfigError(
            f"{path} 不是有效 JSON（第 {error.lineno} 行）"
        ) from error
    if not isinstance(document, dict):
        raise IntegrationConfigError(f"{path} 的顶层必须是 JSON 对象")
    return copy.deepcopy(document), stat.S_IMODE(file_stat.st_mode)


def _read_yaml_mapping(path: Path) -> tuple[dict[str, Any], int | None]:
    if not path.exists():
        return {}, None
    file_stat = path.lstat()
    if stat.S_ISLNK(file_stat.st_mode):
        raise IntegrationConfigError(f"拒绝修改符号链接 {path}")
    if not stat.S_ISREG(file_stat.st_mode):
        raise IntegrationConfigError(f"拒绝修改非普通文件 {path}")

    yaml = _round_trip_yaml()
    try:
        with path.open("r", encoding="utf-8") as handle:
            document = yaml.load(handle)
    except Exception as error:
        raise IntegrationConfigError(f"{path} 不是有效 YAML") from error
    if document is None:
        document = {}
    if not isinstance(document, dict):
        raise IntegrationConfigError(f"{path} 的顶层必须是 YAML 对象")
    return document, stat.S_IMODE(file_stat.st_mode)


def _atomic_write_json(path: Path, document: Mapping[str, Any], *, mode: int) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    temporary = Path(temporary_name)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, mode)
        handle = os.fdopen(descriptor, "w", encoding="utf-8")
        descriptor = -1
        with handle:
            json.dump(document, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        if path.is_symlink():
            raise IntegrationConfigError(f"拒绝替换符号链接 {path}")
        os.replace(temporary, path)
        if os.name != "nt":
            directory_fd = os.open(
                path.parent,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
            )
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _atomic_write_yaml(path: Path, document: Mapping[str, Any] | list, *, mode: int) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    temporary = Path(temporary_name)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, mode)
        handle = os.fdopen(descriptor, "w", encoding="utf-8")
        descriptor = -1
        with handle:
            _round_trip_yaml().dump(document, handle)
            handle.flush()
            os.fsync(handle.fileno())
        if path.is_symlink():
            raise IntegrationConfigError(f"拒绝替换符号链接 {path}")
        os.replace(temporary, path)
        if os.name != "nt":
            directory_fd = os.open(
                path.parent,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
            )
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _round_trip_yaml() -> YAML:
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.default_flow_style = False
    yaml.indent(mapping=2, sequence=4, offset=2)
    return yaml


@contextmanager
def _exclusive_lock(path: Path) -> Iterator[None]:
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.name != "nt":
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        if os.name != "nt":
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _monitor_executable(command_finder: Callable[[str], str | None]) -> str:
    system_binary = Path("/usr/bin/vibe-monitor")
    if system_binary.is_file() and os.access(system_binary, os.X_OK):
        return str(system_binary)
    found = command_finder("vibe-monitor")
    if found:
        return str(Path(found).resolve())
    invoked = Path(sys.argv[0]).expanduser()
    if invoked.name == "vibe-monitor" and invoked.is_file():
        return str(invoked.resolve())
    return "vibe-monitor"


def _older_process_is_running(
    config_path: Path,
    *,
    proc_root: Path,
    markers: tuple[str, ...],
) -> bool:
    try:
        configured_at = config_path.stat().st_mtime
        uptime = float((proc_root / "uptime").read_text(encoding="ascii").split()[0])
        booted_at = time.time() - uptime
        ticks_per_second = os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError):
        return False

    try:
        process_directories = tuple(proc_root.iterdir())
    except OSError:
        return False
    for process_dir in process_directories:
        if not process_dir.name.isdigit():
            continue
        try:
            command = (
                (process_dir / "cmdline")
                .read_bytes()
                .replace(b"\0", b" ")
                .decode("utf-8", errors="replace")
                .lower()
            )
            if not any(marker in command for marker in markers):
                continue
            raw_stat = (process_dir / "stat").read_text(encoding="ascii")
            fields = raw_stat.rsplit(")", 1)[1].split()
            started_at = booted_at + int(fields[19]) / ticks_per_second
        except (OSError, IndexError, ValueError):
            continue
        if started_at < configured_at:
            return True
    return False


def _one_line(error: BaseException) -> str:
    return (" ".join(str(error).split()) or error.__class__.__name__)[:240]
