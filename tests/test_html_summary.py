from __future__ import annotations

import unittest
from html.parser import HTMLParser

from vibe_monitor.model import AgentEvent, EventType
from vibe_monitor.notifiers.html_summary import format_html_summary_attachment


class _Document(HTMLParser):
    def __init__(self, source: str) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.text: list[str] = []
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)


def _render(summary: str, **fields) -> str:
    event = AgentEvent("codex", "session", EventType.RUN_COMPLETED, summary=summary, **fields)
    return format_html_summary_attachment(event).content.decode("utf-8")


class HtmlSummaryTests(unittest.TestCase):
    def test_table_cells_alignment_and_escaped_pipes(self) -> None:
        document = _render(
            "| 名称 | 结果 |\n| :--- | ---: |\n"
            "| 值 \\| 名称 | `a\\|b` |\n| 中文长描述" + "内容" * 100 + " | **通过** |"
        )
        parsed = _Document(document)
        tags = [tag for tag, _ in parsed.tags]
        self.assertEqual(1, tags.count("table"))
        self.assertEqual(2, tags.count("th"))
        self.assertEqual(4, tags.count("td"))
        self.assertIn("值 | 名称", "".join(parsed.text))
        self.assertIn("a|b", "".join(parsed.text))
        self.assertIn("<code>a|b</code>", document)
        self.assertIn('<td style="text-align:right">', document)
        self.assertIn('class="table-scroll"', document)
        self.assertIn("内容" * 100, document)

    def test_tables_in_fenced_code_are_preserved_as_code(self) -> None:
        table = "| A | B |\n| --- | --- |\n| 1 | 2 |"
        document = _render(f"{table}\n\n```markdown\n{table}\n```\n\n{table}")
        parsed = _Document(document)
        tags = [tag for tag, _ in parsed.tags]
        self.assertEqual(2, tags.count("table"))
        self.assertEqual(1, tags.count("pre"))
        self.assertIn(table, document)

    def test_malformed_table_keeps_cells_that_gfm_would_discard(self) -> None:
        table = "| A | B |\n| --- | --- |\n| 1 | 2 | 必须保留的第三列 |"
        document = _render(table)
        parsed = _Document(document)
        self.assertNotIn("table", [tag for tag, _ in parsed.tags])
        self.assertIn("pre", [tag for tag, _ in parsed.tags])
        self.assertIn(table, "".join(parsed.text))

    def test_empty_cells_and_no_outer_pipes_are_valid_tables(self) -> None:
        for table in (
            "| A | | C |\n| --- | --- | --- |\n| 1 | | 3 |",
            "A | B\n--- | ---\n1 | 2",
            "> | A | B |\n> | --- | --- |\n> | 1 | 2 |",
        ):
            with self.subTest(table=table):
                document = _render(table)
                self.assertIn("<table>", document)
                self.assertNotIn("<pre>", document)

    def test_raw_html_and_unsafe_links_cannot_execute_or_fetch(self) -> None:
        source = (
            '<script>alert(1)</script>\n<iframe src="https://example.com/"></iframe>\n'
            '<img src="file:///etc/passwd" onerror="alert(1)">\n\n'
            '[bad](javascript:alert(1)) [local](file:///etc/passwd)\n\n'
            '![remote](https://example.com/image.png)\n\n'
            '[documentation](https://example.com/docs)'
        )
        parsed = _Document(_render(source))
        self.assertFalse({"script", "iframe", "img", "object", "link"}.intersection(tag for tag, _ in parsed.tags))
        self.assertIn('<script>alert(1)</script>', "".join(parsed.text))
        links = [attrs["href"] for tag, attrs in parsed.tags if tag == "a"]
        self.assertIn("https://example.com/docs", links)
        self.assertFalse(any(link.startswith(("javascript:", "file:")) for link in links))

    def test_provider_names_reply_labels_and_full_content_remain(self) -> None:
        for provider in ("codex", "claude", "cursor", "hermes"):
            for kind in (EventType.RUN_COMPLETED, EventType.RUN_PROGRESS, EventType.RUN_WAITING, EventType.REPLY_RECEIVED):
                with self.subTest(provider=provider, kind=kind):
                    event = AgentEvent(
                        provider, "session", kind,
                        occurred_at="2026-10-08T12:34:56+00:00", project="/private/work/project",
                        summary="## 结果\n\n- **通过**\n\n" + "完整结果" * 200,
                    )
                    attachment = format_html_summary_attachment(event)
                    document = attachment.content.decode()
                    self.assertEqual(f"{provider.capitalize()}-20261008123456.html", attachment.filename)
                    self.assertIn(f"<title>{provider.capitalize()} · ", document)
                    self.assertIn("<h2>结果</h2>", document)
                    self.assertIn("<strong>通过</strong>", document)
                    self.assertIn("完整结果" * 200, document)
                    self.assertNotIn("/private/work/", document)


if __name__ == "__main__":
    unittest.main()
