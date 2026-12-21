"""Shared native quota card styling and metrics for Codex and Antigravity."""

from datetime import datetime
from typing import Any

from .codex_usage import UsageProgress


def is_five_hour_label(value: str) -> bool:
    return value == "5 小时" or value.endswith(" · 5 小时")

_PANEL_CSS = b"""
.quota-card {
    background-color: @theme_base_color;
    color: @theme_fg_color;
    border: 1px solid alpha(@theme_fg_color, 0.14);
    border-radius: 12px;
    padding: 14px;
}
.quota-title { font-size: 18px; font-weight: bold; }
.quota-more { font-weight: bold; letter-spacing: 2px; padding: 2px 6px; }
.quota-plan {
    background-color: alpha(@theme_selected_bg_color, 0.13);
    color: @theme_fg_color;
    border-radius: 6px;
    padding: 3px 9px;
    font-weight: bold;
}
.quota-caption { font-size: 12px; color: alpha(@theme_fg_color, 0.8); }
.quota-period { font-size: 15px; font-weight: bold; }
.quota-value { font-size: 18px; font-weight: bold; }
.quota-within { color: mix(#168266, @theme_fg_color, 0.16); }
.quota-over { color: mix(#df591d, @theme_fg_color, 0.14); }
.quota-progress trough {
    min-height: 10px; border: none; border-radius: 6px;
    background-image: none; background-color: alpha(@theme_fg_color, 0.12);
}
.quota-progress progress {
    min-width: 0; min-height: 10px; border: none; border-radius: 6px;
    background-image: none; background-color: #249878;
}
.quota-progress.no-estimate progress { background-color: #838b9c; }
.quota-mark {
    background-color: #272333; border: 2px solid #ffffff; border-radius: 4px;
}
"""


def style(widget: Any, css: Any, name: str, Gtk: Any) -> Any:
    context = widget.get_style_context()
    context.add_class(name)
    context.add_provider(css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    return widget


def label(text: str, Gtk: Any, css: Any, name: str = "") -> Any:
    widget = Gtk.Label(label=text, xalign=0)
    widget.set_line_wrap(True)
    widget.set_max_width_chars(48)
    return style(widget, css, name, Gtk) if name else widget


def account_actions(header: Any, Gtk: Any, css: Any, expanded: set, key: int | str) -> Any:
    """Keep each account's controls together, even as its quotas are redrawn."""
    actions = Gtk.Box(spacing=8)
    more = style(Gtk.ToggleButton(label="•••"), css, "quota-more", Gtk)
    more.get_style_context().add_class("flat")
    more.set_tooltip_text("账户操作")
    more.set_active(key in expanded)
    header.pack_end(more, False, False, 0)

    def toggle(button):
        if button.get_active():
            expanded.add(key)
            actions.set_no_show_all(False)
            actions.show_all()
        else:
            expanded.discard(key)
            actions.set_no_show_all(True)
            actions.hide()

    more.connect("toggled", toggle)
    actions.set_no_show_all(key not in expanded)
    return actions


def _usage_bar(progress: UsageProgress, Gtk: Any, css: Any) -> Any:
    bar = style(Gtk.ProgressBar(), css, "quota-progress", Gtk)
    bar.set_fraction(progress.used / 100)
    expected = progress.expected
    if expected is None:
        bar.get_style_context().add_class("no-estimate")
        return bar
    if progress.used > expected:
        # GTK paints the gradient inside the filled portion of the trough.
        split = 100 * expected / progress.used
        paint = Gtk.CssProvider()
        paint.load_from_data((
            ".quota-progress progress { background-image: linear-gradient(to right, "
            f"#249878 {split:.4f}%, #e66a32 {split:.4f}%); }}"
        ).encode())
        bar.get_style_context().add_provider(paint, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
    overlay = Gtk.Overlay()
    overlay.set_size_request(-1, 22)
    bar.set_valign(Gtk.Align.CENTER)
    overlay.add(bar)
    mark = style(Gtk.Box(), css, "quota-mark", Gtk)
    overlay.add_overlay(mark)

    def position(container, _child, rect):
        width = container.get_allocated_width()
        rect.width, rect.height = 8, 22
        rect.x = max(0, min(width - rect.width, round(width * expected / 100) - rect.width // 2))
        rect.y = (container.get_allocated_height() - rect.height) // 2
        return True

    overlay.connect("get-child-position", position)
    return overlay


def add_windows(card: Any, windows: Any, Gtk: Any, css: Any, now: datetime) -> None:
    for window in windows:
        metric = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        card.pack_start(metric, False, False, 0)
        line = Gtk.Box(spacing=22)
        line.pack_start(label(window.label, Gtk, css, "quota-period"), True, True, 0)
        metric.pack_start(line, False, False, 0)
        progress = window.progress(now)
        if progress is None:
            line.pack_end(label(window.value_text, Gtk, css, "quota-value"), False, False, 0)
            metric.pack_start(label(window.reset_text, Gtk, css, "quota-caption"), False, False, 0)
            continue
        tone = None
        if progress.expected is not None:
            tone = "quota-over" if progress.used > progress.expected else "quota-within"
        for title, value in (("预计已用", progress.expected_text), ("实际已用", f"{progress.used:g}%"),
                             ("剩余", f"{progress.remaining:g}%")):
            pair = Gtk.Box(spacing=5)
            if title != "剩余":
                pair.set_size_request(120, -1)
            pair.pack_start(label(title, Gtk, css, "quota-caption"), False, False, 0)
            number = label(value, Gtk, css, "quota-value")
            if title == "实际已用" and tone:
                number.get_style_context().add_class(tone)
            pair.pack_start(number, False, False, 0)
            line.pack_start(pair, False, False, 0)
        metric.pack_start(_usage_bar(progress, Gtk, css), False, False, 0)
        caption = Gtk.Box(spacing=8)
        caption.pack_start(label(window.reset_text, Gtk, css, "quota-caption"), True, True, 0)
        delta = label(progress.difference, Gtk, css, "quota-caption")
        if tone:
            delta.get_style_context().add_class(tone)
        caption.pack_end(delta, False, False, 0)
        metric.pack_start(caption, False, False, 0)
