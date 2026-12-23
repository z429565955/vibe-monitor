from __future__ import annotations

import os
import logging
import math
import hashlib
import stat
import subprocess
import tempfile
import tomllib
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from .paths import config_file


LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DesktopNotificationConfig:
    enabled: bool = True
    include_summary: bool = False


@dataclass(frozen=True, slots=True)
class WeComConfig:
    enabled: bool = False
    webhook_url: str | None = None
    mention_user_ids: tuple[str, ...] = ()
    timeout_seconds: float = 5.0
    include_summary: bool = False


@dataclass(frozen=True, slots=True)
class FeishuBotConfig:
    provider: str
    app_id: str
    app_secret: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class FeishuProjectConfig:
    path: str
    chat_id: str
    completion_notifications: bool | None = None


FEISHU_BOT_PROVIDERS = ("codex", "claude", "cursor", "devin", "hermes", "antigravity", "deepseek")


def project_routing_keys(project: str | None) -> tuple[str, ...]:
    """Identify the actual directory and ancestors, including for reply checks."""
    if not project or not Path(project).expanduser().is_absolute():
        return ()
    directory = Path(project).expanduser().resolve()
    return tuple(
        hashlib.sha256(str(root).encode("utf-8")).hexdigest()
        for root in (directory, *directory.parents)
    )


def git_worktree_roots(project: str | None) -> tuple[Path, ...]:
    """Read Git's registered checkout roots without trusting inherited Git state."""
    if not project or not Path(project).expanduser().is_absolute():
        return ()
    directory = Path(project).expanduser().resolve()
    if not directory.is_dir():
        return ()
    # A Hook may inherit GIT_DIR/GIT_WORK_TREE from another checkout. Resolve
    # this event's directory independently; this command never changes Git state.
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment.update(LC_ALL="C", GIT_OPTIONAL_LOCKS="0")
    try:
        result = subprocess.run(
            ["git", "-C", str(directory), "worktree", "list", "--porcelain", "-z"],
            capture_output=True, text=True, timeout=2, env=environment,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        LOGGER.warning("Git worktree routing unavailable (%s); using directory/default routes", type(error).__name__)
        return ()
    if result.returncode:
        if not result.stderr.startswith("fatal: not a git repository (or any"):
            LOGGER.warning("Git worktree lookup failed (exit %s); using directory/default routes", result.returncode)
        return ()
    records = [record.split("\0") for record in result.stdout.split("\0\0") if record]
    if not records or any(not record[0].startswith("worktree ") for record in records):
        LOGGER.warning("Invalid Git worktree listing; using directory/default routes")
        return ()
    if "bare" in records[0]:
        return ()  # A bare repository has no main working directory to inherit.
    roots = [Path(record[0][len("worktree "):]) for record in records]
    if any(not root.is_absolute() for root in roots):
        LOGGER.warning("Invalid Git worktree paths; using directory/default routes")
        return ()
    roots = [root.resolve() for root in roots]
    return tuple(roots)


def project_notification_keys(project: str | None) -> tuple[str, ...]:
    """Actual directory keys followed by the Git main checkout's routing keys."""
    keys = project_routing_keys(project)
    if not keys:
        return keys
    directory = Path(project).expanduser().resolve()
    roots = git_worktree_roots(project)
    if not roots or not any(directory.is_relative_to(root) for root in roots[1:]):
        return keys
    return tuple(dict.fromkeys((*keys, *project_routing_keys(str(roots[0])))))


@dataclass(frozen=True, slots=True)
class FeishuConfig:
    enabled: bool = False
    app_id: str | None = None
    app_secret: str | None = field(default=None, repr=False)
    receive_id: str | None = None
    receive_id_type: str = "open_id"
    allowed_operator_open_ids: tuple[str, ...] = ()
    timeout_seconds: float = 30.0
    include_summary: bool = False
    domain: str = "https://open.feishu.cn"
    bots: tuple[FeishuBotConfig, ...] = ()
    projects: tuple[FeishuProjectConfig, ...] = ()
    auto_worktree_groups: bool = False
    codex_reply_project: str | None = None
    codex_reply_all_projects: bool = False
    codex_reply_operator_open_ids: tuple[str, ...] = ()
    claude_reply_project: str | None = None
    claude_reply_all_project_groups: bool = False
    claude_reply_default_enabled: bool = False
    claude_reply_operator_open_ids: tuple[str, ...] = ()
    completion_notifications: bool = True

    def completion_enabled_from_keys(self, keys: tuple[str, ...]) -> bool:
        """Inherit the nearest explicit setting, then the Feishu default."""
        settings = {
            project_routing_keys(route.path)[0]: route.completion_notifications
            for route in self.projects if route.completion_notifications is not None
        }
        return next((settings[key] for key in keys if key in settings), self.completion_notifications)

    def project_chat(self, project: str | None) -> str | None:
        """Prefer explicit directory routes, then inherit a Git main worktree."""
        if not project or not Path(project).expanduser().is_absolute():
            return None
        directory = Path(project).expanduser().resolve()
        matches = [
            (Path(route.path).expanduser().resolve(), route.chat_id)
            for route in self.projects
        ]
        matches = [(root, chat) for root, chat in matches if directory.is_relative_to(root)]
        if matches:
            return max(matches, key=lambda item: len(item[0].parts))[1]
        return self.project_chat_from_keys(project_notification_keys(project)) if self.projects else None

    def project_chat_from_keys(self, keys: tuple[str, ...]) -> str | None:
        routes = {project_routing_keys(route.path)[0]: route.chat_id for route in self.projects}
        return next((routes[key] for key in keys if key in routes), None)


@dataclass(frozen=True, slots=True)
class NotificationConfig:
    completion_delay_seconds: float = 5.0
    desktop: DesktopNotificationConfig = field(default_factory=DesktopNotificationConfig)
    wecom: WeComConfig = field(default_factory=WeComConfig)
    feishu: FeishuConfig = field(default_factory=FeishuConfig)
    smart_notifications: bool = False


@dataclass(frozen=True, slots=True)
class AppConfig:
    notifications: NotificationConfig = field(default_factory=NotificationConfig)


class ConfigValidationError(ValueError):
    """Raised when a settings form cannot safely be persisted."""


def load_config(
    path: Path | None = None,
    *,
    apply_environment: bool = True,
) -> AppConfig:
    source = path or config_file()
    raw: Mapping[str, Any] = {}
    if source.exists():
        if os.name != "nt" and stat.S_IMODE(source.stat().st_mode) & 0o077:
            LOGGER.warning("configuration permissions are too broad; use chmod 600 %s", source)
        with source.open("rb") as handle:
            raw = tomllib.load(handle)

    notifications = _mapping(raw.get("notifications"))
    desktop = _mapping(notifications.get("desktop"))
    wecom = _mapping(notifications.get("wecom"))
    feishu = _mapping(notifications.get("feishu"))

    env_webhook = (
        os.environ.get("VIBE_MONITOR_WECOM_WEBHOOK") if apply_environment else None
    )
    webhook = env_webhook or _optional_string(wecom.get("webhook_url"))
    enabled = _boolean(wecom.get("enabled"), default=bool(env_webhook))

    mentions_raw = wecom.get("mention_user_ids", ())
    mentions = tuple(str(item) for item in mentions_raw) if isinstance(mentions_raw, list) else ()

    feishu_app_id = (
        os.environ.get("VIBE_MONITOR_FEISHU_APP_ID") if apply_environment else None
    ) or _optional_string(feishu.get("app_id"))
    feishu_app_secret = (
        os.environ.get("VIBE_MONITOR_FEISHU_APP_SECRET")
        if apply_environment
        else None
    ) or _optional_string(feishu.get("app_secret"))
    feishu_receive_id = (
        os.environ.get("VIBE_MONITOR_FEISHU_RECEIVE_ID")
        if apply_environment
        else None
    ) or _optional_string(feishu.get("receive_id"))
    feishu_env_ready = bool(feishu_app_id and feishu_app_secret and feishu_receive_id)
    allowed_operators_raw = feishu.get("allowed_operator_open_ids", ())
    allowed_operators = (
        tuple(
            item.strip()
            for item in allowed_operators_raw
            if isinstance(item, str) and item.strip()
        )
        if isinstance(allowed_operators_raw, list)
        else ()
    )

    config = AppConfig(
        notifications=NotificationConfig(
            smart_notifications=_boolean(notifications.get("smart_notifications"), default=False),
            completion_delay_seconds=_number(
                notifications.get("completion_delay_seconds"), default=5.0, minimum=0.0
            ),
            desktop=DesktopNotificationConfig(
                enabled=_boolean(desktop.get("enabled"), default=True),
                include_summary=_boolean(desktop.get("include_summary"), default=False),
            ),
            wecom=WeComConfig(
                enabled=enabled,
                webhook_url=webhook,
                mention_user_ids=mentions,
                timeout_seconds=_number(
                    wecom.get("timeout_seconds"), default=5.0, minimum=0.001
                ),
                include_summary=_boolean(wecom.get("include_summary"), default=False),
            ),
            feishu=FeishuConfig(
                enabled=_boolean(feishu.get("enabled"), default=feishu_env_ready),
                completion_notifications=_completion_boolean(feishu.get("completion_notifications", True)),
                app_id=feishu_app_id,
                app_secret=feishu_app_secret,
                receive_id=feishu_receive_id,
                receive_id_type=_choice(
                    feishu.get("receive_id_type"),
                    default="open_id",
                    choices={"open_id", "user_id", "union_id", "chat_id", "email"},
                ),
                allowed_operator_open_ids=allowed_operators,
                timeout_seconds=_number(
                    feishu.get("timeout_seconds"), default=30.0, minimum=0.001
                ),
                include_summary=_boolean(
                    feishu.get("include_summary"), default=False
                ),
                domain=_choice(
                    feishu.get("domain"),
                    default="https://open.feishu.cn",
                    choices={
                        "https://open.feishu.cn",
                        "https://open.larksuite.com",
                    },
                ),
                bots=_load_feishu_bots(feishu.get("bots", [])),
                projects=_load_feishu_projects(feishu.get("projects", [])),
                auto_worktree_groups=_boolean(feishu.get("auto_worktree_groups"), default=False),
                claude_reply_project=_optional_string(feishu.get("claude_reply_project")),
                claude_reply_all_project_groups=_boolean(feishu.get("claude_reply_all_project_groups"), default=False),
                claude_reply_default_enabled=_boolean(feishu.get("claude_reply_default_enabled"), default=False),
                claude_reply_operator_open_ids=_load_reply_operators(
                    feishu.get("claude_reply_operator_open_ids", []),
                ),
                codex_reply_project=_optional_string(feishu.get("codex_reply_project")),
                codex_reply_all_projects=_boolean(feishu.get("codex_reply_all_projects"), default=False),
                codex_reply_operator_open_ids=_load_reply_operators(
                    feishu.get("codex_reply_operator_open_ids", []),
                ),
            ),
        )
    )
    _validate_codex_replies(config.notifications.feishu)
    _validate_claude_replies(config.notifications.feishu)
    return config


def validate_config(config: AppConfig) -> None:
    """Validate values entered through the settings UI before replacing a file."""

    notifications = config.notifications
    _validate_number(
        notifications.completion_delay_seconds,
        label="完成通知延迟",
        minimum=0.0,
    )

    wecom = notifications.wecom
    _validate_number(wecom.timeout_seconds, label="企业微信超时", minimum=0.001)
    if wecom.enabled and wecom.webhook_url and not _is_wecom_webhook_url(
        wecom.webhook_url
    ):
        raise ConfigValidationError(
            "企业微信 Webhook 必须是 qyapi.weixin.qq.com 的官方 HTTPS 群机器人地址。"
        )

    feishu = notifications.feishu
    _completion_boolean(feishu.completion_notifications)
    _validate_feishu_routes(feishu.bots, feishu.projects)
    if feishu.auto_worktree_groups and (
        not feishu.allowed_operator_open_ids
        or any(not operator.startswith("ou_") for operator in feishu.allowed_operator_open_ids)
    ):
        raise ConfigValidationError("自动建立 worktree 群需要填写默认机器人的操作人 Open ID。")
    _validate_codex_replies(feishu)
    _validate_claude_replies(feishu)
    _validate_number(feishu.timeout_seconds, label="飞书超时", minimum=0.001)
    if feishu.receive_id_type not in {
        "open_id",
        "user_id",
        "union_id",
        "chat_id",
        "email",
    }:
        raise ConfigValidationError("飞书接收者 ID 类型无效。")
    if feishu.domain not in {
        "https://open.feishu.cn",
        "https://open.larksuite.com",
    }:
        raise ConfigValidationError("请选择飞书中国版或 Lark 国际版官方域名。")


def serialize_config(config: AppConfig) -> str:
    """Render the complete supported configuration as deterministic TOML."""

    validate_config(config)
    notifications = config.notifications
    desktop = notifications.desktop
    wecom = notifications.wecom
    feishu = notifications.feishu
    return f"""# Vibe Monitor settings. This file is managed by the graphical settings window.

[notifications]
smart_notifications = {_toml_boolean(notifications.smart_notifications)}
completion_delay_seconds = {_toml_number(notifications.completion_delay_seconds)}

[notifications.desktop]
enabled = {_toml_boolean(desktop.enabled)}
include_summary = {_toml_boolean(desktop.include_summary)}

[notifications.wecom]
enabled = {_toml_boolean(wecom.enabled)}
webhook_url = {_toml_string(wecom.webhook_url or "")}
mention_user_ids = {_toml_string_list(wecom.mention_user_ids)}
timeout_seconds = {_toml_number(wecom.timeout_seconds)}
include_summary = {_toml_boolean(wecom.include_summary)}

[notifications.feishu]
enabled = {_toml_boolean(feishu.enabled)}
completion_notifications = {_toml_boolean(feishu.completion_notifications)}
app_id = {_toml_string(feishu.app_id or "")}
app_secret = {_toml_string(feishu.app_secret or "")}
receive_id = {_toml_string(feishu.receive_id or "")}
receive_id_type = {_toml_string(feishu.receive_id_type)}
allowed_operator_open_ids = {_toml_string_list(feishu.allowed_operator_open_ids)}
timeout_seconds = {_toml_number(feishu.timeout_seconds)}
include_summary = {_toml_boolean(feishu.include_summary)}
domain = {_toml_string(feishu.domain)}
auto_worktree_groups = {_toml_boolean(feishu.auto_worktree_groups)}
codex_reply_project = {_toml_string(feishu.codex_reply_project or "")}
codex_reply_all_projects = {_toml_boolean(feishu.codex_reply_all_projects)}
codex_reply_operator_open_ids = {_toml_string_list(feishu.codex_reply_operator_open_ids)}
claude_reply_project = {_toml_string(feishu.claude_reply_project or "")}
claude_reply_all_project_groups = {_toml_boolean(feishu.claude_reply_all_project_groups)}
claude_reply_default_enabled = {_toml_boolean(feishu.claude_reply_default_enabled)}
claude_reply_operator_open_ids = {_toml_string_list(feishu.claude_reply_operator_open_ids)}
""" + "".join(
        "\n[[notifications.feishu.bots]]\n"
        f"provider = {_toml_string(bot.provider)}\n"
        f"app_id = {_toml_string(bot.app_id)}\n"
        f"app_secret = {_toml_string(bot.app_secret)}\n"
        for bot in feishu.bots
    ) + "".join(
        "\n[[notifications.feishu.projects]]\n"
        f"path = {_toml_string(route.path)}\n"
        f"chat_id = {_toml_string(route.chat_id)}\n"
        + (f"completion_notifications = {_toml_boolean(route.completion_notifications)}\n"
           if route.completion_notifications is not None else "")
        for route in feishu.projects
    )


def save_config(
    config: AppConfig, path: Path | None = None, *, expected: AppConfig | None = None,
) -> Path:
    """Persist privately; reject stale settings instead of losing new group routes."""
    destination = path or config_file()
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # The daemon can add a group while a settings window is still open.
    # Serialize the compare and replacement across those two processes.
    descriptor = os.open(destination.with_suffix(destination.suffix + ".lock"),
                         os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if os.name != "nt":
            import fcntl
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        if expected is not None and load_config(destination, apply_environment=False) != expected:
            raise ConfigValidationError("配置已更新（可能新增了 worktree 群），请重新打开设置后再保存。")
        return _write_config(config, destination)
    finally:
        os.close(descriptor)


def _write_config(config: AppConfig, destination: Path) -> Path:
    content = serialize_config(config)
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if destination.is_symlink():
        raise OSError(f"refusing to replace symbolic-link configuration: {destination}")

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
    )
    temporary = Path(temporary_name)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            descriptor = -1
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
        destination.chmod(0o600)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return destination


def example_config() -> str:
    return """# vibe-monitor configuration
# Recommended: use the panel menu's graphical Settings window. This file is
# retained for advanced/manual configuration.

[notifications]
smart_notifications = false
completion_delay_seconds = 5

[notifications.desktop]
enabled = true
include_summary = false

[notifications.wecom]
enabled = false
# Treat the complete webhook URL as a secret. You can instead set
# VIBE_MONITOR_WECOM_WEBHOOK in the service environment.
webhook_url = ""
mention_user_ids = []
timeout_seconds = 5
# Privacy default: only send provider, state, and project basename.
include_summary = false

[notifications.feishu]
enabled = false
# Default for reply/completion cards and summary attachments; alerts still send.
completion_notifications = true
# Prefer VIBE_MONITOR_FEISHU_APP_ID, VIBE_MONITOR_FEISHU_APP_SECRET, and
# VIBE_MONITOR_FEISHU_RECEIVE_ID in ~/.config/vibe-monitor/environment.
app_id = ""
app_secret = ""
receive_id = ""
receive_id_type = "open_id"
allowed_operator_open_ids = []
# Opt in: create one private group per linked worktree of configured projects.
# Requires group creation/read/list permissions on the default bot.
auto_worktree_groups = false
# Includes file upload and file-message delivery for Markdown attachments.
timeout_seconds = 30
include_summary = false
domain = "https://open.feishu.cn"
# All-project replies include the default recipient and use its operator allowlist.
# Otherwise codex_reply_project selects one project; Codex IDs belong to its bot.
codex_reply_project = ""
codex_reply_all_projects = false
codex_reply_operator_open_ids = []
# Claude: configured project groups, started with vibe-monitor claude.
claude_reply_project = ""
claude_reply_all_project_groups = false
# Unmapped projects: use the default bot and allowed_operator_open_ids.
claude_reply_default_enabled = false
claude_reply_operator_open_ids = []
"""


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _load_reply_operators(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ConfigValidationError("回复操作人必须是 Open ID 列表。")
    return tuple(item.strip() for item in value)


def _validate_claude_replies(config: FeishuConfig) -> None:
    if config.claude_reply_default_enabled and (not config.allowed_operator_open_ids or any(
        not value.startswith("ou_") or len(value) <= 3 for value in config.allowed_operator_open_ids
    )):
        raise ConfigValidationError("启用默认入口的 Claude 回复前，请填写默认机器人的操作人 Open ID 白名单。")
    if any(not value.startswith("ou_") or len(value) <= 3
           for value in config.claude_reply_operator_open_ids):
        raise ConfigValidationError("Claude 回复操作人必须使用该 Claude 机器人对应的 Open ID。")
    if not config.claude_reply_project and not config.claude_reply_all_project_groups:
        return
    if config.claude_reply_all_project_groups:
        if not config.projects:
            raise ConfigValidationError("启用 Claude 项目群回复前，请至少配置一个项目群。")
    else:
        project = Path(config.claude_reply_project).expanduser()
        if not project.is_absolute() or not any(
            Path(route.path).expanduser().resolve() == project.resolve() for route in config.projects
        ):
            raise ConfigValidationError("Claude 回复项目必须填写已配置项目群的完整目录。")
    if not any(bot.provider == "claude" for bot in config.bots):
        raise ConfigValidationError("启用 Claude 回复前，请配置独立的 Claude 通知机器人。")
    if not config.claude_reply_operator_open_ids:
        raise ConfigValidationError("启用 Claude 回复前，请填写 Claude 机器人对应的操作人 Open ID。")


def _validate_codex_replies(config: FeishuConfig) -> None:
    if any(not value.startswith("ou_") or len(value) <= 3
           for value in config.codex_reply_operator_open_ids):
        raise ConfigValidationError("Codex 回复操作人必须使用该 Codex 机器人对应的 Open ID。")
    if not config.codex_reply_project and not config.codex_reply_all_projects:
        return
    if not config.codex_reply_all_projects:
        project = Path(config.codex_reply_project).expanduser()
        if (not project.is_absolute() or not any(
            Path(route.path).expanduser().resolve() == project.resolve() for route in config.projects
        )):
            raise ConfigValidationError("Codex 回复项目必须填写已配置项目群的完整目录。")
    elif not config.allowed_operator_open_ids or any(
        not value.startswith("ou_") or len(value) <= 3 for value in config.allowed_operator_open_ids
    ):
        raise ConfigValidationError("启用所有 Codex 回复前，请填写默认机器人的操作人 Open ID 白名单。")
    if not any(bot.provider == "codex" for bot in config.bots):
        raise ConfigValidationError("启用 Codex 回复前，请配置独立的 Codex 通知机器人。")
    if not config.codex_reply_operator_open_ids:
        raise ConfigValidationError("启用 Codex 回复前，请填写 Codex 机器人对应的操作人 Open ID。")


def _route_table_list(value: Any, label: str) -> list[Mapping[str, Any]]:
    if not isinstance(value, list) or any(not isinstance(item, Mapping) for item in value):
        raise ConfigValidationError(f"飞书{label}必须是 TOML 表数组。")
    return value


def _load_feishu_bots(value: Any) -> tuple[FeishuBotConfig, ...]:
    bots = tuple(
        FeishuBotConfig(
            provider=(_optional_string(item.get("provider")) or "").lower(),
            app_id=_optional_string(item.get("app_id")) or "",
            app_secret=_optional_string(item.get("app_secret")) or "",
        )
        for item in _route_table_list(value, "AI 机器人")
    )
    _validate_feishu_routes(bots, ())
    return bots


def _load_feishu_projects(value: Any) -> tuple[FeishuProjectConfig, ...]:
    projects = tuple(
        FeishuProjectConfig(
            path=_optional_string(item.get("path")) or "",
            chat_id=_optional_string(item.get("chat_id")) or "",
            completion_notifications=(
                _completion_boolean(item["completion_notifications"])
                if "completion_notifications" in item else None
            ),
        )
        for item in _route_table_list(value, "项目群")
    )
    _validate_feishu_routes((), projects)
    return projects


def _validate_feishu_routes(
    bots: tuple[FeishuBotConfig, ...], projects: tuple[FeishuProjectConfig, ...],
) -> None:
    providers: set[str] = set()
    app_ids: set[str] = set()
    for bot in bots:
        if bot.provider not in FEISHU_BOT_PROVIDERS:
            raise ConfigValidationError("飞书 AI 机器人类型无效。")
        if bot.provider in providers or bot.app_id in app_ids:
            raise ConfigValidationError("每种 AI 和每个 App ID 只能配置一次。")
        if not bot.app_id.startswith("cli_") or not bot.app_secret.strip():
            raise ConfigValidationError("AI 机器人需要完整的 App ID 和 App Secret。")
        providers.add(bot.provider)
        app_ids.add(bot.app_id)
    roots: set[Path] = set()
    for route in projects:
        if route.completion_notifications is not None:
            _completion_boolean(route.completion_notifications)
        path = Path(route.path).expanduser()
        if not route.path.strip() or not path.is_absolute():
            raise ConfigValidationError("项目目录必须是绝对路径。")
        if path.resolve() in roots:
            raise ConfigValidationError("同一项目目录不能配置多个群聊。")
        if not route.chat_id.startswith("oc_"):
            raise ConfigValidationError("项目群 Chat ID 应是以 oc_ 开头的值。")
        roots.add(path.resolve())


def _completion_boolean(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ConfigValidationError("飞书完成推送开关必须是 true 或 false；项目省略此项时跟随上级。")
    return value


def _boolean(value: Any, *, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _number(
    value: Any,
    *,
    default: float,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        if (
            math.isfinite(number)
            and (minimum is None or number >= minimum)
            and (maximum is None or number <= maximum)
        ):
            return number
    return default


def _optional_string(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _choice(value: Any, *, default: str, choices: set[str]) -> str:
    return value if isinstance(value, str) and value in choices else default


def _validate_number(
    value: Any,
    *,
    label: str,
    minimum: float,
    maximum: float | None = None,
) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigValidationError(f"{label}必须是数字。")
    number = float(value)
    if not math.isfinite(number) or number < minimum:
        raise ConfigValidationError(f"{label}不能小于 {minimum:g} 秒。")
    if maximum is not None and number > maximum:
        raise ConfigValidationError(f"{label}不能大于 {maximum:g} 秒。")


def _is_wecom_webhook_url(value: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(value.strip())
        port = parsed.port
    except ValueError:
        return False
    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    keys = query.get("key", [])
    return (
        parsed.scheme.lower() == "https"
        and (parsed.hostname or "").lower() == "qyapi.weixin.qq.com"
        and parsed.path == "/cgi-bin/webhook/send"
        and parsed.username is None
        and parsed.password is None
        and port in (None, 443)
        and len(keys) == 1
        and bool(keys[0].strip())
    )


def _toml_boolean(value: bool) -> str:
    return "true" if value else "false"


def _toml_number(value: float) -> str:
    number = float(value)
    return str(int(number)) if number.is_integer() else format(number, ".15g")


def _toml_string(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\b", "\\b")
        .replace("\t", "\\t")
        .replace("\n", "\\n")
        .replace("\f", "\\f")
        .replace("\r", "\\r")
    )
    return f'"{escaped}"'


def _toml_string_list(values: tuple[str, ...]) -> str:
    return "[" + ", ".join(_toml_string(value) for value in values) + "]"
