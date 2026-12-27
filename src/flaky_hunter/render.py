"""Renderers: terminal table, Markdown, and a self-contained HTML report.

HTML uses only inline CSS/SVG (no external assets, no JavaScript), and
every interpolated value is HTML-escaped.
"""
from __future__ import annotations

import html


def fmt_s(seconds):
    if seconds is None:
        return "-"
    seconds = float(seconds)
    if seconds < 90:
        return f"{seconds:.0f}s"
    if seconds < 5400:
        return f"{seconds / 60:.1f}m"
    return f"{seconds / 3600:.1f}h"


def _headline(report):
    return (f"{report['repo'] or 'repository'}: health {report['health_score']}/100 "
            f"({report['health_grade']}) · {report['runs_analyzed']} runs · "
            f"{report['job_executions']} job executions · "
            f"{len(report['proven_flaky'])} proven flaky · "
            f"{report['total_wasted_minutes']} min wasted on re-runs")


def render_table(report, top=20):
    lines = ["Flaky Hunter — CI Time Machine", _headline(report), ""]
    if report["median_queue_s"] is not None:
        lines.append(f"Queue wait: median {fmt_s(report['median_queue_s'])}, "
                     f"p95 {fmt_s(report['p95_queue_s'])}")
        lines.append("")
    header = (f"{'score':>5}  {'verdict':<20} {'pass/fail':>9} {'flips':>5} "
              f"{'same-SHA':>8} {'median':>7} {'regr':>7}  job")
    lines.append(header)
    lines.append("-" * len(header))
    for s in report["series"][:top]:
        regr = f"{s['regression_pct']:+.0f}%" if s["regression_pct"] is not None else "-"
        lines.append(
            f"{s['flaky_score']:>5.0f}  {s['verdict']:<20} "
            f"{s['passed']}/{s['failed']:<7} {s['flips']:>5} "
            f"{s['same_sha_flaky']}/{s['same_sha_total']:<6} "
            f"{fmt_s(s['median_s']):>7} {regr:>7}  {s['workflow']} / {s['job']}")
        if s["timeline"]:
            lines.append(f"       {s['timeline']}")
    if report["regressions"]:
        lines += ["", "Duration regressions (recent vs baseline median):"]
        for r in report["regressions"]:
            cp = r["changepoint"]
            suspect = (f" — shift began near {cp['suspect_date']} "
                       f"({cp['suspect_sha']}, {cp['confidence']:.0f}% confidence)"
                       if cp else "")
            lines.append(f"  {r['workflow']} / {r['job']}: "
                         f"{fmt_s(r['baseline_median_s'])} -> {fmt_s(r['recent_median_s'])} "
                         f"({r['regression_pct']:+.0f}%){suspect}")
    if report["failure_clusters"]:
        lines += ["", "Top failure clusters:"]
        for c in report["failure_clusters"][:8]:
            lines.append(f"  {c['failures']:>3}x  {c['workflow']} / {c['job']} "
                         f"— step: {c['step']}")
    if report["failure_bursts"]:
        lines += ["", "Failure bursts (likely infrastructure, not code):"]
        for b in report["failure_bursts"]:
            lines.append(f"  {b['hour']}: {b['jobs_affected']} jobs, "
                         f"{b['failures']} failures")
    if report["quarantine_candidates"]:
        lines += ["", "Quarantine candidates (score >= 60):"]
        for q in report["quarantine_candidates"]:
            lines.append(f"  {q['workflow']} / {q['job']} "
                         f"(score {q['flaky_score']:.0f}, "
                         f"{q['wasted_minutes']} min wasted)")
    return "\n".join(lines) + "\n"


def render_markdown(report, top=20):
    lines = [f"# Flaky Hunter report — {report['repo'] or 'repository'}", "",
             f"**Health {report['health_score']}/100 ({report['health_grade']})** · "
             f"{report['runs_analyzed']} runs · {report['job_executions']} job "
             f"executions · {report['total_wasted_minutes']} min wasted on re-runs", ""]
    if report["quarantine_candidates"]:
        lines += ["## Quarantine candidates", ""]
        for q in report["quarantine_candidates"]:
            lines.append(f"- `{q['workflow']} / {q['job']}` — score "
                         f"{q['flaky_score']:.0f}, proven on {q['same_sha_flaky']} "
                         f"commit(s), {q['wasted_minutes']} min wasted")
        lines.append("")
    lines += ["## Jobs by flaky score", "",
              "| score | verdict | pass/fail | flips | same-SHA | median | regression | job |",
              "|---:|---|---:|---:|---:|---:|---:|---|"]
    for s in report["series"][:top]:
        regr = f"{s['regression_pct']:+.0f}%" if s["regression_pct"] is not None else "-"
        lines.append(
            f"| {s['flaky_score']:.0f} | {s['verdict']} | {s['passed']}/{s['failed']} "
            f"| {s['flips']} | {s['same_sha_flaky']}/{s['same_sha_total']} "
            f"| {fmt_s(s['median_s'])} | {regr} | {s['workflow']} / {s['job']} |")
    if report["regressions"]:
        lines += ["", "## Duration regressions", ""]
        for r in report["regressions"]:
            cp = r["changepoint"]
            suspect = (f" Shift began near {cp['suspect_date']} at `{cp['suspect_sha']}` "
                       f"({cp['confidence']:.0f}% confidence)." if cp else "")
            lines.append(f"- `{r['workflow']} / {r['job']}`: "
                         f"{fmt_s(r['baseline_median_s'])} → {fmt_s(r['recent_median_s'])} "
                         f"({r['regression_pct']:+.0f}%).{suspect}")
    if report["failure_clusters"]:
        lines += ["", "## Failure clusters", ""]
        for c in report["failure_clusters"][:10]:
            lines.append(f"- {c['failures']}× `{c['workflow']} / {c['job']}` "
                         f"— step `{c['step']}`")
    if report["failure_bursts"]:
        lines += ["", "## Failure bursts (likely infrastructure)", ""]
        for b in report["failure_bursts"]:
            lines.append(f"- {b['hour']}: {b['jobs_affected']} jobs, "
                         f"{b['failures']} failures")
    lines += ["", "_Generated by Flaky Hunter. Same-SHA = identical commit "
              "both passed and failed: proof of flakiness, not a guess._", ""]
    return "\n".join(lines)


def _bar(pct, color):
    width = max(0.0, min(100.0, pct))
    return (f'<svg width="120" height="10" role="img">'
            f'<rect width="120" height="10" fill="#2a2f3a" rx="3"/>'
            f'<rect width="{width * 1.2:.0f}" height="10" fill="{color}" rx="3"/></svg>')


def _timeline_svg(timeline):
    colors = {"✓": "#3fb950", "✗": "#f85149", "·": "#6e7681"}
    cells = "".join(
        f'<rect x="{i * 9}" y="0" width="7" height="14" rx="2" '
        f'fill="{colors.get(ch, "#6e7681")}"><title>{html.escape(ch)}</title></rect>'
        for i, ch in enumerate(timeline))
    return f'<svg width="{max(9, len(timeline) * 9)}" height="14">{cells}</svg>'


def render_html(report, top=30):
    esc = html.escape
    score = report["health_score"]
    score_color = "#3fb950" if score >= 75 else "#d29922" if score >= 50 else "#f85149"
    rows = []
    for s in report["series"][:top]:
        color = ("#f85149" if s["flaky_score"] >= 60 else
                 "#d29922" if s["flaky_score"] >= 35 else "#3fb950")
        regr = (f"{s['regression_pct']:+.0f}%" if s["regression_pct"] is not None else "-")
        rows.append(
            "<tr>"
            f"<td>{s['flaky_score']:.0f} {_bar(s['flaky_score'], color)}</td>"
            f"<td>{esc(s['verdict'])}</td>"
            f"<td>{s['passed']}/{s['failed']}</td>"
            f"<td>{s['flips']}</td>"
            f"<td>{s['same_sha_flaky']}/{s['same_sha_total']}</td>"
            f"<td>{fmt_s(s['median_s'])}</td><td>{regr}</td>"
            f"<td><strong>{esc(s['workflow'])}</strong> / {esc(s['job'])}<br>"
            f"{_timeline_svg(s['timeline'])}</td></tr>")
    regressions = "".join(
        f"<li><strong>{esc(r['workflow'])} / {esc(r['job'])}</strong>: "
        f"{fmt_s(r['baseline_median_s'])} → {fmt_s(r['recent_median_s'])} "
        f"({r['regression_pct']:+.0f}%)"
        + (f" — shift began near {esc(r['changepoint']['suspect_date'])} at "
           f"<code>{esc(r['changepoint']['suspect_sha'])}</code> "
           f"({r['changepoint']['confidence']:.0f}% confidence)"
           if r["changepoint"] else "") + "</li>"
        for r in report["regressions"]) or "<li>None detected.</li>"
    clusters = "".join(
        f"<li>{c['failures']}× <strong>{esc(c['workflow'])} / {esc(c['job'])}</strong>"
        f" — step <code>{esc(c['step'])}</code></li>"
        for c in report["failure_clusters"][:10]) or "<li>No failures.</li>"
    bursts = "".join(
        f"<li>{esc(b['hour'])}: {b['jobs_affected']} jobs, {b['failures']} failures</li>"
        for b in report["failure_bursts"]) or "<li>None detected.</li>"
    quarantine = "".join(
        f"<li><strong>{esc(q['workflow'])} / {esc(q['job'])}</strong> — score "
        f"{q['flaky_score']:.0f}, {q['wasted_minutes']} min wasted</li>"
        for q in report["quarantine_candidates"]) or "<li>None. 🎉</li>"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Flaky Hunter — {esc(report['repo'] or 'repository')}</title>
<style>
body{{background:#0d1117;color:#e6edf3;font-family:system-ui,sans-serif;
margin:2rem auto;max-width:1100px;padding:0 1rem}}
h1{{font-size:1.6rem}} h2{{margin-top:2rem;font-size:1.15rem}}
.score{{font-size:3rem;font-weight:800;color:{score_color}}}
.cards{{display:flex;gap:1rem;flex-wrap:wrap}}
.card{{background:#161b22;border:1px solid #30363d;border-radius:10px;
padding:1rem 1.25rem;min-width:150px}}
.card b{{display:block;font-size:1.4rem}} .card span{{color:#8b949e;font-size:.85rem}}
table{{border-collapse:collapse;width:100%;font-size:.9rem}}
th,td{{border-bottom:1px solid #30363d;padding:.5rem;text-align:left;vertical-align:top}}
th{{color:#8b949e}} code{{background:#161b22;padding:.1rem .3rem;border-radius:4px}}
footer{{color:#8b949e;margin-top:2.5rem;font-size:.85rem}}
</style></head><body>
<h1>🕰️ Flaky Hunter — CI Time Machine</h1>
<p>{esc(report['repo'] or 'repository')} · generated {esc(report['generated_at'])}</p>
<div class="cards">
<div class="card"><b class="score">{score}</b><span>health / 100 ({esc(report['health_grade'])})</span></div>
<div class="card"><b>{report['runs_analyzed']}</b><span>runs analyzed</span></div>
<div class="card"><b>{len(report['proven_flaky'])}</b><span>proven flaky jobs</span></div>
<div class="card"><b>{report['total_wasted_minutes']} min</b><span>wasted on re-runs</span></div>
<div class="card"><b>{fmt_s(report['median_queue_s'])}</b><span>median queue wait</span></div>
</div>
<h2>Quarantine candidates</h2><ul>{quarantine}</ul>
<h2>Jobs by flaky score</h2>
<table><tr><th>score</th><th>verdict</th><th>pass/fail</th><th>flips</th>
<th>same-SHA</th><th>median</th><th>regression</th><th>job · timeline (old → new)</th></tr>
{''.join(rows)}</table>
<h2>Duration regressions</h2><ul>{regressions}</ul>
<h2>Failure clusters</h2><ul>{clusters}</ul>
<h2>Failure bursts (likely infrastructure)</h2><ul>{bursts}</ul>
<footer>Same-SHA = identical commit both passed and failed: proof of
flakiness, not a guess. Generated by Flaky Hunter; no tokens or secrets
are included in this report.</footer>
</body></html>
"""
