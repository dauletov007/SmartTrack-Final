"""Lightweight server-rendered SVG charts (no JavaScript library, works offline, values are real data).

bar_chart  — one bar per label, 0–100 scale, "N/A" for missing values.
line_chart — one or more series over ordered points (e.g. assessment results over time).
Each chart also carries an accessible <title>/<desc> and a data-values attribute used by tests.
"""
from html import escape

from i18n import gettext
from markupsafe import Markup

from performance import dec, fmt_pct

INK, MUTED, GRID = '#20231F', '#737870', '#ECEEE8'
BAR, BAR_LOW = '#A9C95A', '#C76A55'
LINE_COLORS = ('#6C8526', '#9AA3B5')


def _short(text, n):
    text = str(text)
    return text if len(text) <= n else text[:n - 1] + '…'


def bar_chart(items, title='', threshold=None, unit='%', height=230):
    """items: list of (label, value_or_None). threshold: values below it are drawn in the warning colour."""
    if not items:
        return Markup('')
    n = len(items)
    left, right, top, bottom = 40, 12, 14, 46
    slot = max(44, min(96, 640 // max(n, 1)))
    width = left + right + slot * n
    plot_h = height - top - bottom
    y = lambda v: top + plot_h - float(v) / 100 * plot_h
    parts = ['<svg class="chart" viewBox="0 0 %d %d" role="img" data-values="%s" '
             'preserveAspectRatio="xMinYMin meet" style="max-width:%dpx">'
             % (width, height, escape(';'.join('%s=%s' % (l, fmt_pct(v)) for l, v in items)), width)]
    parts.append('<title>%s</title><desc>%s</desc>' % (escape(title), escape(', '.join('%s: %s' % (l, fmt_pct(v)) for l, v in items))))
    for tick in (0, 25, 50, 75, 100):
        ty = y(tick)
        parts.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" stroke="%s"/>' % (left, width - right, ty, ty, GRID))
        parts.append('<text x="%d" y="%.1f" font-size="10" fill="%s" text-anchor="end">%d%s</text>' % (left - 6, ty + 3, MUTED, tick, unit))
    if threshold is not None:
        ty = y(threshold)
        parts.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" stroke="%s" stroke-dasharray="4 3"/>' % (left, width - right, ty, ty, BAR_LOW))
    for i, (label, value) in enumerate(items):
        x = left + i * slot + slot * 0.22
        w = slot * 0.56
        cx = left + i * slot + slot / 2
        v = dec(value)
        if v is None:
            parts.append('<text x="%.1f" y="%.1f" font-size="11" fill="%s" text-anchor="middle">%s</text>' % (cx, top + plot_h - 6, MUTED, escape(gettext('N/A'))))
        else:
            vv = max(0.0, min(100.0, float(v)))
            color = BAR_LOW if threshold is not None and v < dec(threshold) else BAR
            parts.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="3" fill="%s"><title>%s: %s</title></rect>'
                         % (x, y(vv), w, max(top + plot_h - y(vv), 0.5), color, escape(str(label)), fmt_pct(v)))
            parts.append('<text x="%.1f" y="%.1f" font-size="11" font-weight="600" fill="%s" text-anchor="middle">%s</text>'
                         % (cx, y(vv) - 5, INK, fmt_pct(v)))
        parts.append('<text x="%.1f" y="%d" font-size="11" fill="%s" text-anchor="middle">%s</text>'
                     % (cx, height - bottom + 16, MUTED, escape(_short(label, max(6, int(slot / 6.5))))))
    parts.append('</svg>')
    return Markup(''.join(parts))


def line_chart(labels, series, title='', height=230):
    """labels: x labels in order; series: list of (name, [value_or_None per label])."""
    if not labels:
        return Markup('')
    n = len(labels)
    left, right, top, bottom = 40, 16, 14, 46
    step = max(36, min(110, 640 // max(n, 1)))
    width = left + right + step * max(n - 1, 1)
    plot_h = height - top - bottom
    y = lambda v: top + plot_h - float(v) / 100 * plot_h
    x = lambda i: left + (i * step if n > 1 else step / 2)
    first = series[0][1] if series else []
    parts = ['<svg class="chart" viewBox="0 0 %d %d" role="img" data-values="%s" '
             'preserveAspectRatio="xMinYMin meet" style="max-width:%dpx">'
             % (width, height, escape(';'.join(fmt_pct(v) for v in first)), width)]
    parts.append('<title>%s</title><desc>%s</desc>' % (escape(title), escape(', '.join('%s: %s' % (l, fmt_pct(v)) for l, v in zip(labels, first)))))
    for tick in (0, 25, 50, 75, 100):
        ty = y(tick)
        parts.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" stroke="%s"/>' % (left, width - right, ty, ty, GRID))
        parts.append('<text x="%d" y="%.1f" font-size="10" fill="%s" text-anchor="end">%d%%</text>' % (left - 6, ty + 3, MUTED, tick))
    for si, (name, values) in enumerate(series):
        color = LINE_COLORS[si % len(LINE_COLORS)]
        pts = [(x(i), y(max(0, min(100, float(v))))) for i, v in enumerate(values) if v is not None]
        if len(pts) > 1:
            parts.append('<polyline fill="none" stroke="%s" stroke-width="2" %s points="%s"/>'
                         % (color, 'stroke-dasharray="5 4"' if si else '', ' '.join('%.1f,%.1f' % p for p in pts)))
        if si == 0:
            for i, v in enumerate(values):
                if v is not None:
                    parts.append('<circle cx="%.1f" cy="%.1f" r="3.5" fill="%s"><title>%s: %s</title></circle>'
                                 % (x(i), y(max(0, min(100, float(v)))), color, escape(str(labels[i])), fmt_pct(v)))
    for i, label in enumerate(labels):
        if n <= 12 or i % max(1, n // 12) == 0:
            parts.append('<text x="%.1f" y="%d" font-size="10.5" fill="%s" text-anchor="middle">%s</text>'
                         % (x(i), height - bottom + 16, MUTED, escape(_short(label, max(6, int(step / 6.5))))))
    legend_x = left
    for si, (name, _) in enumerate(series):
        color = LINE_COLORS[si % len(LINE_COLORS)]
        parts.append('<line x1="%d" x2="%d" y1="%d" y2="%d" stroke="%s" stroke-width="2" %s/>'
                     % (legend_x, legend_x + 16, height - 10, height - 10, color, 'stroke-dasharray="5 4"' if si else ''))
        parts.append('<text x="%d" y="%d" font-size="11" fill="%s">%s</text>' % (legend_x + 21, height - 6, INK, escape(name)))
        legend_x += 30 + 7 * len(name)
    parts.append('</svg>')
    return Markup(''.join(parts))
