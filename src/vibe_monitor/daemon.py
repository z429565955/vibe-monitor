from __future__ import annotations

import errno
import json
import logging
import os
import signal
import socket
import socketserver
import stat
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

from .config import AppConfig, load_config
from .diagnostics import record as record_diagnostic
from .model import AgentEvent, EventType, REPLY_EVENTS
from .notifiers.base import NotificationError
from .orca_notifications import is_internal_reply
from .state import StateEngine
from .state_store import JsonStateStore
from .transport import Endpoint, MAX_MESSAGE_BYTES, default_endpoint


LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class _QueuedNotification:
    ready_at: float
    priority: int
    sequence: int
    event: AgentEvent
    attempt: int
    validator: Callable[[], bool] | None


def _notification_priority(event: AgentEvent) -> int:
    if event.event_type in {
        EventType.USER_ACTION_REQUIRED,
        EventType.RUN_FAILED,
    }:
        return 0
    return 1


class _NotifierWorker:
    """Serialize one bounded channel and schedule retries on one thread."""

    def __init__(
        self,
        notifier: Any,
        *,
        retry_delays: tuple[float, ...],
        max_pending: int,
    ) -> None:
        if max_pending <= 0:
            raise ValueError("max_pending must be positive")
        self._notifier = notifier
        self._retry_delays = retry_delays
        self._max_pending = max_pending
        self._jobs: list[_QueuedNotification] = []
        self._sequence = 0
        self._thread = threading.Thread(
            target=self._run,
            name=f"notifier-{type(notifier).__name__}",
            daemon=False,
        )
        self._condition = threading.Condition()
        self._closed = False
        self._started = False

    def start(self) -> None:
        with self._condition:
            if self._started:
                return
            self._started = True
        try:
            start_notifier = getattr(self._notifier, "start", None)
            if callable(start_notifier):
                start_notifier()
            self._thread.start()
        except Exception:
            with self._condition:
                self._started = False
            raise

    def submit(
        self,
        event: AgentEvent,
        *,
        attempt: int = 0,
        validator: Callable[[], bool] | None = None,
        delay: float = 0.0,
    ) -> bool:
        priority = _notification_priority(event)
        with self._condition:
            if self._closed:
                return False
            if len(self._jobs) >= self._max_pending:
                if not self._make_room_locked(priority):
                    LOGGER.error(
                        "notifier %s queue is full; dropping %s for %s",
                        type(self._notifier).__name__,
                        event.event_type.value,
                        event.session_key,
                    )
                    return False
            self._sequence += 1
            self._jobs.append(
                _QueuedNotification(
                    ready_at=time.monotonic() + max(0.0, delay),
                    priority=priority,
                    sequence=self._sequence,
                    event=event,
                    attempt=attempt,
                    validator=validator,
                )
            )
            self._condition.notify()
            return True

    def close(self) -> bool:
        with self._condition:
            self._closed = True
            dropped = len(self._jobs)
            # Notifications are explicitly best-effort and not persisted.
            # Finish an in-flight bounded send, but do not hold shutdown for a
            # whole offline backlog or future retries.
            self._jobs.clear()
            self._condition.notify_all()
        if dropped:
            LOGGER.warning(
                "notifier %s dropped %d queued notification(s) during shutdown",
                type(self._notifier).__name__,
                dropped,
            )
        if self._started:
            self._thread.join()
        close_notifier = getattr(self._notifier, "close", None)
        if not callable(close_notifier):
            return True
        try:
            result = close_notifier()
            return result is not False
        except Exception:
            LOGGER.exception("notifier %s failed to close", type(self._notifier).__name__)
            return False

    def _run(self) -> None:
        while True:
            with self._condition:
                while True:
                    if not self._jobs:
                        if self._closed:
                            return
                        self._condition.wait()
                        continue
                    now = time.monotonic()
                    due = [
                        (index, job)
                        for index, job in enumerate(self._jobs)
                        if job.ready_at <= now
                    ]
                    if due:
                        index, job = min(
                            due,
                            key=lambda item: (
                                item[1].priority,
                                item[1].sequence,
                            ),
                        )
                        self._jobs.pop(index)
                        break
                    if self._closed:
                        self._jobs.clear()
                        return
                    next_ready = min(job.ready_at for job in self._jobs)
                    self._condition.wait(timeout=max(0.0, next_ready - now))

            event = job.event
            attempt = job.attempt
            validator = job.validator
            if validator is not None and not validator():
                continue
            try:
                self._notifier.send(event)
            except Exception as error:
                retryable = not isinstance(error, NotificationError) or error.retryable
                if retryable and attempt < len(self._retry_delays):
                    delay = self._retry_delays[attempt]
                    LOGGER.warning(
                        "notifier %s failed; retrying in %.1fs: %s",
                        type(self._notifier).__name__,
                        delay,
                        error,
                    )
                    self.submit(
                        event,
                        attempt=attempt + 1,
                        validator=validator,
                        delay=delay,
                    )
                else:
                    LOGGER.exception(
                        "notifier %s permanently failed", type(self._notifier).__name__
                    )

    def _make_room_locked(self, incoming_priority: int) -> bool:
        # Attention and failure notifications may displace a completion. If a
        # channel is saturated entirely with urgent events, preserve the older
        # events and reject the newest one with a visible error log.
        candidates = [
            (index, job)
            for index, job in enumerate(self._jobs)
            if job.priority > incoming_priority
        ]
        if not candidates:
            return False
        index, victim = max(
            candidates,
            key=lambda item: (item[1].priority, item[1].sequence),
        )
        self._jobs.pop(index)
        LOGGER.warning(
            "notifier %s queue is full; dropped lower-priority %s for %s",
            type(self._notifier).__name__,
            victim.event.event_type.value,
            victim.event.session_key,
        )
        return True


class _StatePersistenceWorker:
    """Coalesce snapshots so fsync never blocks the hook request path."""

    def __init__(
        self,
        store: JsonStateStore,
        *,
        debounce_seconds: float = 0.1,
    ) -> None:
        self._store = store
        self._debounce_seconds = max(0.0, debounce_seconds)
        self._condition = threading.Condition()
        self._pending: Mapping[str, Any] | None = None
        self._closed = False
        self._thread = threading.Thread(
            target=self._run,
            name="vibe-monitor-state-writer",
            daemon=False,
        )
        self._thread.start()

    def submit(self, snapshot: Mapping[str, Any]) -> None:
        with self._condition:
            if self._closed:
                return
            self._pending = snapshot
            self._condition.notify()

    def close(self) -> bool:
        with self._condition:
            self._closed = True
            self._condition.notify_all()
        # The snapshot is local, atomic, and required for same-boot recovery.
        # Let systemd's process stop timeout be the final safety bound rather
        # than silently abandoning an accepted state update after six seconds.
        self._thread.join()
        return True

    def _run(self) -> None:
        while True:
            with self._condition:
                while self._pending is None and not self._closed:
                    self._condition.wait()
                if self._pending is None and self._closed:
                    return
                deadline = time.monotonic() + self._debounce_seconds
                while not self._closed:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._condition.wait(timeout=remaining)
                snapshot = self._pending
                self._pending = None
            if snapshot is not None:
                try:
                    self._store.save(snapshot)
                except Exception as error:
                    LOGGER.warning("could not persist state: %s", error)


class NotificationDispatcher:
    def __init__(
        self,
        notifiers: Iterable[Any],
        *,
        completion_delay_seconds: float = 5.0,
        smart_notifications: bool = False,
        retry_delays: tuple[float, ...] = (1.0, 3.0),
        max_pending_per_channel: int = 256,
    ) -> None:
        self._workers = tuple(
            _NotifierWorker(
                notifier,
                retry_delays=retry_delays,
                max_pending=max_pending_per_channel,
            )
            for notifier in notifiers
        )
        self._completion_delay_seconds = max(0.0, completion_delay_seconds)
        self.smart_notifications = smart_notifications
        self._timers: dict[str, threading.Timer] = {}
        self._generations: dict[str, int] = {}
        self._last_events: dict[str, EventType] = {}
        self._timer_lock = threading.Lock()

    def start(self) -> None:
        for worker in self._workers:
            worker.start()

    def observe(self, event: AgentEvent, *, notification_required: bool) -> None:
        with self._timer_lock:
            if event.event_type is not EventType.SESSION_IDLE:
                if (
                    event.session_key not in self._generations
                    and len(self._generations) >= 4096
                ):
                    oldest_key = next(iter(self._generations))
                    self._generations.pop(oldest_key, None)
                    self._last_events.pop(oldest_key, None)
                    oldest_timer = self._timers.pop(oldest_key, None)
                    if oldest_timer is not None:
                        oldest_timer.cancel()
                generation = self._generations.get(event.session_key, 0) + 1
                self._generations[event.session_key] = generation
                pending = self._timers.pop(event.session_key, None)
                if pending is not None:
                    pending.cancel()
            else:
                previous_event = self._last_events.get(event.session_key)
                if previous_event in REPLY_EVENTS or previous_event in {
                    EventType.RUN_FAILED,
                    EventType.SESSION_IDLE,
                }:
                    generation = self._generations.get(event.session_key, 0)
                else:
                    generation = self._generations.get(event.session_key, 0) + 1
                    self._generations[event.session_key] = generation
            self._last_events[event.session_key] = event.event_type

            if not notification_required:
                return
            if event.event_type in REPLY_EVENTS and self._completion_delay_seconds > 0:
                timer = threading.Timer(
                    self._completion_delay_seconds,
                    self._release_completion,
                    args=(event, generation),
                )
                timer.daemon = True
                self._timers[event.session_key] = timer
                timer.start()
                return
        self._dispatch(
            event,
            generation=(
                generation if event.event_type is not EventType.SESSION_IDLE else None
            ),
        )

    def submit(self, event: AgentEvent) -> None:
        """Compatibility helper for callers that already filtered events."""
        self.observe(event, notification_required=True)

    def _dispatch(self, event: AgentEvent, *, generation: int | None = None) -> None:
        def current() -> bool:
            return generation is None or self._is_current(event.session_key, generation)

        validator = current
        if (self.smart_notifications and event.event_type in REPLY_EVENTS
                and event.metadata.get("source_event") == "Stop"):
            # Check once, on a delivery thread. All channels and retries share the
            # same decision, even when Orca has moved on to another turn.
            decision_lock = threading.Lock()
            internal = None

            def should_send() -> bool:
                nonlocal internal
                with decision_lock:
                    if internal is None:
                        internal = is_internal_reply(event)
                        if internal:
                            record_diagnostic("daemon", "orca_internal_reply", event=event)
                return not internal and current()

            validator = should_send
        for worker in self._workers:
            worker.submit(event, validator=validator)

    def _release_completion(self, event: AgentEvent, generation: int) -> None:
        with self._timer_lock:
            timer = self._timers.get(event.session_key)
            if (
                timer is not threading.current_thread()
                or self._generations.get(event.session_key) != generation
            ):
                return
            self._timers.pop(event.session_key, None)
        self._dispatch(event, generation=generation)

    def _is_current(self, session_key: str, generation: int) -> bool:
        with self._timer_lock:
            return self._generations.get(session_key) == generation

    def invalidate_sessions(self, session_keys: Iterable[str]) -> None:
        """Invalidate queued notifications after explicit acknowledgement."""

        with self._timer_lock:
            for session_key in session_keys:
                self._generations[session_key] = (
                    self._generations.get(session_key, 0) + 1
                )
                self._last_events[session_key] = EventType.SESSION_IDLE
                timer = self._timers.pop(session_key, None)
                if timer is not None:
                    timer.cancel()

    def close(self) -> bool:
        with self._timer_lock:
            timers = tuple(self._timers.values())
            self._timers.clear()
        for timer in timers:
            timer.cancel()
        closed = [worker.close() for worker in self._workers]
        if not all(closed):
            LOGGER.error("one or more notification workers did not stop cleanly")
        return all(closed)


class MonitorService:
    def __init__(
        self,
        *,
        engine: StateEngine | None = None,
        dispatcher: NotificationDispatcher | None = None,
        state_store: JsonStateStore | None = None,
    ) -> None:
        self._engine = engine or StateEngine()
        self._dispatcher = dispatcher or NotificationDispatcher(())
        self._persistence = (
            _StatePersistenceWorker(state_store)
            if state_store is not None and state_store.enabled
            else None
        )
        self._lock = threading.RLock()
        self._closed = False

    def check_agy_processes(self) -> None:
        """Retire only confirmed CLI exits, under the same lock as live hooks."""
        with self._lock:
            if self._closed:
                return
            exited = self._engine.idle_exited_agy()
            if not exited:
                return
            self._dispatcher.invalidate_sessions(session.key for session in exited)
            snapshot = self._engine.snapshot(for_storage=True)
            if self._persistence is not None:
                self._persistence.submit(snapshot)
            for session in exited:
                record_diagnostic(
                    "daemon", "agy_process_exited", provider=session.provider,
                    session_id=session.session_id, previous_state=session.state,
                    current_state="idle", snapshot=snapshot,
                )

    def handle(self, request: Mapping[str, Any]) -> dict[str, Any]:
        operation = request.get("op")
        if operation == "ping":
            with self._lock:
                self._ensure_open()
                return {"ok": True, "service": "vibe-monitor"}
        if operation == "snapshot":
            with self._lock:
                self._ensure_open()
                snapshot = self._engine.snapshot()
                snapshot["smart_notifications"] = self._dispatcher.smart_notifications
                return {"ok": True, "snapshot": snapshot}
        if operation == "reload_notification_mode":
            # A panel toggle must not restart the daemon or discard pending jobs.
            # Accept no preference or file path from IPC.
            mode = load_config(apply_environment=False).notifications.smart_notifications
            with self._lock:
                self._ensure_open()
                self._dispatcher.smart_notifications = mode
                return {"ok": True, "smart_notifications": mode}
        if operation == "clear_errors":
            with self._lock:
                self._ensure_open()
                cleared_keys = self._engine.clear_errors()
                self._dispatcher.invalidate_sessions(cleared_keys)
                snapshot = self._engine.snapshot(for_storage=True)
                if cleared_keys and self._persistence is not None:
                    self._persistence.submit(snapshot)
                record_diagnostic("daemon", "errors_cleared", cleared=len(cleared_keys), snapshot=snapshot)
            return {
                "ok": True,
                "cleared": len(cleared_keys),
                "aggregate_state": snapshot["aggregate_state"],
            }
        if operation == "event":
            raw_event = request.get("event")
            if not isinstance(raw_event, Mapping):
                raise ValueError("event request requires an event object")
            event = AgentEvent.from_dict(raw_event)
            with self._lock:
                self._ensure_open()
                result = self._engine.apply(event, agy_owner=raw_event.get("agy_owner"))
                if result.accepted:
                    # Keep state transitions and completion cancellation in the
                    # same per-service order across request-handler threads.
                    self._dispatcher.observe(
                        event,
                        notification_required=result.notification_required,
                    )
                snapshot = self._engine.snapshot(for_storage=True)
                record_diagnostic(
                    "daemon", "event_applied", event=event, snapshot=snapshot,
                    accepted=result.accepted, state_changed=result.state_changed,
                    previous_state=result.previous_state, current_state=result.current_state,
                    reason=result.rejection_reason,
                )
                if (
                    result.accepted
                    and self._persistence is not None
                    and (result.state_changed or result.notification_required or result.owner_changed)
                ):
                    self._persistence.submit(snapshot)
            return {
                "ok": True,
                "accepted": result.accepted,
                "state_changed": result.state_changed,
                "aggregate_state": snapshot["aggregate_state"],
            }
        raise ValueError(f"unknown operation: {operation!r}")

    def close(self) -> bool:
        with self._lock:
            if self._closed:
                return True
            self._closed = True
            persistence = self._persistence
        if persistence is None:
            return True
        closed = persistence.close()
        if not closed:
            LOGGER.error("state persistence worker did not stop cleanly")
        return closed

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("vibe-monitor service is shutting down")


class _RequestHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.connection.settimeout(2.0)
        try:
            line = self.rfile.readline(MAX_MESSAGE_BYTES + 1)
        except (TimeoutError, socket.timeout):
            self._write({"ok": False, "error": "request timed out"})
            return
        if len(line) > MAX_MESSAGE_BYTES:
            self._write({"ok": False, "error": "request exceeds maximum message size"})
            return
        try:
            request = json.loads(line.decode("utf-8"))
            if not isinstance(request, dict):
                raise ValueError("request must be a JSON object")
            response = self.server.monitor_service.handle(request)  # type: ignore[attr-defined]
        except Exception as error:
            LOGGER.warning("request failed: %s", error)
            response = {"ok": False, "error": str(error)}
        self._write(response)

    def _write(self, response: Mapping[str, Any]) -> None:
        wire = json.dumps(dict(response), ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        try:
            self.wfile.write(wire)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            return


class _LimitedThreadingMixIn(socketserver.ThreadingMixIn):
    # server_close waits for accepted handlers. Each connection has a 2-second
    # read timeout, so shutdown is bounded without dropping an acknowledged
    # event between StateEngine.apply() and persistence/notification submit.
    daemon_threads = False
    max_request_threads = 64
    monitor_service: MonitorService

    def service_actions(self) -> None:
        # serve_forever already wakes for each request and during idle periods.
        self.monitor_service.check_agy_processes()

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._request_slots = threading.BoundedSemaphore(self.max_request_threads)
        super().__init__(*args, **kwargs)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._request_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._request_slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_slots.release()


class _ThreadingTCPServer(_LimitedThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True


if hasattr(socketserver, "UnixStreamServer"):
    class _ThreadingUnixServer(_LimitedThreadingMixIn, socketserver.UnixStreamServer):  # type: ignore[misc]
        instance_lock_fd: int | None = None
else:
    _ThreadingUnixServer = None  # type: ignore[assignment,misc]


def serve(
    *,
    endpoint: Endpoint | None = None,
    config: AppConfig | None = None,
) -> None:
    target = endpoint or default_endpoint()
    app_config = config or load_config()
    notifiers = _build_notifiers(app_config)
    dispatcher = NotificationDispatcher(
        notifiers,
        completion_delay_seconds=app_config.notifications.completion_delay_seconds,
        smart_notifications=app_config.notifications.smart_notifications,
    )
    state_store = JsonStateStore()
    engine = StateEngine()
    restored = state_store.load()
    if restored is not None:
        restored_count = engine.restore(restored)
        if restored_count:
            LOGGER.info("restored %d sessions from this boot", restored_count)
    service = MonitorService(
        engine=engine,
        dispatcher=dispatcher,
        state_store=state_store,
    )
    try:
        server = _build_server(target, service)
    except Exception:
        # MonitorService may already own a non-daemon persistence thread. A
        # duplicate instance, occupied port, or invalid runtime directory must
        # still unwind cleanly instead of hanging the failed CLI invocation.
        service.close()
        dispatcher.close()
        raise
    restore_signal_handlers = _install_termination_handlers(server)
    try:
        dispatcher.start()
        record_diagnostic("daemon", "started", snapshot=engine.snapshot())
        LOGGER.info("vibe-monitor listening on %s", target.display())
        server.serve_forever(poll_interval=0.25)
    finally:
        restore_signal_handlers()
        # Stop accepting first, then wait for accepted request handlers before
        # closing their state/notification destinations.
        server.server_close()
        state_closed = service.close()
        record_diagnostic("daemon", "stopped")
        notifications_closed = dispatcher.close()
        if target.kind == "unix" and target.path:
            _unlink_owned_socket(
                target.path,
                getattr(server, "socket_path_identity", None),
            )
        if state_closed and notifications_closed:
            _release_instance_lock(server)
        else:
            # Keep the flock descriptor open until process exit so systemd
            # cannot overlap a new daemon with a lingering writer/notifier.
            LOGGER.error(
                "shutdown workers are still active; retaining the instance lock"
            )


def _install_termination_handlers(
    server: socketserver.BaseServer,
) -> Callable[[], None]:
    """Translate systemd SIGTERM into BaseServer's orderly shutdown path."""

    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    termination_signal = getattr(signal, "SIGTERM", None)
    if termination_signal is None:
        return lambda: None
    previous = signal.getsignal(termination_signal)
    shutdown_requested = threading.Event()

    def handle_termination(_signum: int, _frame: Any) -> None:
        if shutdown_requested.is_set():
            return
        shutdown_requested.set()
        threading.Thread(
            target=server.shutdown,
            name="vibe-monitor-signal-shutdown",
            daemon=True,
        ).start()

    signal.signal(termination_signal, handle_termination)

    def restore() -> None:
        signal.signal(termination_signal, previous)

    return restore


def _build_server(endpoint: Endpoint, service: MonitorService) -> socketserver.BaseServer:
    if endpoint.kind == "unix":
        if _ThreadingUnixServer is None or endpoint.path is None:
            raise RuntimeError("Unix sockets are unavailable on this platform")
        if not endpoint.path.is_absolute():
            raise ValueError("Unix socket path must be absolute")
        _prepare_runtime_directory(endpoint.path.parent)
        lock_fd = _acquire_instance_lock(
            endpoint.path.with_name(f"{endpoint.path.name}.lock")
        )
        server = None
        try:
            _remove_stale_socket(endpoint.path)
            server = _ThreadingUnixServer(str(endpoint.path), _RequestHandler)
            endpoint.path.chmod(0o600)
            server.socket_path_identity = _socket_identity(endpoint.path)  # type: ignore[attr-defined]
            server.instance_lock_fd = lock_fd
        except Exception:
            if server is not None:
                server.server_close()
            os.close(lock_fd)
            raise
    else:
        if endpoint.host not in {"127.0.0.1", "localhost", "::1"} or endpoint.port is None:
            raise ValueError("TCP daemon must bind to an explicit loopback endpoint")
        server = _ThreadingTCPServer((endpoint.host, endpoint.port), _RequestHandler)
    server.monitor_service = service  # type: ignore[attr-defined]
    return server


def _prepare_runtime_directory(directory: Any) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    details = directory.lstat()
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        raise RuntimeError(f"runtime path is not a real directory: {directory}")
    if hasattr(os, "getuid") and details.st_uid != os.getuid():
        raise PermissionError(f"runtime directory is not owned by this user: {directory}")
    directory.chmod(0o700)
    if stat.S_IMODE(directory.stat().st_mode) & 0o077:
        raise PermissionError(f"runtime directory permissions are too broad: {directory}")


def _remove_stale_socket(path: Any) -> None:
    try:
        details = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(details.st_mode):
        raise RuntimeError(f"refusing to replace a non-socket runtime path: {path}")
    if hasattr(os, "getuid") and details.st_uid != os.getuid():
        raise PermissionError(f"socket is not owned by this user: {path}")

    expected_identity = (details.st_dev, details.st_ino)
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(0.25)
    try:
        probe.connect(str(path))
    except OSError as error:
        if error.errno not in {errno.ECONNREFUSED, errno.ENOENT}:
            raise RuntimeError(f"cannot determine whether socket is stale: {path}") from error
    else:
        try:
            probe.sendall(b'{"op":"ping"}\n')
            probe.recv(1024)
        except OSError:
            pass
        raise RuntimeError(f"another vibe-monitor daemon is already running at {path}")
    finally:
        probe.close()
    try:
        current_identity = _socket_identity(path)
    except FileNotFoundError:
        return
    if current_identity != expected_identity:
        raise RuntimeError(f"runtime socket changed while checking staleness: {path}")
    path.unlink()


def _acquire_instance_lock(path: Any) -> int:
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode):
            raise RuntimeError(f"instance lock is not a regular file: {path}")
        if hasattr(os, "getuid") and details.st_uid != os.getuid():
            raise PermissionError(f"instance lock is not owned by this user: {path}")
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o600)
        try:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError) as error:
            raise RuntimeError(
                f"another vibe-monitor daemon is starting or already running at {path}"
            ) from error
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def _release_instance_lock(server: socketserver.BaseServer) -> None:
    descriptor = getattr(server, "instance_lock_fd", None)
    if descriptor is None:
        return
    os.close(descriptor)
    server.instance_lock_fd = None  # type: ignore[attr-defined]


def _socket_identity(path: Any) -> tuple[int, int]:
    details = path.lstat()
    return (details.st_dev, details.st_ino)


def _unlink_owned_socket(path: Any, expected: tuple[int, int] | None) -> None:
    if expected is None:
        return
    try:
        current = _socket_identity(path)
    except FileNotFoundError:
        return
    if current == expected:
        path.unlink()


def _build_notifiers(config: AppConfig) -> list[Any]:
    notifiers: list[Any] = []
    try:
        from .notifiers.desktop import DesktopNotifier
        from .notifiers.feishu import FeishuNotifier
        from .notifiers.wecom import WeComNotifier
    except ImportError:
        LOGGER.debug("notification modules are not installed yet")
        return notifiers

    if config.notifications.desktop.enabled:
        notifiers.append(
            DesktopNotifier(
                include_summary=config.notifications.desktop.include_summary
            )
        )
    wecom = config.notifications.wecom
    if wecom.enabled:
        if not wecom.webhook_url:
            LOGGER.error("WeCom notifications are enabled but no webhook URL is configured")
        else:
            notifiers.append(
                WeComNotifier(
                    wecom.webhook_url,
                    mention_user_ids=wecom.mention_user_ids,
                    timeout=wecom.timeout_seconds,
                    include_summary=wecom.include_summary,
                )
            )
    feishu = config.notifications.feishu
    if feishu.enabled:
        if not feishu.app_id or not feishu.app_secret or not feishu.receive_id:
            LOGGER.error(
                "Feishu notifications are enabled but app_id, app_secret, or receive_id is missing"
            )
        else:
            notifiers.append(
                FeishuNotifier(feishu)
            )
    return notifiers
