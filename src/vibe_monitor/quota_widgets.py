"""Shared native quota card styling and metrics for Codex and Antigravity."""

from typing import Any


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
.quota-plan {
    background-color: alpha(@theme_selected_bg_color, 0.13);
    color: @theme_fg_color;
    border-radius: 6px;
    padding: 3px 9px;
    font-weight: bold;
}
.quota-caption { font-size: 12px; }
.quota-value { font-size: 22px; font-weight: bold; }
.quota-progress trough { min-height: 7px; border: none; border-radius: 4px; }
.quota-progress progress {
    min-height: 7px; border: none; border-radius: 4px;
    background-image: none; background-color: #378568;
}
.quota-progress.low progress { background-color: #b77918; }
.quota-progress.empty progress { background-color: #c74b51; }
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


def add_windows(card: Any, windows: Any, Gtk: Any, css: Any) -> None:
    for window in windows:
        metric = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.pack_start(metric, False, False, 0)
        line = Gtk.Box(spacing=12)
        line.pack_start(label(window.label, Gtk, css), True, True, 0)
        line.pack_end(label(window.value_text, Gtk, css, "quota-value"), False, False, 0)
        metric.pack_start(line, False, False, 0)
        if window.remaining is not None and not window.disabled:
            bar = style(Gtk.ProgressBar(), css, "quota-progress", Gtk)
            bar.set_fraction(window.remaining / 100)
            if window.remaining <= 20:
                bar.get_style_context().add_class("empty" if window.remaining == 0 else "low")
            metric.pack_start(bar, False, False, 0)
        metric.pack_start(label(window.reset_text, Gtk, css, "quota-caption"), False, False, 0)
