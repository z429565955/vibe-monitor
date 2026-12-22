// AppIndicators registers the panel role before the asynchronous D-Bus
// properties arrive. Only use Ayatana's exact item path while Id is pending.
export function isVibeIndicator(role, id) {
    return role.startsWith('appindicator-') &&
        (id === 'vibe-monitor' || (!id && role.endsWith('@/org/ayatana/NotificationItem/vibe_monitor')));
}

function percentages(estimate, actual, left) {
    const expected = estimate === '—' ? null : parseFloat(estimate);
    const used = Number(actual);
    const remaining = Number(left);
    if (expected > 100 || used > 100 || remaining > 100 ||
        Math.abs(used + remaining - 100) > 0.001)
        return null;
    return {expected, used, remaining};
}

function geminiWindow(line, period) {
    if (!line.startsWith(period + ' '))
        return null;
    const value = line.slice(period.length + 1);
    if (/^(额度未知|暂不可用|剩余数量 \d+(?:\.\d+)?)$/u.test(value))
        return {period, message: value};
    const match = /^预计 (—|\d+(?:\.\d+)?%) · 已用 (\d+(?:\.\d+)?)% · 余 (\d+(?:\.\d+)?)%$/u.exec(value);
    if (!match)
        return null;
    const progress = percentages(match[1], match[2], match[3]);
    return progress ? {period, ...progress} : null;
}

// Only replace complete quota labels. Warnings retain their original text.
export function parseProgress(text) {
    // Shell can still report older metadata when importing the new script
    // for the first time. Normalize the single-line labels it requested.
    const lines = text.replace(/^(.+) (预计已用 \S+ · 实际已用 \S+) · (.+)$/u, '$1 $3\n$2').split('\n');
    if (lines.length === 3 && lines[0]) {
        const short = geminiWindow(lines[1], '5h');
        const week = geminiWindow(lines[2], '每周');
        if (!short || !week || (short.message && week.message))
            return null;
        return {title: lines[0], windows: [short, week]};
    }
    if (lines.length !== 2)
        return null;

    const header = /^(.+) (余|剩余) (\d+(?:\.\d+)?)%(?: · 周余 (未知|额度未知|\d+(?:\.\d+)?%))?$/u.exec(lines[0]);
    const usage = /^预计已用 (—|\d+(?:\.\d+)?%) · 实际已用 (\d+(?:\.\d+)?)%$/u.exec(lines[1]);
    if (!header || !usage)
        return null;
    const [, prefix, kind, left, week] = header;
    const [, estimate, actual] = usage;
    const progress = percentages(estimate, actual, left);
    if (!progress || parseFloat(week) > 100)
        return null;

    if (kind === '剩余') {
        if (!prefix.endsWith(' ·') || week)
            return null;
        return {title: prefix.slice(0, -2), period: '', ...progress};
    }
    const split = prefix.lastIndexOf(' · ');
    if (split <= 0 || prefix.includes(' / '))
        return null;
    return {
        title: prefix.slice(0, split),
        period: prefix.slice(split + 3),
        ...progress, week,
    };
}
