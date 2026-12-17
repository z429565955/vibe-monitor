from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Sequence

from .config import example_config, load_config
from .daemon import serve
from .diagnostics import record as record_diagnostic
from .model import AgentEvent, Confidence, EventType
from .paths import config_file
from .transport import (
    clear_errors,
    ping,
    request_snapshot,
    send_event,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vibe-monitor", description="Monitor AI coding-agent status")
    parser.add_argument("--verbose", action="store_true", help="enable verbose logging")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("daemon", help="run the local background service")
    subparsers.add_parser("indicator", help="run the Ubuntu top-bar indicator")
    subparsers.add_parser("settings", help="open the graphical settings window")
    subparsers.add_parser("start", help="start the installed desktop services")
    subparsers.add_parser("status", help="print the current aggregate state")
    subparsers.add_parser("ping", help="check whether the daemon is reachable")
    subparsers.add_parser("clear-errors", help="acknowledge and clear failed sessions")
    subparsers.add_parser("antigravity-usage", help="receive the official Antigravity statusLine quota export")

    claude = subparsers.add_parser("claude", help="open Claude Code with Feishu reply Channels")
    claude.add_argument("claude_args", nargs=argparse.REMAINDER, help="native Claude options after --")
    subparsers.add_parser("claude-channel", help="internal Claude MCP stdio server")
    emit = subparsers.add_parser("emit", help="emit one normalized event")
    emit.add_argument("event_type", choices=[value.value for value in EventType])
    emit.add_argument("--provider", required=True)
    emit.add_argument("--session-id", required=True)
    emit.add_argument("--turn-id")
    emit.add_argument("--request-id")
    emit.add_argument("--project")
    emit.add_argument("--summary")
    emit.add_argument("--confidence", choices=[value.value for value in Confidence], default="high")

    hook = subparsers.add_parser("hook", help="read a native hook event from stdin")
    hook.add_argument(
        "provider",
        choices=[
            "codex",
            "claude",
            "cursor",
            "hermes",
            "devin",
            "antigravity",
        ],
    )
    hook.add_argument("--strict", action="store_true", help="fail if the daemon cannot be reached")
    hook.add_argument("--event", choices=["SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "Stop"],
                      help="Antigravity event name supplied by the hook command")

    integrations = subparsers.add_parser(
        "integrations",
        help="inspect or automatically configure installed AI tools",
    )
    integrations.add_argument(
        "--install",
        action="store_true",
        help="incrementally add missing hooks for detected tools",
    )

    init_config = subparsers.add_parser("init-config", help="create an example user configuration")
    init_config.add_argument("--force", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    try:
        if args.command == "antigravity-usage":
            from .antigravity_usage import collect_status_line
            try:
                raw = sys.stdin.read(1048577)
                if len(raw) > 1048576:
                    raise ValueError("oversized payload")
                collect_status_line(json.loads(raw))
            except (OSError, ValueError, RuntimeError):
                print("vibe-monitor: Antigravity 额度采集失败，请检查官方输出和本地目录权限", file=sys.stderr)
                return 1
            return 0
        if args.command == "claude":
            from .claude_channel import launch_claude
            launch_claude(args.claude_args)
            return 0
        if args.command == "claude-channel":
            from .claude_channel import ClaudeChannel
            ClaudeChannel().run()
            return 0
        if args.command == "daemon":
            _auto_configure_integrations()
            serve()
            return 0
        if args.command == "indicator":
            from .indicator import main as indicator_main

            return indicator_main()
        if args.command == "settings":
            from .settings import main as settings_main

            return settings_main()
        if args.command == "start":
            return _start_desktop_services()
        if args.command == "status":
            print(json.dumps(request_snapshot(), ensure_ascii=False, indent=2))
            return 0
        if args.command == "ping":
            print(json.dumps(ping(), ensure_ascii=False))
            return 0
        if args.command == "clear-errors":
            print(json.dumps(clear_errors(), ensure_ascii=False))
            return 0
        if args.command == "emit":
            event = AgentEvent(
                provider=args.provider,
                session_id=args.session_id,
                event_type=EventType(args.event_type),
                turn_id=args.turn_id,
                request_id=args.request_id,
                project=args.project,
                summary=args.summary,
                confidence=Confidence(args.confidence),
            )
            print(json.dumps(send_event(event.to_dict()), ensure_ascii=False))
            return 0
        if args.command == "hook":
            return _handle_hook(args.provider, strict=args.strict, event_name=args.event)
        if args.command == "integrations":
            return _handle_integrations(install=args.install)
        if args.command == "init-config":
            return _init_config(force=args.force)
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        print(f"vibe-monitor: {error}", file=sys.stderr)
        return 1
    parser.error("unknown command")
    return 2


def _handle_hook(
    provider: str,
    *,
    strict: bool,
    event_name: str | None = None,
) -> int:
    context: dict[str, Any] = {"provider": provider, "source_event": event_name}
    record_diagnostic("hook", "started", **context)
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValueError("hook input must be a JSON object")
        if provider == "antigravity":
            if not event_name:
                raise ValueError("Antigravity hooks require --event")
            payload["hook_event_name"] = event_name
        elif event_name:
            raise ValueError("--event is only supported for Antigravity hooks")
        context.update(
            source_event=payload.get("hook_event_name", payload.get("type")),
            session_id=payload.get("conversationId") or payload.get("session_id") or payload.get("conversation_id"),
        )
        if provider == "antigravity":
            context.update(
                fully_idle=payload.get("fullyIdle"), termination_reason=payload.get("terminationReason"),
                invocation=payload.get("invocationNum"), execution=payload.get("executionNum"),
                step=payload.get("stepIdx"),
            )
        record_diagnostic("hook", "received", **context)
        provider, payload = _enrich_hook_payload(provider, payload)

        if (
            provider == "codex"
            and payload.get("hook_event_name")
            and "transcript_path" in payload
            and payload["transcript_path"] is None
        ):
            # Memory consolidation also runs under the CLI and can finish
            # without a Stop hook. Ignore it before the first state update.
            cwd = payload.get("cwd")
            codex_home = os.environ.get("CODEX_HOME") or Path.home() / ".codex"
            memory_root = Path(codex_home) / "memories"
            if isinstance(cwd, str) and memory_root.is_absolute() and Path(cwd) == memory_root:
                record_diagnostic("hook", "ignored", reason="codex_memory", **context)
                return 0
            if _linux_codex_hook_is_app_server():
                record_diagnostic("hook", "ignored", reason="ephemeral", **context)
                return 0

        if payload.get("_vibe_monitor_unsupported_host") is True:
            record_diagnostic("hook", "ignored", reason="unsupported_host", **context)
            return 0

        if payload.get("_vibe_monitor_managed_by_hermes") is True:
            # Hermes has its own observer hooks for the outer turn. A nested
            # Claude CLI inherits the user's Claude hooks, but publishing that
            # duplicate lifecycle can leave a misleading sticky Claude error.
            record_diagnostic("hook", "ignored", reason="managed_by_hermes", **context)
            return 0

        if provider == "claude":
            from .claude_channel import close_session_channel, observe_claude_hook
            if payload.get("hook_event_name") == "SessionEnd":
                close_session_channel(str(payload.get("session_id", "")))
            else:
                observe_claude_hook(payload)

        from .integrations import normalize_hook

        events = normalize_hook(provider, payload)
        record_diagnostic("hook", "normalized", events=len(events), **context)
        for event in events:
            wire = event.to_dict()
            if provider == "antigravity" and event.event_type in {
                EventType.RUN_STARTED, EventType.USER_ACTION_REQUIRED,
            }:
                from .agy_process import hook_owner

                owner = hook_owner()
                if owner is not None:
                    # Keep process identity out of notifications and hook payloads.
                    wire["agy_owner"] = owner
            response = send_event(wire, timeout=0.75)
            record_diagnostic(
                "hook", "delivered", event=event,
                accepted=response.get("accepted") if isinstance(response, Mapping) else None,
            )

        return 0
    except Exception as error:
        record_diagnostic("hook", "failed", error=error, **context)
        print(f"vibe-monitor hook warning: {error}", file=sys.stderr)
        return 1 if strict else 0


def _enrich_hook_payload(provider: str, payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    enriched = dict(payload)
    if provider in {"devin", "devin-local", "devin_local", "devin-cli", "devin_cli"}:
        provider = "devin"
        project = os.environ.get("DEVIN_PROJECT_DIR")
        if project and Path(project).is_absolute():
            enriched["project_path"] = str(Path(project).resolve())
        if (enriched.get("hook_event_name") == "Stop" and project and Path(project).is_absolute()
                and isinstance(enriched.get("session_id"), str)):
            from .integrations.devin import last_reply
            enriched["last_assistant_message"] = last_reply(enriched["session_id"], project)
    if provider == "claude" and (
        os.environ.get("DEVIN_PROJECT_DIR")
        or any(
            argv and Path(argv[0]).name == "devin"
            for argv in _linux_ancestor_argv()
        )
    ):
        # Devin observes its own hooks. Suppress its imported Claude copy
        # before dispatching notifications.
        enriched["_vibe_monitor_unsupported_host"] = True
    elif provider == "claude" and _linux_parent_process_contains("hermes"):
        # Hermes owns the lifecycle of its nested Claude subprocesses.
        enriched["_vibe_monitor_managed_by_hermes"] = True
    return provider, enriched


def _linux_codex_hook_is_app_server() -> bool:
    """Identify the nearest Codex, so a nested CLI keeps its own notifications."""

    for argv in _linux_ancestor_argv():
        if not argv or Path(argv[0]).name != "codex":
            continue
        arguments = iter(argv[1:])
        for argument in arguments:
            if argument in {"-c", "--config", "--enable", "--disable"}:
                next(arguments, None)
            elif not argument.startswith("-"):
                return argument == "app-server"
        return False
    return False


def _linux_parent_process_contains(command_fragment: str) -> bool:
    """Check hook ancestry without relying on IDE-specific environment variables."""

    needle = command_fragment.lower()
    return any(needle in " ".join(argv).lower() for argv in _linux_ancestor_argv())


def _linux_ancestor_argv() -> Iterator[list[str]]:
    """Read the bounded parent chain used to identify the agent running a hook."""

    proc_root = Path("/proc")
    if os.name == "nt" or not proc_root.is_dir():
        return
    pid = os.getppid()
    for _ in range(12):
        if pid <= 1:
            return
        try:
            argv = [
                argument.decode("utf-8", errors="replace")
                for argument in (proc_root / str(pid) / "cmdline").read_bytes().split(b"\0")
                if argument
            ]
            raw_stat = (proc_root / str(pid) / "stat").read_text(encoding="utf-8")
            remainder = raw_stat.rsplit(")", 1)[1].split()
            parent_pid = int(remainder[1])
        except (OSError, IndexError, ValueError):
            return
        yield argv
        pid = parent_pid


def _init_config(*, force: bool) -> int:
    destination = config_file()
    if destination.exists() and not force:
        raise FileExistsError(f"configuration already exists: {destination}")
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | (os.O_TRUNC if force else os.O_EXCL)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    descriptor = os.open(destination, flags, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(example_config())
        handle.flush()
        os.fsync(handle.fileno())
    destination.chmod(0o600)
    print(destination)
    return 0


def _auto_configure_integrations() -> None:
    from .integration_setup import detect_tools, install_detected_integrations

    for result in install_detected_integrations():
        if result.error:
            logging.getLogger(__name__).warning(
                "could not configure %s integration: %s",
                result.label,
                result.error,
            )
        elif result.changed:
            logging.getLogger(__name__).info(
                "configured %s integration in %s",
                result.label,
                result.config_path,
            )
    if detect_tools().get("antigravity"):
        from .antigravity_usage import install_status_line
        from .codex_usage import UsageError
        try:
            install_status_line()
        except UsageError as error:
            logging.getLogger(__name__).warning("Antigravity 额度采集未配置：%s", error)
        except (OSError, ValueError, RuntimeError) as error:
            logging.getLogger(__name__).warning("Antigravity 额度采集未配置：%s", type(error).__name__)


def _handle_integrations(*, install: bool) -> int:
    from .integration_setup import (
        inspect_integration_statuses,
        install_detected_integrations,
    )

    installed = install_detected_integrations() if install else []
    statuses = inspect_integration_statuses()
    print(
        json.dumps(
            {
                "install_results": [item.to_dict() for item in installed],
                "statuses": [item.to_dict() for item in statuses],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 1 if any(item.error for item in installed) else 0


def _start_desktop_services() -> int:
    _auto_configure_integrations()
    commands = (
        ["systemctl", "--user", "daemon-reload"],
        [
            "systemctl",
            "--user",
            "enable",
            "--now",
            "vibe-monitor-daemon.service",
        ],
        ["systemctl", "--user", "start", "vibe-monitor-indicator.service"],
    )
    for command in commands:
        subprocess.run(command, check=True, timeout=15)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
