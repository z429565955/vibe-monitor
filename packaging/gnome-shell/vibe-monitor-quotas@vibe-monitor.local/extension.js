import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import {isVibeIndicator, parseProgress} from './progress.js';

// Match quota_widgets._usage_bar at the Shell font scale. Keep the ends
// round even when the fill is narrower than the track is tall.
function roundedBar(cr, x, y, width, height) {
    const r = Math.min(width, height) / 2;
    const half = Math.PI / 2;
    cr.arc(x + width - r, y + r, r, -half, 0);
    cr.arc(x + width - r, y + height - r, r, 0, half);
    cr.arc(x + r, y + height - r, r, half, Math.PI);
    cr.arc(x + r, y + r, r, Math.PI, 3 * half);
    cr.closePath();
}

function paintBar(area, {expected, used}) {
    const cr = area.get_context();
    try {
        const [width, height] = area.get_surface_size();
        if (height <= 0 || width < height)
            return;

        const scale = height / 22;
        const track = 10 * scale;
        const y = (height - track) / 2;
        const position = percent => width * percent / 100;
        const fg = area.get_theme_node().get_foreground_color();
        roundedBar(cr, 0, y, width, track);
        cr.setSourceRGBA(fg.red / 255, fg.green / 255, fg.blue / 255, 0.12);
        cr.fill();

        if (used > 0) {
            cr.save();
            roundedBar(cr, 0, y, position(used), track);
            cr.clip();
            if (expected === null)
                cr.setSourceRGB(131 / 255, 139 / 255, 156 / 255);
            else
                cr.setSourceRGB(36 / 255, 152 / 255, 120 / 255);
            cr.paint();
            if (expected !== null && used > expected) {
                cr.setSourceRGB(230 / 255, 106 / 255, 50 / 255);
                cr.rectangle(position(expected), y, position(used) - position(expected), track);
                cr.fill();
            }
            cr.restore();
        }
        if (expected !== null) {
            const inset = 2 * scale;
            const mark = 8 * scale;
            const x = Math.max(0, Math.min(width - mark, position(expected) - mark / 2));
            roundedBar(cr, x, 0, mark, height);
            cr.setSourceRGB(1, 1, 1);
            cr.fill();
            roundedBar(cr, x + inset, inset, mark - 2 * inset, height - 2 * inset);
            cr.setSourceRGB(39 / 255, 35 / 255, 51 / 255);
            cr.fill();
        }
    } finally {
        cr.$dispose();
    }
}

function label(text, style) {
    return new St.Label({text, style_class: style, y_align: Clutter.ActorAlign.CENTER});
}

function usageCells(container, data) {
    const bar = new St.DrawingArea({
        style_class: 'vibe-monitor-quota-bar', y_align: Clutter.ActorAlign.CENTER, x_expand: true,
    });
    bar.connect('repaint', area => paintBar(area, data));
    const estimate = label('预计 ' + (data.expected === null ? '—' : data.expected + '%'), 'vibe-monitor-quota-expected');
    const usage = label('已用 ' + data.used + '%', 'vibe-monitor-quota-usage');
    if (data.expected !== null) {
        container.connect('style-changed', () => {
            const fg = container.get_theme_node().get_foreground_color();
            const lightText = fg.red + fg.green + fg.blue > 3 * 128;
            const over = data.used > data.expected;
            const color = over ? (lightText ? '#ffae77' : '#ba450a')
                : (lightText ? '#60ddbb' : '#087356');
            usage.set_style('color: ' + color + ';');
        });
    }
    return [bar, estimate, usage];
}

function quotaRow(data) {
    const row = new St.BoxLayout({
        style_class: 'vibe-monitor-quota', orientation: Clutter.Orientation.VERTICAL, x_expand: true,
    });
    const header = new St.BoxLayout({style_class: 'vibe-monitor-quota-line'});
    row.add_child(header);
    const title = label(data.title, 'vibe-monitor-quota-name');
    title.x_expand = true;
    header.add_child(title);

    if (data.windows) {
        // Shared columns keep both bars the same length with fractional readings.
        const layout = new Clutter.GridLayout();
        const grid = new St.Widget({style_class: 'vibe-monitor-quota-window', layout_manager: layout});
        layout.hookup_style(grid);
        row.add_child(grid);
        data.windows.forEach((window, index) => {
            layout.attach(label(window.period, 'vibe-monitor-quota-period'), 0, index, 1, 1);
            if (window.message) {
                layout.attach(label(window.message, 'vibe-monitor-quota-message'), 1, index, 4, 1);
                return;
            }
            const cells = usageCells(grid, window);
            cells.push(label('余 ' + window.remaining + '%', 'vibe-monitor-quota-left'));
            cells.forEach((cell, col) => layout.attach(cell, col + 1, index, 1, 1));
        });
    } else {
        const period = data.period ? data.period + ' ' : '';
        header.add_child(label(period + '余 ' + data.remaining + '%', 'vibe-monitor-quota-left'));
        if (data.week)
            header.add_child(label('周余 ' + data.week, 'vibe-monitor-quota-week'));
        const line = new St.BoxLayout({style_class: 'vibe-monitor-quota-line'});
        row.add_child(line);
        usageCells(line, data).forEach(cell => line.add_child(cell));
    }
    return row;
}

export default class VibeMonitorQuotas extends Extension {
    enable() {
        this._watches = new Map();
        this._pending = 0;
        // GNOME adds the panel child before registering its statusArea role.
        for (const box of [Main.panel._leftBox, Main.panel._centerBox, Main.panel._rightBox]) {
            box.connectObject('child-added', () => {
                if (this._pending)
                    return;
                this._pending = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
                    this._pending = 0;
                    this._findIndicator();
                    return GLib.SOURCE_REMOVE;
                });
            }, this);
        }
        this._findIndicator();
    }

    _findIndicator() {
        for (const [role, icon] of Object.entries(Main.panel.statusArea)) {
            if (icon?.menu?.box && isVibeIndicator(role, icon._indicator?.id))
                this._watchMenu(icon.menu.box, true);
        }
    }

    _watchMenu(box, top) {
        if (this._watches.has(box))
            return;
        const watchItem = item => {
            if (!item.label || (top && !item.menu?.box) || this._watches.has(item))
                return;
            if (top)
                this._watchMenu(item.menu.box, false);

            // Keep the original label (including its accessible text), action
            // handlers, arrow and submenu intact. Only swap the visible content.
            let row = null;
            const restore = () => {
                if (row) {
                    row.destroy();
                    row = null;
                    if (top) {
                        item.remove_style_class_name('vibe-monitor-account');
                        item.menu.actor.remove_style_class_name('vibe-monitor-details');
                    }
                    item.label.show();
                }
            };
            const render = () => {
                restore();
                const progress = parseProgress(item.label.text);
                if (!progress)
                    return;
                row = quotaRow(progress);
                // Reuse the submenu's blank expanding bin so that the bar
                // columns line up even when account names differ in length.
                const spacer = top && item.get_children().find(child =>
                    child instanceof St.Bin && !child.child &&
                    child.has_style_class_name('popup-menu-item-expander'));
                if (spacer)
                    spacer.child = row;
                else
                    item.insert_child_above(row, item.label);
                if (top) {
                    item.add_style_class_name('vibe-monitor-account');
                    item.menu.actor.add_style_class_name('vibe-monitor-details');
                }
                item.label.hide();
            };
            item.label.connectObject('notify::text', render, this);
            item.connectObject('destroy', () => this._watches.delete(item), this);
            this._watches.set(item, () => {
                item.label.disconnectObject(this);
                item.disconnectObject(this);
                restore();
            });
            render();
        };
        box.connectObject('child-added', (_box, item) => watchItem(item),
            'destroy', () => this._watches.delete(box), this);
        this._watches.set(box, () => box.disconnectObject(this));
        box.get_children().forEach(watchItem);
    }

    disable() {
        for (const box of [Main.panel._leftBox, Main.panel._centerBox, Main.panel._rightBox])
            box.disconnectObject(this);
        if (this._pending)
            GLib.Source.remove(this._pending);
        for (const cleanup of this._watches.values())
            cleanup();
        this._watches.clear();
    }
}
