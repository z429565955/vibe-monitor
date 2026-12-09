from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from vibe_monitor.model import AgentEvent

from . import antigravity, claude, codex, cursor, devin, hermes


Normalizer = Callable[[Mapping[str, Any]], list[AgentEvent]]

_NORMALIZERS: dict[str, Normalizer] = {
    "antigravity": antigravity.normalize,
    "claude": claude.normalize,
    "codex": codex.normalize,
    "cursor": cursor.normalize,
    "hermes": hermes.normalize,
    "devin": devin.normalize,
}

_PROVIDER_ALIASES = {
    "claude-code": "claude",
    "claude_code": "claude",
    "codex-cli": "codex",
    "codex_cli": "codex",
    "cursor-agent": "cursor",
    "cursor_agent": "cursor",
    "cursor-ide": "cursor",
    "cursor_ide": "cursor",
    "hermes-agent": "hermes",
    "hermes_agent": "hermes",
    "devin-local": "devin",
    "devin_local": "devin",
    "devin-cli": "devin",
    "devin_cli": "devin",
}


def normalize_hook(provider: str, payload: Mapping[str, Any]) -> list[AgentEvent]:
    """Normalize one provider hook/event payload into zero or more AgentEvents.

    Unknown event shapes and non-mapping input are ignored safely. A misspelled or
    unsupported provider raises ``ValueError`` so configuration errors stay visible.
    """

    key = str(provider).strip().lower()
    key = _PROVIDER_ALIASES.get(key, key)
    normalizer = _NORMALIZERS.get(key)
    if normalizer is None:
        supported = ", ".join(sorted(_NORMALIZERS))
        raise ValueError(f"unsupported provider {provider!r}; expected one of: {supported}")
    if not isinstance(payload, Mapping):
        return []
    return normalizer(payload)


__all__ = ["normalize_hook"]
