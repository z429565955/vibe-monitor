from __future__ import annotations

import json
import logging
import re
import secrets
import urllib.parse
import urllib.error
import urllib.request
from collections.abc import Iterable, Mapping
from typing import Any, Protocol

from ..model import AgentEvent
from .base import (
    BaseNotifier,
    NotificationError,
    format_attachment_notice,
    format_event,
    format_summary_attachment,
    needs_summary_attachment,
)


_WECOM_HOST = "qyapi.weixin.qq.com"
_WECOM_WEBHOOK_PATH = "/cgi-bin/webhook/send"
_WECOM_UPLOAD_PATH = "/cgi-bin/webhook/upload_media"
_MAX_TEXT_BYTES = 2048
_MAX_RESPONSE_BYTES = 64 * 1024
_CHUNK_PREFIX_RESERVE_BYTES = 32
_KEY_PATTERN = re.compile(r"(?i)([?&]key=)[^&\s'\"]+")
LOGGER = logging.getLogger(__name__)


class _Opener(Protocol):
    def open(
        self,
        fullurl: urllib.request.Request,
        data: bytes | None = None,
        timeout: float | object = ...,
    ) -> Any: ...


class WeComNotifier(BaseNotifier):
    """Send agent events to an Enterprise WeChat group webhook."""

    def __init__(
        self,
        webhook_url: str,
        mention_user_ids: Iterable[str] = (),
        timeout: float = 5.0,
        opener: _Opener | None = None,
        include_summary: bool = False,
    ) -> None:
        self._webhook_url, self._webhook_secret = _validate_webhook_url(webhook_url)
        self._upload_url = _upload_url(self._webhook_url, self._webhook_secret)
        self._mention_user_ids = _normalise_mentions(mention_user_ids)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ValueError("timeout must be a positive number")
        self._timeout = float(timeout)
        self._opener = opener if opener is not None else urllib.request.build_opener()
        self._include_summary = bool(include_summary)

    def send(self, event: AgentEvent) -> None:
        message = format_event(
            event,
            include_summary=self._include_summary,
            project_basename_only=True,
        )
        rendered = f"{message.title}\n{message.body}"
        if self._include_summary and needs_summary_attachment(
            event,
            rendered,
            text_byte_limit=_MAX_TEXT_BYTES,
        ):
            attachment = format_summary_attachment(event)
            try:
                media_id = self._upload_markdown(attachment.filename, attachment.content)
                self._send_text(format_attachment_notice(event))
                self._send_message(
                    {"msgtype": "file", "file": {"media_id": media_id}},
                    action="file notification",
                )
                return
            except NotificationError as error:
                # A file permission or upload outage must not discard the final
                # answer. Text chunks are less convenient but lossless.
                LOGGER.warning(
                    "WeCom Markdown attachment failed; using text chunks: %s",
                    self._redact(str(error)),
                )
                self._send_text_chunks(rendered)
                return

        self._send_text(rendered)

    def _send_text(self, content: str, *, mention: bool = True) -> None:
        text: dict[str, Any] = {
            "content": _truncate_utf8(content, _MAX_TEXT_BYTES)
        }
        if mention and self._mention_user_ids:
            text["mentioned_list"] = list(self._mention_user_ids)
        self._send_message({"msgtype": "text", "text": text})

    def _send_text_chunks(self, content: str) -> None:
        chunks = _split_utf8(
            content,
            _MAX_TEXT_BYTES - _CHUNK_PREFIX_RESERVE_BYTES,
        )
        if len(chunks) == 1:
            self._send_text(chunks[0])
            return
        total = len(chunks)
        for index, chunk in enumerate(chunks, start=1):
            self._send_text(
                f"[{index}/{total}]\n{chunk}",
                mention=index == 1,
            )

    def _upload_markdown(self, filename: str, content: bytes) -> str:
        boundary = f"vibe-monitor-{secrets.token_hex(12)}"
        body = _multipart_file_body(boundary, filename, content)
        request = urllib.request.Request(
            self._upload_url,
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        result = self._perform_request(request, action="file upload")
        media_id = result.get("media_id")
        if not isinstance(media_id, str) or not media_id.strip():
            raise NotificationError(
                "WeCom file upload returned no media_id",
                retryable=True,
            )
        return media_id

    def _send_message(self, payload: Mapping[str, Any], *, action: str = "notification") -> None:
        body = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        request = urllib.request.Request(
            self._webhook_url,
            data=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        self._perform_request(request, action=action)

    def _perform_request(
        self,
        request: urllib.request.Request,
        *,
        action: str,
    ) -> Mapping[str, Any]:
        response: Any | None = None
        try:
            response = self._opener.open(request, timeout=self._timeout)
            status = _response_status(response)
            raw_response = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(raw_response) > _MAX_RESPONSE_BYTES:
                raise NotificationError("WeCom returned an oversized response", retryable=True)
            if status is not None and not 200 <= status < 300:
                raise NotificationError(
                    f"WeCom {action} returned HTTP {status}",
                    retryable=status == 429 or status >= 500,
                )
            result = _decode_response(raw_response)
            if result.get("errcode") != 0:
                code = result.get("errcode", "unknown")
                detail = self._redact(str(result.get("errmsg") or "request rejected"))
                raise NotificationError(
                    f"WeCom rejected the {action} ({code}): {detail}",
                    retryable=code in {-1, 45009},
                )
            return result
        except NotificationError:
            raise
        except urllib.error.HTTPError as exc:
            detail = self._redact(str(exc).strip() or f"HTTP {exc.code}")
            raise NotificationError(
                f"WeCom {action} failed: {detail}",
                retryable=exc.code == 429 or exc.code >= 500,
            ) from None
        except Exception as exc:
            detail = self._redact(str(exc).strip() or type(exc).__name__)
            raise NotificationError(
                f"WeCom {action} failed: {detail}", retryable=True
            ) from None
        finally:
            if response is not None:
                close = getattr(response, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        # Closing a best-effort HTTP response must not replace a
                        # sanitized delivery error with an arbitrary raw error.
                        pass

    def _redact(self, value: str) -> str:
        redacted = _KEY_PATTERN.sub(r"\1<redacted>", value)
        if self._webhook_secret:
            redacted = redacted.replace(self._webhook_secret, "<redacted>")
        return redacted


def _validate_webhook_url(value: str) -> tuple[str, str]:
    if not isinstance(value, str):
        raise TypeError("webhook_url must be a string")
    url = value.strip()
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("webhook_url is not a valid URL") from exc

    valid_target = (
        parsed.scheme.lower() == "https"
        and parsed.hostname is not None
        and parsed.hostname.lower() == _WECOM_HOST
        and parsed.path == _WECOM_WEBHOOK_PATH
        and parsed.username is None
        and parsed.password is None
        and port in (None, 443)
    )
    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    keys = query.get("key", [])
    if not valid_target or len(keys) != 1 or not keys[0].strip():
        raise ValueError("webhook_url must be an official HTTPS WeCom group webhook URL")
    return url, keys[0]


def _normalise_mentions(values: Iterable[str]) -> tuple[str, ...]:
    if isinstance(values, str):
        values = (values,)
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        mention = str(value).strip()
        if mention and mention not in seen:
            result.append(mention)
            seen.add(mention)
    return tuple(result)


def _upload_url(webhook_url: str, secret: str) -> str:
    parsed = urllib.parse.urlsplit(webhook_url)
    query = urllib.parse.urlencode({"key": secret, "type": "file"})
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, _WECOM_UPLOAD_PATH, query, "")
    )


def _multipart_file_body(boundary: str, filename: str, content: bytes) -> bytes:
    safe_filename = re.sub(r"[^A-Za-z0-9._-]+", "-", filename).strip("-.")
    safe_filename = safe_filename or "vibe-monitor-summary.md"
    prefix = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="media"; filename="{safe_filename}"\r\n'
        "Content-Type: text/markdown; charset=utf-8\r\n\r\n"
    ).encode("ascii")
    suffix = f"\r\n--{boundary}--\r\n".encode("ascii")
    return prefix + content + suffix


def _truncate_utf8(value: str, limit: int) -> str:
    encoded = value.encode("utf-8")
    if len(encoded) <= limit:
        return value
    suffix = "…"
    available = limit - len(suffix.encode("utf-8"))
    return encoded[:available].decode("utf-8", errors="ignore") + suffix


def _split_utf8(value: str, limit: int) -> list[str]:
    if limit <= 0:
        raise ValueError("limit must be positive")
    chunks: list[str] = []
    current: list[str] = []
    current_size = 0
    for character in value:
        size = len(character.encode("utf-8"))
        if current and current_size + size > limit:
            chunks.append("".join(current))
            current = []
            current_size = 0
        current.append(character)
        current_size += size
    if current or not chunks:
        chunks.append("".join(current))
    return chunks


def _response_status(response: Any) -> int | None:
    status = getattr(response, "status", None)
    if isinstance(status, int):
        return status
    getcode = getattr(response, "getcode", None)
    if callable(getcode):
        code = getcode()
        return code if isinstance(code, int) else None
    return None


def _decode_response(value: Any) -> Mapping[str, Any]:
    if isinstance(value, bytes):
        value = value.decode("utf-8")
    try:
        result = json.loads(value)
    except (TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NotificationError("WeCom returned an invalid response", retryable=True) from exc
    if not isinstance(result, Mapping):
        raise NotificationError("WeCom returned an invalid response", retryable=True)
    return result
