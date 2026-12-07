"""Pure HTML-escaped CSS + Animated Inline SVG Starter Widgets (zero <script>)."""

from __future__ import annotations

import html
import re
from typing import Any

STRICT_WIDGET_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
    "connect-src 'none'; form-action 'none'; frame-src 'none';"
)

_FORBIDDEN_WIDGET_RE = re.compile(
    r"<\s*(?:script|iframe|object|embed|meta|base|link|form|applet)\b|"
    r"\bon[a-z]{2,20}\s*=|"
    r"(?:javascript|vbscript)\s*:|"
    r"data\s*:\s*text/html|"
    r"(?:https?:)?//|"
    r"\burl\s*\(|"
    r"\bexpression\s*\(|"
    r"\b(?:sendBeacon|EventSource|XMLHttpRequest|WebSocket|window\.parent|window\.top|document\.cookie|localStorage)\b",
    re.IGNORECASE,
)

_BASE_STYLE = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body { margin: 0; padding: 14px; font-family: system-ui, -apple-system, 'Segoe UI', sans-serif;
  background: #10141c; color: #e8edf5; font-size: 13px; line-height: 1.45; }
.w-card { background: #161c28; border: 1px solid #283244; border-radius: 12px; padding: 14px 16px; }
.w-head { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; margin-bottom: 10px; }
.w-title { font-weight: 600; font-size: 14px; color: #f4f7fb; margin: 0; }
.w-sub { font-size: 11px; color: #8c9bb3; }
table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
th, td { text-align: left; padding: 7px 9px; border-bottom: 1px solid #242e40; }
th { color: #9ab0d0; font-weight: 600; font-size: 11px; text-transform: uppercase; letter-spacing: .04em; }
.w-badge { display: inline-block; padding: 2px 7px; border-radius: 999px; font-size: 11px; background: #1e2a3d; color: #7cc4ff; }
.w-badge--done { background: #163326; color: #6ee7b7; }
.w-badge--warn { background: #3b2618; color: #fbbf24; }
.w-step { display: flex; align-items: center; gap: 10px; padding: 7px 0; border-bottom: 1px solid #222c3c; }
.w-num { width: 22px; height: 22px; border-radius: 999px; background: #23324a; color: #8ec8ff;
  display: inline-flex; align-items: center; justify-content: center; font-size: 11px; font-weight: 700; flex-shrink: 0; }
.w-diff { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
pre { margin: 0; padding: 10px; border-radius: 8px; background: #0d1118; border: 1px solid #232d3f;
  font-family: ui-monospace, Consolas, monospace; font-size: 12px; white-space: pre-wrap; word-break: break-word; }
.w-diff-old { border-color: #5c262d; color: #fca5a5; }
.w-diff-new { border-color: #1f513c; color: #86efac; }
@keyframes wPulse { 0%, 100% { transform: scale(1); opacity: .75; } 50% { transform: scale(1.12); opacity: 1; } }
@keyframes wOrbit { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
.w-pulse { transform-box: fill-box; transform-origin: center; animation: wPulse 2.4s ease-in-out infinite; }
.w-orbit { transform-box: fill-box; transform-origin: center; animation: wOrbit 9s linear infinite; }
"""


def _esc(val: Any, limit: int = 400) -> str:
    return html.escape(str(val if val is not None else "")[:limit], quote=True)


def validate_widget_html(body_html: str, *, decode_entities: bool = True) -> tuple[bool, str]:
    """Fail-closed static safety check on widget HTML templates/bodies."""
    raw = str(body_html or "")
    if not raw.strip():
        return False, "Widget HTML is empty."
    if len(raw) > 48_000:
        return False, "Widget HTML exceeds 48 KB size cap."
    candidates = (raw, html.unescape(html.unescape(raw))) if decode_entities else (raw,)
    for candidate in candidates:
        m = _FORBIDDEN_WIDGET_RE.search(candidate)
        if m:
            return False, f"Forbidden widget construct rejected: {m.group(0)[:40]}"
    return True, ""


def _wrap_document(body_html: str, title: str) -> str:
    return (
        "<!doctype html><html><head><meta charset=\"utf-8\">"
        f"<meta http-equiv=\"Content-Security-Policy\" content=\"{STRICT_WIDGET_CSP}\">"
        f"<title>{_esc(title, 120)}</title>"
        f"<style>{_BASE_STYLE}</style></head><body>{body_html}</body></html>"
    )


def _render_diagram(data: dict[str, Any]) -> str:
    title = _esc(data.get("title") or "Flow Diagram", 120)
    nodes = [str(n) for n in (data.get("nodes") or ["Input", "Process", "Output"])][:8]
    w = max(360, len(nodes) * 140)
    parts = [f'<svg viewBox="0 0 {w} 110" width="100%" height="110" role="img" aria-label="{title}">']
    for i, label in enumerate(nodes):
        x = 16 + i * 136
        parts.append(
            f'<rect x="{x}" y="30" width="110" height="46" rx="10" fill="#1d283a" stroke="#5da8ff" stroke-width="1.5"/>'
            f'<text x="{x + 55}" y="58" fill="#eef4ff" font-size="12" text-anchor="middle">{_esc(label, 18)}</text>'
        )
        if i + 1 < len(nodes):
            ax = x + 112
            parts.append(
                f'<line x1="{ax}" y1="53" x2="{ax + 20}" y2="53" stroke="#7cc4ff" stroke-width="2"/>'
                f'<polygon points="{ax + 22},53 {ax + 16},48 {ax + 16},58" fill="#7cc4ff"/>'
            )
    parts.append("</svg>")
    return f'<div class="w-card"><div class="w-head"><h3 class="w-title">{title}</h3><span class="w-badge">diagram</span></div>{"".join(parts)}</div>'


def _render_compare_table(data: dict[str, Any]) -> str:
    title = _esc(data.get("title") or "Comparison", 120)
    cols = [str(c) for c in (data.get("columns") or ["Option", "Pros", "Trade-off"])][:6]
    rows = data.get("rows") or [["Option A", "Fast", "Basic"], ["Option B", "Complete", "Higher cost"]]
    ths = "".join(f"<th>{_esc(c, 60)}</th>" for c in cols)
    trs = []
    for row in rows[:12]:
        cells = row if isinstance(row, (list, tuple)) else [row]
        tds = "".join(f"<td>{_esc(cell, 160)}</td>" for cell in cells[:len(cols)])
        trs.append(f"<tr>{tds}</tr>")
    return (
        f'<div class="w-card"><div class="w-head"><h3 class="w-title">{title}</h3>'
        f'<span class="w-badge">compare</span></div>'
        f"<table><thead><tr>{ths}</tr></thead><tbody>{''.join(trs)}</tbody></table></div>"
    )


def _render_chart(data: dict[str, Any]) -> str:
    title = _esc(data.get("title") or "Metrics Chart", 120)
    raw_bars = data.get("bars") or [{"label": "A", "value": 75}, {"label": "B", "value": 92}]
    bars: list[tuple[str, float]] = []
    for b in raw_bars[:10]:
        if isinstance(b, dict):
            try:
                val = float(b.get("value") or 0)
            except (TypeError, ValueError):
                val = 0.0
            bars.append((str(b.get("label") or ""), max(0.0, val)))
    peak = max((v for _, v in bars), default=1.0) or 1.0
    h = max(90, len(bars) * 32 + 16)
    svg = [f'<svg viewBox="0 0 420 {h}" width="100%" height="{h}" role="img" aria-label="{title}">']
    for i, (lbl, val) in enumerate(bars):
        y = 10 + i * 30
        bw = max(6, int((val / peak) * 230))
        svg.append(
            f'<text x="4" y="{y + 15}" fill="#b7c6dd" font-size="12">{_esc(lbl, 16)}</text>'
            f'<rect x="120" y="{y + 2}" width="{bw}" height="18" rx="5" fill="#5da8ff"/>'
            f'<text x="{128 + bw}" y="{y + 15}" fill="#eef4ff" font-size="11">{_esc(round(val, 1), 16)}</text>'
        )
    svg.append("</svg>")
    return f'<div class="w-card"><div class="w-head"><h3 class="w-title">{title}</h3><span class="w-badge">chart</span></div>{"".join(svg)}</div>'


def _render_step_guide(data: dict[str, Any]) -> str:
    title = _esc(data.get("title") or "Step Guide", 120)
    steps = data.get("steps") or [{"title": "Inspect", "status": "done"}, {"title": "Verify", "status": "pending"}]
    rows = []
    for i, st in enumerate(steps[:12], start=1):
        if isinstance(st, dict):
            txt = _esc(st.get("title") or st.get("text") or f"Step {i}", 180)
            status = str(st.get("status") or "pending").lower()
        else:
            txt = _esc(st, 180)
            status = "pending"
        cls = "w-badge--done" if status == "done" else ("w-badge--warn" if status in ("warn", "blocked") else "")
        rows.append(
            f'<div class="w-step"><span class="w-num">{i}</span>'
            f'<span style="flex:1">{txt}</span><span class="w-badge {cls}">{_esc(status, 24)}</span></div>'
        )
    return f'<div class="w-card"><div class="w-head"><h3 class="w-title">{title}</h3><span class="w-badge">steps</span></div>{"".join(rows)}</div>'


def _render_code_diff(data: dict[str, Any]) -> str:
    title = _esc(data.get("title") or "Code Diff", 120)
    before = _esc(data.get("before") or "", 2000)
    after = _esc(data.get("after") or "", 2000)
    return (
        f'<div class="w-card"><div class="w-head"><h3 class="w-title">{title}</h3>'
        f'<span class="w-badge">diff</span></div>'
        f'<div class="w-diff"><pre class="w-diff-old">- {before}</pre>'
        f'<pre class="w-diff-new">+ {after}</pre></div></div>'
    )


def _render_animated_scene(data: dict[str, Any]) -> str:
    title = _esc(data.get("title") or "Visual Scene", 120)
    subtitle = _esc(data.get("subtitle") or "Interactive concept", 180)
    svg = (
        f'<svg viewBox="0 0 360 150" width="100%" height="150" role="img" aria-label="{title}">'
        '<circle cx="180" cy="75" r="52" fill="none" stroke="#2c3e5e" stroke-width="1.5" stroke-dasharray="4 4"/>'
        '<g class="w-orbit"><circle cx="232" cy="75" r="6" fill="#7cc4ff"/></g>'
        '<circle class="w-pulse" cx="180" cy="75" r="24" fill="#3b82f6" fill-opacity="0.35" stroke="#60a5fa" stroke-width="2"/>'
        f'<text x="180" y="140" fill="#9fb2ce" font-size="11" text-anchor="middle">{subtitle}</text>'
        "</svg>"
    )
    return f'<div class="w-card"><div class="w-head"><h3 class="w-title">{title}</h3><span class="w-badge">scene</span></div>{svg}</div>'


BUILTIN_WIDGET_RENDERERS = {
    "diagram": _render_diagram,
    "compare_table": _render_compare_table,
    "chart": _render_chart,
    "step_guide": _render_step_guide,
    "code_diff": _render_code_diff,
    "animated_scene": _render_animated_scene,
}


def render_widget(item: dict[str, Any], data: dict[str, Any] | None = None) -> dict[str, Any]:
    """Render a Forge widget into CSP-hardened pure HTML+SVG (zero <script>)."""
    wid = str(item.get("id") or "widget").strip()
    payload = dict(data or item.get("smoke_input") or {})
    title = str(payload.get("title") or item.get("name") or wid)
    spec = item.get("spec") if isinstance(item.get("spec"), dict) else {}
    renderer_name = str(spec.get("renderer") or wid).strip()

    if renderer_name in BUILTIN_WIDGET_RENDERERS:
        # Built-in renderers use static trusted markup and strictly HTML-escape all user values.
        body = BUILTIN_WIDGET_RENDERERS[renderer_name](payload)
    else:
        template = str(spec.get("template_html") or "")
        if not template.strip():
            return {"ok": False, "error": f"Widget '{wid}' has no renderer or template_html."}
        if re.search(r"<\s*/?\s*\{\{|\bon[a-z]*\{\{", template, re.IGNORECASE):
            return {"ok": False, "error": "Placeholders inside HTML tag or event-attribute names are forbidden."}
        tpl_ok, tpl_reason = validate_widget_html(template, decode_entities=True)
        if not tpl_ok:
            return {"ok": False, "error": tpl_reason}
        body = template
        for k, v in payload.items():
            body = body.replace(f"{{{{{k}}}}}", _esc(v, 500))
        post_ok, post_reason = validate_widget_html(body, decode_entities=False)
        if not post_ok:
            return {"ok": False, "error": post_reason}

    doc = _wrap_document(body, title)
    return {
        "ok": True,
        "status": "rendered",
        "widget_id": wid,
        "title": title,
        "summary": f"Rendered {wid} widget: {title}",
        "html": doc,
        "data": payload,
    }
