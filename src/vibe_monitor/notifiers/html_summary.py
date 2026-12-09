from __future__ import annotations

from html import escape
from pathlib import PurePosixPath

from markdown_it import MarkdownIt
from markdown_it.rules_block.table import escapedSplit
from markdown_it.token import Token

from ..model import AgentEvent
from .base import SummaryAttachment, format_summary_attachment


_STYLES = """
* { box-sizing: border-box; }
body {
  margin: 0; background: #f5f7fa; color: #263244;
  font: 16px/1.7 system-ui, -apple-system, "Segoe UI", "Noto Sans CJK SC", sans-serif;
}
main {
  max-width: 1100px; margin: 24px auto; padding: 28px;
  background: white; border: 1px solid #e0e6ed; border-radius: 12px;
  overflow-wrap: anywhere;
}
h1 { margin: 0 0 20px; font-size: 26px; line-height: 1.4; color: #1e3a5f; }
h2 { margin: 28px 0 12px; font-size: 21px; line-height: 1.5; }
h3, h4, h5, h6 { margin: 24px 0 10px; line-height: 1.5; }
p { margin: 12px 0; }
ul, ol { padding-left: 24px; }
li { margin: 6px 0; }
a { color: #245fc4; text-decoration: underline; }
blockquote { margin: 16px 0; padding: 4px 16px; border-left: 4px solid #a5bedb; color: #526174; }
hr { border: 0; border-top: 1px solid #e0e6ed; margin: 24px 0; }
code { font: 0.9em/1.6 "DejaVu Sans Mono", Consolas, monospace; background: #eef2f6; padding: 2px 5px; border-radius: 4px; }
pre { padding: 16px; background: #182434; color: #e6edf5; border-radius: 8px; overflow-x: auto; }
pre code { padding: 0; background: transparent; color: inherit; white-space: pre; }
.table-scroll { width: 100%; overflow-x: auto; margin: 18px 0; }
table { width: 100%; border-collapse: collapse; text-align: left; font-size: 15px; }
th, td {
  min-width: 9rem; max-width: 28rem; padding: 11px 14px;
  border: 1px solid #dce3eb; vertical-align: top; overflow-wrap: anywhere;
}
th { background: #eaf0f8; color: #233e61; font-weight: 600; }
tbody tr:nth-child(even) { background: #f8fafc; }
@media (max-width: 600px) {
  body { font-size: 15px; }
  main { margin: 0; padding: 18px 14px; border: 0; border-radius: 0; }
  h1 { font-size: 23px; }
  th, td { padding: 9px 11px; }
}
"""


def format_html_summary_attachment(event: AgentEvent) -> SummaryAttachment:
    """Render a full reply as a standalone HTML file for Feishu preview."""

    attachment = format_summary_attachment(event)
    markdown = attachment.content.decode("utf-8")
    title = markdown.split("\n", 1)[0].removeprefix("# ")
    # Assistant output is text, not executable HTML. Images remain textual
    # references rather than fetching local files or remote resources.
    renderer = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
    renderer.disable("image")
    renderer.renderer.rules["table_open"] = lambda *_args: '<div class="table-scroll"><table>\n'
    renderer.renderer.rules["table_close"] = lambda *_args: '</table></div>\n'
    tokens = renderer.parse(markdown)
    lines = markdown.splitlines()
    for index in range(len(tokens) - 1, -1, -1):
        token = tokens[index]
        if token.type != "table_open" or token.map is None:
            continue
        start, end = token.map
        rows = []
        for line in lines[start:end]:
            cells = escapedSplit(line.strip())
            if cells[0] == "":
                cells.pop(0)
            if cells and cells[-1] == "":
                cells.pop()
            rows.append(cells)
        # GFM discards cells beyond the header width. Preserve a malformed
        # table literally instead of losing part of the assistant's reply.
        if any(len(row) > len(rows[0]) for row in rows[2:]):
            close = next(i for i in range(index + 1, len(tokens)) if tokens[i].type == "table_close")
            literal = Token("fence", "code", 0)
            literal.content = "\n".join(lines[start:end]) + "\n"
            tokens[index:close + 1] = [literal]
    body = renderer.renderer.render(tokens, renderer.options, {})
    document = (
        '<!doctype html>\n<html lang="zh-CN">\n<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta http-equiv="Content-Security-Policy" '
        'content="default-src \'none\'; style-src \'unsafe-inline\'">\n'
        f'<title>{escape(title)}</title>\n<style>{_STYLES}</style>\n'
        f'</head>\n<body>\n<main>\n{body}</main>\n</body>\n</html>\n'
    )
    return SummaryAttachment(
        filename=str(PurePosixPath(attachment.filename).with_suffix(".html")),
        content=document.encode("utf-8"),
    )
