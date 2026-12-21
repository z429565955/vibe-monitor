// AppIndicators registers the panel role before the asynchronous D-Bus
// properties arrive. Only use Ayatana's exact item path while Id is pending.
export function isVibeIndicator(role, id) {
    return role.startsWith('appindicator-') &&
        (id === 'vibe-monitor' || (!id && role.endsWith('@/org/ayatana/NotificationItem/vibe_monitor')));
}

// Match only the complete UsageProgress.summary() formats. All other menu
// items (including warnings and multi-window summaries) keep their GTK text.
export function parseProgress(text) {
    const parts = text.split(' 预计已用 ');
    if (parts.length !== 2 || !parts[0])
        return null;

    const match = /^(—|\d+(?:\.\d+)?%) · 实际已用 (\d+(?:\.\d+)?)% · (余|剩余) (\d+(?:\.\d+)?)%(?: · 周余 (未知|额度未知|\d+(?:\.\d+)?%))?$/u.exec(parts[1]);
    if (!match)
        return null;
    const [, estimate, actual, kind, left, week] = match;
    const expected = estimate === '—' ? null : parseFloat(estimate);
    const used = Number(actual);
    const remaining = Number(left);
    if (expected > 100 || used > 100 || remaining > 100 ||
        Math.abs(used + remaining - 100) > 0.001 || parseFloat(week) > 100)
        return null;

    const detail = kind === '剩余';
    const prefix = parts[0];
    if (detail) {
        if (!prefix.endsWith(' ·') || week)
            return null;
        return {title: prefix.slice(0, -2), period: '', expected, used, remaining};
    }
    const split = prefix.lastIndexOf(' · ');
    if (split <= 0 || prefix.includes(' / '))
        return null;
    return {
        title: prefix.slice(0, split),
        period: prefix.slice(split + 3),
        expected, used, remaining, week,
    };
}
