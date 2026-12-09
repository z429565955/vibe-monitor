from __future__ import annotations

import json
import os
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from .paths import runtime_dir


MAX_MESSAGE_BYTES = 1024 * 1024
DEFAULT_TCP_PORT = 47391


@dataclass(frozen=True, slots=True)
class Endpoint:
    kind: str
    path: Path | None = None
    host: str | None = None
    port: int | None = None

    def display(self) -> str:
        if self.kind == "unix":
            return f"unix://{self.path}"
        return f"tcp://{self.host}:{self.port}"


def default_endpoint() -> Endpoint:
    configured = os.environ.get("VIBE_MONITOR_ENDPOINT")
    if configured:
        return parse_endpoint(configured)
    if os.name != "nt" and hasattr(socket, "AF_UNIX"):
        return Endpoint(kind="unix", path=runtime_dir() / "monitor.sock")
    return Endpoint(kind="tcp", host="127.0.0.1", port=DEFAULT_TCP_PORT)


def parse_endpoint(value: str) -> Endpoint:
    parsed = urlparse(value)
    if parsed.scheme == "unix":
        path_text = parsed.path or parsed.netloc
        if not path_text:
            raise ValueError("unix endpoint requires a path")
        path = Path(path_text)
        if not path.is_absolute():
            raise ValueError("unix endpoint path must be absolute")
        return Endpoint(kind="unix", path=path)
    if parsed.scheme == "tcp":
        if not parsed.hostname or parsed.port is None:
            raise ValueError("tcp endpoint requires host and port")
        if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("vibe-monitor only permits loopback TCP endpoints")
        return Endpoint(kind="tcp", host=parsed.hostname, port=parsed.port)
    raise ValueError("endpoint must use unix:// or tcp://")


def send_request(
    payload: Mapping[str, Any],
    *,
    endpoint: Endpoint | None = None,
    timeout: float = 2.0,
) -> dict[str, Any]:
    target = endpoint or default_endpoint()
    wire = json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    if len(wire) > MAX_MESSAGE_BYTES:
        raise ValueError("request exceeds maximum message size")

    with _connect(target, timeout=timeout) as connection:
        connection.sendall(wire)
        response = _read_line(connection)
    decoded = json.loads(response.decode("utf-8"))
    if not isinstance(decoded, dict):
        raise RuntimeError("daemon returned an invalid response")
    if not decoded.get("ok", False):
        raise RuntimeError(str(decoded.get("error", "daemon request failed")))
    return decoded


def send_event(event: Mapping[str, Any], **kwargs: Any) -> dict[str, Any]:
    return send_request({"op": "event", "event": dict(event)}, **kwargs)


def request_snapshot(**kwargs: Any) -> dict[str, Any]:
    return send_request({"op": "snapshot"}, **kwargs)["snapshot"]


def ping(**kwargs: Any) -> dict[str, Any]:
    return send_request({"op": "ping"}, **kwargs)


def clear_errors(**kwargs: Any) -> dict[str, Any]:
    return send_request({"op": "clear_errors"}, **kwargs)


def _connect(endpoint: Endpoint, *, timeout: float) -> socket.socket:
    if endpoint.kind == "unix":
        if endpoint.path is None:
            raise ValueError("unix endpoint is missing its path")
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(timeout)
        try:
            connection.connect(str(endpoint.path))
        except BaseException:
            connection.close()
            raise
        return connection
    if endpoint.host is None or endpoint.port is None:
        raise ValueError("tcp endpoint is incomplete")
    return socket.create_connection((endpoint.host, endpoint.port), timeout=timeout)


def _read_line(connection: socket.socket) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = connection.recv(min(65536, MAX_MESSAGE_BYTES + 1 - total))
        if not chunk:
            break
        newline = chunk.find(b"\n")
        if newline >= 0:
            chunks.append(chunk[:newline])
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > MAX_MESSAGE_BYTES:
            raise ValueError("response exceeds maximum message size")
    if not chunks:
        raise RuntimeError("daemon closed the connection without a response")
    result = b"".join(chunks)
    if len(result) > MAX_MESSAGE_BYTES:
        raise ValueError("response exceeds maximum message size")
    return result
