from __future__ import annotations

import json
import logging
import os
import re
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .agy_process import session_owner
from .model import EventType, MonitorState
from .paths import state_file


LOGGER = logging.getLogger(__name__)
STATE_VERSION = 1


def current_boot_id() -> str | None:
    try:
        value = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except OSError:
        return None
    return value or None


class JsonStateStore:
    """Persist recent session state across daemon restarts in the same boot."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        boot_id: str | None = None,
        max_age_seconds: float = 24 * 60 * 60,
    ) -> None:
        self.path = path or state_file()
        self.boot_id = boot_id if boot_id is not None else current_boot_id()
        self.max_age_seconds = max(0.0, max_age_seconds)

    @property
    def enabled(self) -> bool:
        # Linux exposes a per-boot ID. On platforms without one, avoid reviving
        # stale active sessions after a machine restart.
        return self.boot_id is not None

    def load(self) -> Mapping[str, Any] | None:
        if not self.enabled or not self.path.exists():
            return None
        try:
            if self.path.stat().st_size > 2 * 1024 * 1024:
                raise ValueError("state file is unexpectedly large")
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, Mapping):
                raise ValueError("state file root is not an object")
            if raw.get("version") != STATE_VERSION or raw.get("boot_id") != self.boot_id:
                self._delete_stale_file()
                return None
            snapshot = raw.get("snapshot")
            if not isinstance(snapshot, Mapping):
                raise ValueError("state snapshot is not an object")
            sessions = snapshot.get("sessions")
            if not isinstance(sessions, list):
                raise ValueError("state sessions are not a list")

            filtered: list[dict[str, Any]] = []
            needs_rewrite = False
            for session in sessions:
                minimal = _minimal_session(session)
                if minimal is None or not self._is_recent_session(minimal):
                    needs_rewrite = True
                    continue
                filtered.append(minimal)
                if not isinstance(session, Mapping) or dict(session) != minimal:
                    needs_rewrite = True

            if not filtered:
                self._delete_stale_file()
                return None

            restored = {"sessions": filtered}
            if needs_rewrite:
                # Migrate legacy snapshots in place so summaries and full paths
                # do not remain on disk after a successful restore.
                self.save(restored)
            return restored
        except (OSError, RuntimeError, TypeError, ValueError, json.JSONDecodeError) as error:
            LOGGER.warning("could not restore state: %s", error)
            self._delete_stale_file()
            return None

    def save(self, snapshot: Mapping[str, Any]) -> None:
        if not self.enabled:
            return
        directory = self.path.parent
        _secure_directory(directory)
        raw_sessions = snapshot.get("sessions")
        sessions = []
        if isinstance(raw_sessions, list):
            sessions = [
                minimal
                for session in raw_sessions
                if (minimal := _minimal_session(session)) is not None
            ]
        payload = {
            "version": STATE_VERSION,
            "boot_id": self.boot_id,
            "saved_at": datetime.now(timezone.utc).isoformat(),
            "snapshot": {"sessions": sessions},
        }
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.", suffix=".tmp", dir=directory
        )
        temporary = Path(temporary_name)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(descriptor, 0o600)
            handle = os.fdopen(descriptor, "w", encoding="utf-8")
            descriptor = -1
            with handle:
                json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            self.path.chmod(0o600)
        except Exception:
            if descriptor >= 0:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
            temporary.unlink(missing_ok=True)
            raise

    def _delete_stale_file(self) -> None:
        try:
            # unlink removes a symlink itself rather than following its target.
            self.path.unlink(missing_ok=True)
        except OSError as error:
            LOGGER.warning("could not remove stale state file %s: %s", self.path, error)

    def _is_recent_session(self, value: Any) -> bool:
        if not isinstance(value, Mapping):
            return False
        timestamp = value.get("updated_at")
        if not isinstance(timestamp, str):
            return False
        try:
            parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return False
        age = (datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds()
        # Same-boot agy owners can be checked directly even after a long run.
        return -300 <= age and (age <= self.max_age_seconds or "agy_owner" in value)


def _secure_directory(directory: Path) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    details = directory.lstat()
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        raise RuntimeError(f"state directory is not a real directory: {directory}")
    if hasattr(os, "getuid") and details.st_uid != os.getuid():
        raise PermissionError(f"state directory is not owned by this user: {directory}")
    directory.chmod(0o700)


def _minimal_session(value: Any) -> dict[str, Any] | None:
    """Return only fields needed to restore status, never raw model output."""

    if not isinstance(value, Mapping):
        return None
    try:
        provider = str(value["provider"]).strip()
        session_id = str(value["session_id"]).strip()
        state = MonitorState(str(value["state"])).value
        updated_at = str(value["updated_at"]).strip()
        last_event = EventType(
            str(value.get("last_event", EventType.SESSION_IDLE.value))
        ).value
    except (KeyError, TypeError, ValueError):
        return None
    if not provider or not session_id or not updated_at:
        return None

    result: dict[str, Any] = {
        "provider": provider,
        "session_id": session_id,
        "state": state,
        "updated_at": updated_at,
        "last_event": last_event,
    }
    project = _project_basename(value.get("project"))
    if project:
        result["project"] = project
    owner = session_owner(provider, state, value.get("agy_owner"))
    if owner is not None:
        result["agy_owner"] = list(owner)
    return result


def _project_basename(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip().rstrip("/\\")
    if not text:
        return None
    basename = re.split(r"[/\\]", text)[-1].strip()
    return basename or None
