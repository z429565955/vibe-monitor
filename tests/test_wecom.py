from __future__ import annotations

import json
import unittest
import urllib.error
import urllib.request
from typing import Any

from vibe_monitor.model import AgentEvent, EventType
from vibe_monitor.notifiers import NotificationError, Notifier, WeComNotifier


WEBHOOK = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=top-secret"


class FakeResponse:
    def __init__(self, payload: bytes, *, status: int = 200) -> None:
        self.payload = payload
        self.status = status
        self.closed = False

    def read(self, limit: int = -1) -> bytes:
        return self.payload if limit < 0 else self.payload[:limit]

    def close(self) -> None:
        self.closed = True


class FakeOpener:
    def __init__(self, response: FakeResponse | None = None, error: Exception | None = None) -> None:
        self.response = response or FakeResponse(b'{"errcode":0,"errmsg":"ok"}')
        self.error = error
        self.request: urllib.request.Request | None = None
        self.requests: list[urllib.request.Request] = []
        self.timeout: float | None = None

    def open(self, request: urllib.request.Request, *, timeout: float) -> FakeResponse:
        self.request = request
        self.requests.append(request)
        self.timeout = timeout
        if self.error is not None:
            raise self.error
        return self.response


class SequenceOpener:
    def __init__(self, *responses: FakeResponse) -> None:
        self.responses = list(responses)
        self.requests: list[urllib.request.Request] = []

    def open(self, request: urllib.request.Request, *, timeout: float) -> FakeResponse:
        self.requests.append(request)
        if self.responses:
            return self.responses.pop(0)
        return FakeResponse(b'{"errcode":0,"errmsg":"ok"}')


class WeComNotifierTests(unittest.TestCase):
    def test_posts_utf8_text_with_mentions_and_timeout(self) -> None:
        opener = FakeOpener()
        notifier = WeComNotifier(
            WEBHOOK,
            mention_user_ids=("alice", " alice ", "bob"),
            timeout=2.5,
            opener=opener,
        )
        self.assertIsInstance(notifier, Notifier)

        notifier.send(
            AgentEvent(
                "codex",
                "session-1",
                EventType.USER_ACTION_REQUIRED,
                project="demo",
                summary="需要确认",
            )
        )

        self.assertEqual(2.5, opener.timeout)
        self.assertIsNotNone(opener.request)
        request = opener.request
        assert request is not None
        self.assertEqual("POST", request.get_method())
        self.assertEqual(WEBHOOK, request.full_url)
        self.assertIn("application/json", request.get_header("Content-type"))
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual("text", payload["msgtype"])
        self.assertEqual(["alice", "bob"], payload["text"]["mentioned_list"])
        self.assertIn("codex · Needs attention", payload["text"]["content"])
        self.assertIn("Project: demo", payload["text"]["content"])
        self.assertNotIn("需要确认", payload["text"]["content"])
        self.assertTrue(opener.response.closed)

    def test_summary_can_be_explicitly_enabled(self) -> None:
        opener = FakeOpener()
        notifier = WeComNotifier(WEBHOOK, opener=opener, include_summary=True)
        notifier.send(
            AgentEvent(
                "claude",
                "session-1",
                EventType.RUN_FAILED,
                project="/home/user/private/demo",
                summary="safe summary",
            )
        )
        assert opener.request is not None
        content = json.loads(opener.request.data.decode("utf-8"))["text"]["content"]
        self.assertIn("demo: safe summary", content)
        self.assertNotIn("/home/user/private", content)

    def test_long_completion_is_uploaded_and_sent_as_markdown(self) -> None:
        opener = SequenceOpener(
            FakeResponse(
                b'{"errcode":0,"errmsg":"ok","type":"file","media_id":"media-1"}'
            ),
            FakeResponse(b'{"errcode":0,"errmsg":"ok"}'),
            FakeResponse(b'{"errcode":0,"errmsg":"ok"}'),
        )
        notifier = WeComNotifier(
            WEBHOOK,
            opener=opener,
            include_summary=True,
        )
        # Exactly 500 characters: the character threshold alone does not
        # trigger, but UTF-8 plus the notification header exceeds 2048 bytes.
        summary = "🙂" * 500

        notifier.send(
            AgentEvent(
                "claude",
                "session-1",
                EventType.RUN_COMPLETED,
                occurred_at="2026-07-22T08:09:10+00:00",
                project=f"/home/user/private/{'project-' * 12}demo",
                summary=summary,
            )
        )

        self.assertEqual(3, len(opener.requests))
        upload, notice, attachment = opener.requests
        self.assertIn("/cgi-bin/webhook/upload_media", upload.full_url)
        self.assertIn("type=file", upload.full_url)
        self.assertIn(b"Claude-20260722080910.md", upload.data)
        self.assertIn(summary.encode("utf-8"), upload.data)
        self.assertNotIn(b"/home/user/private", upload.data)

        notice_payload = json.loads(notice.data.decode("utf-8"))
        self.assertEqual("text", notice_payload["msgtype"])
        self.assertIn("attached as Markdown", notice_payload["text"]["content"])
        self.assertNotIn(summary, notice_payload["text"]["content"])
        file_payload = json.loads(attachment.data.decode("utf-8"))
        self.assertEqual(
            {"msgtype": "file", "file": {"media_id": "media-1"}},
            file_payload,
        )

    def test_file_upload_failure_falls_back_to_lossless_utf8_chunks(self) -> None:
        opener = SequenceOpener(
            FakeResponse(b'{"errcode":0,"errmsg":"ok"}'),
        )
        notifier = WeComNotifier(
            WEBHOOK,
            mention_user_ids=("alice",),
            opener=opener,
            include_summary=True,
        )
        summary = "结论🙂" * 600
        event = AgentEvent(
            "codex",
            "session-1",
            EventType.RUN_COMPLETED,
            project="demo",
            summary=summary,
        )

        with self.assertLogs("vibe_monitor.notifiers.wecom", level="WARNING"):
            notifier.send(event)

        text_requests = opener.requests[1:]
        self.assertGreater(len(text_requests), 1)
        contents = [
            json.loads(request.data.decode("utf-8"))["text"]["content"]
            for request in text_requests
        ]
        recovered = "".join(content.split("\n", 1)[1] for content in contents)
        self.assertEqual(f"codex · Turn ended\ndemo: {summary}", recovered)
        self.assertTrue(all(len(content.encode("utf-8")) <= 2048 for content in contents))
        first_payload = json.loads(text_requests[0].data.decode("utf-8"))
        second_payload = json.loads(text_requests[1].data.decode("utf-8"))
        self.assertEqual(["alice"], first_payload["text"]["mentioned_list"])
        self.assertNotIn("mentioned_list", second_payload["text"])

    def test_transport_error_redacts_the_webhook_secret(self) -> None:
        opener = FakeOpener(
            error=RuntimeError(
                "POST https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=top-secret failed"
            )
        )
        notifier = WeComNotifier(WEBHOOK, opener=opener)

        with self.assertRaises(NotificationError) as caught:
            notifier.send(AgentEvent("codex", "s1", EventType.RUN_FAILED))

        message = str(caught.exception)
        self.assertNotIn("top-secret", message)
        self.assertIn("<redacted>", message)
        self.assertTrue(caught.exception.retryable)

    def test_api_error_is_reported_without_leaking_the_key(self) -> None:
        response = FakeResponse(
            b'{"errcode":45009,"errmsg":"key=top-secret rate limited"}'
        )
        notifier = WeComNotifier(WEBHOOK, opener=FakeOpener(response=response))

        with self.assertRaises(NotificationError) as caught:
            notifier.send(AgentEvent("codex", "s1", EventType.RUN_COMPLETED))

        self.assertIn("45009", str(caught.exception))
        self.assertNotIn("top-secret", str(caught.exception))
        self.assertTrue(caught.exception.retryable)
        self.assertTrue(response.closed)

    def test_auth_http_error_is_not_retried(self) -> None:
        opener = FakeOpener(
            error=urllib.error.HTTPError(WEBHOOK, 401, "Unauthorized", None, None)
        )
        notifier = WeComNotifier(WEBHOOK, opener=opener)
        with self.assertRaises(NotificationError) as caught:
            notifier.send(AgentEvent("codex", "s1", EventType.RUN_FAILED))
        self.assertFalse(caught.exception.retryable)
        self.assertNotIn("top-secret", str(caught.exception))

    def test_rejects_non_official_or_insecure_webhook_urls(self) -> None:
        invalid = (
            "http://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=secret",
            "https://example.com/cgi-bin/webhook/send?key=secret",
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send",
        )
        for url in invalid:
            with self.subTest(url=url), self.assertRaises(ValueError):
                WeComNotifier(url)

    def test_timeout_must_be_positive(self) -> None:
        for timeout in (0, -1, True):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                WeComNotifier(WEBHOOK, timeout=timeout)


if __name__ == "__main__":
    unittest.main()
