import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import {parseProgress} from './progress.js';

function paintBar(area, {expected, used}) {
    const cr = area.get_context();
    try {
        const [width, height] = area.get_surface_size();
        if (height <= 0 || width < height)
            return;
        const r = height * 0.23;
        const y = height / 2;
        const pad = height * 0.13;
        const position = percent => pad + (width - 2 * pad) * percent / 100;
        cr.save();
        cr.arc(width - pad - r, y, r, -Math.PI / 2, Math.PI / 2);
        cr.arc(pad + r, y, r, Math.PI / 2, 1.5 * Math.PI);
        cr.closePath();
        cr.clip();
        cr.setSourceRGBA(0.56, 0.56, 0.62, 0.25);
        cr.paint();

        if (expected === null)
            cr.setSourceRGB(0.51, 0.55, 0.61);
        else
            cr.setSourceRGB(0.14, 0.60, 0.47);
        cr.rectangle(0, 0, position(used), height);
        cr.fill();
        if (expected !== null && used > expected) {
            cr.setSourceRGB(0.90, 0.41, 0.20);
            cr.rectangle(position(expected), 0, position(used) - position(expected), height);
            cr.fill();
        }
        cr.restore();

        if (expected !== null) {
            const x = position(expected);
            cr.rectangle(x - pad, 0, 2 * pad, height);
            cr.setSourceRGB(1, 1, 1);
            cr.fill();
            cr.rectangle(x - pad / 2, pad / 2, pad, height - pad);
            cr.setSourceRGB(0.15, 0.14, 0.20);
            cr.fill();
        }
    } finally {
        cr.$dispose();
    }
}

function quotaRow(data) {
    const row = new St.BoxLayout({style_class: 'vibe-monitor-quota', x_expand: true});
    const center = Clutter.ActorAlign.CENTER;
    const label = (text, style = '') => {
        const actor = new St.Label({text, style_class: style, y_align: center});
        row.add_child(actor);
        return actor;
    };
    const title = label(data.title, 'vibe-monitor-quota-name');
    title.x_expand = Boolean(data.period);
    if (data.period)
        label(data.period, 'vibe-monitor-quota-period');
    const bar = new St.DrawingArea({
        style_class: 'vibe-monitor-quota-bar', y_align: center, x_expand: !data.period,
    });
    bar.connect('repaint', area => paintBar(area, data));
    row.add_child(bar);
    label('预计 ' + (data.expected === null ? '—' : data.expected + '%'), 'vibe-monitor-quota-expected');
    const usage = label('已用 ' + data.used + '%', 'vibe-monitor-quota-usage');
    if (data.expected !== null) {
        row.connect('style-changed', () => {
            const fg = row.get_theme_node().get_foreground_color();
            const lightText = fg.red + fg.green + fg.blue > 3 * 128;
            const over = data.used > data.expected;
            const color = over ? (lightText ? '#ffae77' : '#ba450a')
                : (lightText ? '#60ddbb' : '#087356');
            usage.set_style('color: ' + color + ';');
        });
    }
    label('余 ' + data.remaining + '%', 'vibe-monitor-quota-left');
    if (data.period)
        label(data.week ? '周余 ' + data.week : '', 'vibe-monitor-quota-week');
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
            if (role.startsWith('appindicator-') && icon?._indicator?.id === 'vibe-monitor' &&
                icon.menu?.box)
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
