#!/usr/bin/env python3
"""Render a simulate.py result.json as a static, self-contained HTML report (stdlib only).

Usage:
  python report.py --result result.json --out report.html

Sections: verdict, headline numbers, process profile, cost and latency histograms, cost-vs-latency
scatter, path frequency map, tornado chart (sensitivity), what-if scenarios, recommendations,
assumptions. Charts are inline SVG; there is no script and no external asset.
"""
import argparse
import json
import sys
from html import escape

COLORS = {"GO": "#1a7f37", "CONDITIONAL_GO": "#9a6700", "NO_GO": "#cf222e"}
ACCENT, MUTED = "#3b82d4", "#57606a"
OUTCOME_COLORS = ["#3b82d4", "#7c5cd8", "#cf222e", "#1a7f37", "#9a6700", "#57606a"]

CSS = """
body{font:14px/1.6 -apple-system,"Segoe UI",system-ui,sans-serif;color:#1f2328;background:#fff;margin:0}
main{max-width:900px;margin:0 auto;padding:24px 20px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px;border-bottom:1px solid #e5e7eb;padding-bottom:4px}
.muted{color:#57606a}.badge{display:inline-block;padding:2px 10px;border-radius:12px;color:#fff;font-weight:600}
table{border-collapse:collapse;width:100%;margin:6px 0;font-size:13px}
th,td{border:1px solid #e5e7eb;padding:4px 8px;text-align:left;vertical-align:top}th{background:#f7f8fa}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.card{background:#f7f8fa;border:1px solid #e5e7eb;padding:8px 10px}.card b{display:block;font-size:18px}
.fail{color:#cf222e;font-weight:600}.warn{color:#9a6700;font-weight:600}.pass{color:#1a7f37}
svg text{font:11px -apple-system,"Segoe UI",system-ui,sans-serif;fill:#57606a}
footer{margin-top:32px;padding-top:8px;border-top:1px solid #e5e7eb;text-align:center;font-size:12px;color:#57606a}
"""


def money(x):
    return f"${x:,.2f}" if x >= 0.1 else f"${x:.4f}"


def secs(x):
    return f"{x:,.0f} s" if x < 600 else f"{x / 60:,.1f} min"


def pctf(x, d=1):
    return "n/a" if x is None else f"{x * 100:.{d}f}%"


def table(headers, rows, num_from=1):
    h = "".join(f'<th class="{"n" if i >= num_from else ""}">{escape(str(c))}</th>' for i, c in enumerate(headers))
    body = "".join(
        "<tr>" + "".join(
            f'<td class="{"n" if i >= num_from else ""}">{c if isinstance(c, Raw) else escape(str(c))}</td>'
            for i, c in enumerate(r)) + "</tr>"
        for r in rows)
    return f"<table><tr>{h}</tr>{body}</table>"


class Raw(str):
    """Pre-escaped HTML fragment."""


def histogram_svg(h, title, fmt, w=420, hh=180):
    counts = h["counts"]
    top = max(counts) or 1
    pad_l, pad_b, pad_t = 8, 28, 18
    bw = (w - pad_l - 8) / len(counts)
    bars = []
    for i, c in enumerate(counts):
        bh = (hh - pad_b - pad_t) * c / top
        bars.append(f'<rect x="{pad_l + i * bw:.1f}" y="{hh - pad_b - bh:.1f}" width="{bw - 1:.1f}" '
                    f'height="{bh:.1f}" fill="{ACCENT}"/>')
    span = (h["hi"] - h["lo"]) or 1.0
    marks = []
    for key, color in (("p50", "#1a7f37"), ("p95", "#9a6700"), ("p99", "#cf222e")):
        x = pad_l + (min(h[key], h["hi"]) - h["lo"]) / span * (w - pad_l - 8)
        marks.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{pad_t}" y2="{hh - pad_b}" stroke="{color}" '
                     f'stroke-dasharray="3 2"/><text x="{x + 2:.1f}" y="{pad_t + 9 + 10 * ("p50", "p95", "p99").index(key)}" '
                     f'style="fill:{color}">{key.upper()} {fmt(h[key])}</text>')
    axis = (f'<text x="{pad_l}" y="{hh - 10}">{fmt(h["lo"])}</text>'
            f'<text x="{w - 8}" y="{hh - 10}" text-anchor="end">{fmt(h["hi"])} (P99)</text>')
    note = f'<text x="{w / 2}" y="{hh - 1}" text-anchor="middle">{h["above_p99"]} runs above P99 not shown</text>'
    return (f'<svg viewBox="0 0 {w} {hh}" width="{w}" role="img" aria-label="{escape(title)}">'
            f'<text x="{pad_l}" y="11" style="fill:#1f2328;font-weight:600">{escape(title)}</text>'
            + "".join(bars) + "".join(marks) + axis + note + "</svg>")


def scatter_svg(points, res, w=860, h=300):
    pad_l, pad_b, pad_t, pad_r = 52, 34, 14, 120
    xs = [p["latency_s"] for p in points]
    ys = [p["cost"] for p in points]
    xmax, ymax = max(xs) or 1.0, max(ys) or 1.0
    outcomes = sorted({p["outcome"] for p in points})
    color = {o: OUTCOME_COLORS[i % len(OUTCOME_COLORS)] for i, o in enumerate(outcomes)}
    pw, ph = w - pad_l - pad_r, h - pad_t - pad_b
    dots = "".join(
        f'<circle cx="{pad_l + p["latency_s"] / xmax * pw:.1f}" cy="{pad_t + ph - p["cost"] / ymax * ph:.1f}" '
        f'r="2.2" fill="{color[p["outcome"]]}" fill-opacity="0.6"/>' for p in points)
    lines = ""
    sla = res["limits"].get("sla_seconds")
    budget = res["limits"].get("budget_per_run")
    if sla and sla <= xmax:
        x = pad_l + sla / xmax * pw
        lines += (f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{pad_t}" y2="{pad_t + ph}" stroke="#cf222e" stroke-dasharray="4 3"/>'
                  f'<text x="{x + 3:.1f}" y="{pad_t + 10}" style="fill:#cf222e">SLA {secs(sla)}</text>')
    if budget and budget <= ymax:
        y = pad_t + ph - budget / ymax * ph
        lines += (f'<line x1="{pad_l}" x2="{pad_l + pw}" y1="{y:.1f}" y2="{y:.1f}" stroke="#cf222e" stroke-dasharray="4 3"/>'
                  f'<text x="{pad_l + 3}" y="{y - 3:.1f}" style="fill:#cf222e">budget {money(budget)}</text>')
    legend = "".join(
        f'<circle cx="{w - pad_r + 14}" cy="{pad_t + 10 + 16 * i}" r="4" fill="{color[o]}"/>'
        f'<text x="{w - pad_r + 24}" y="{pad_t + 14 + 16 * i}">{escape(o)}</text>' for i, o in enumerate(outcomes))
    axes = (f'<line x1="{pad_l}" x2="{pad_l}" y1="{pad_t}" y2="{pad_t + ph}" stroke="#e5e7eb"/>'
            f'<line x1="{pad_l}" x2="{pad_l + pw}" y1="{pad_t + ph}" y2="{pad_t + ph}" stroke="#e5e7eb"/>'
            f'<text x="{pad_l}" y="{h - 16}">0</text>'
            f'<text x="{pad_l + pw}" y="{h - 16}" text-anchor="end">{secs(xmax)}</text>'
            f'<text x="{pad_l + pw / 2}" y="{h - 3}" text-anchor="middle">end-to-end latency</text>'
            f'<text x="{pad_l - 4}" y="{pad_t + 8}" text-anchor="end">{money(ymax)}</text>'
            f'<text x="{pad_l - 4}" y="{pad_t + ph}" text-anchor="end">0</text>'
            f'<text x="12" y="{pad_t + ph / 2}" transform="rotate(-90 12 {pad_t + ph / 2})" text-anchor="middle">cost per case</text>')
    return f'<svg viewBox="0 0 {w} {h}" width="{w}" role="img" aria-label="Cost vs latency">{axes}{dots}{lines}{legend}</svg>'


def tornado_svg(rows, w=860, top=12):
    rows = rows[:top]
    if not rows:
        return ""
    label_w, bar_w, rh = 330, 480, 20
    vmax = max(max(abs(r["mean_cost_pct"]), abs(r["p95_latency_pct"])) for r in rows) or 1.0
    mid = label_w + bar_w / 2
    out = []
    for i, r in enumerate(rows):
        y = 26 + i * rh
        out.append(f'<text x="{label_w - 6}" y="{y + 11}" text-anchor="end">{escape(r["change"])}</text>')
        for key, color, off in (("mean_cost_pct", ACCENT, 0), ("p95_latency_pct", "#7c5cd8", 8)):
            v = r[key]
            bw = abs(v) / vmax * (bar_w / 2)
            x = mid if v >= 0 else mid - bw
            out.append(f'<rect x="{x:.1f}" y="{y + off - 2}" width="{max(bw, 0.5):.1f}" height="7" fill="{color}"/>')
    hh = 30 + len(rows) * rh
    legend = (f'<rect x="{label_w}" y="4" width="10" height="7" fill="{ACCENT}"/><text x="{label_w + 14}" y="11">mean cost %</text>'
              f'<rect x="{label_w + 100}" y="4" width="10" height="7" fill="#7c5cd8"/><text x="{label_w + 114}" y="11">P95 latency %</text>')
    axis = f'<line x1="{mid}" x2="{mid}" y1="20" y2="{hh - 4}" stroke="#e5e7eb"/>'
    return f'<svg viewBox="0 0 {w} {hh}" width="{w}" role="img" aria-label="Sensitivity tornado">{legend}{axis}{"".join(out)}</svg>'


def render(res):
    v = res["verdict"]
    color = COLORS.get(v["status"], MUTED)
    lat, cost = res["latency_s"], res["cost"]
    proj = res.get("projection") or {}
    month = proj.get("month")
    sec = []

    badge = f'<span class="badge" style="background:{color}">{v["status"].replace("_", " ")}</span>'
    prov = (f' <span class="muted">Provisional: inputs are {escape(str(v["input_confidence"]))}, not measured.</span>'
            if v["provisional"] else "")
    reasons = "".join(f"<li>{escape(r)}</li>" for r in v["reasons"]) or "<li>All checks pass.</li>"
    sec.append(f"<h2>Go-live readiness</h2><p>{badge}{prov}</p><ul>{reasons}</ul>")

    cards = [
        ("Cost per case (mean)", money(cost["mean"])), ("Cost P95 / P99", f'{money(cost["p95"])} / {money(cost["p99"])}'),
        ("Latency P50 / P95", f'{secs(lat["p50"])} / {secs(lat["p95"])}'), ("Latency P99", secs(lat["p99"])),
        ("SLA breach", pctf(res["sla_breach_probability"])), ("Budget breach", pctf(res["budget_breach_probability"])),
        ("Defect probability", pctf(res["quality"]["defect_probability"])),
        ("Month cost P50-P95", f'{money(month["cost"]["p50"])} - {money(month["cost"]["p95"])}' if month else "n/a"),
    ]
    sec.append("<h2>Headline numbers</h2><div class=\"grid\">" +
               "".join(f'<div class="card">{escape(k)}<b>{escape(x)}</b></div>' for k, x in cards) + "</div>")
    ratio = cost["p99"] / cost["p50"] if cost["p50"] else None
    if ratio and ratio > 3:
        sec.append(f'<p class="muted">The P99 case costs {ratio:.0f}x the median case ({money(cost["p99"])} vs '
                   f'{money(cost["p50"])}); budget on the tail, not the average.</p>')

    prof = res.get("process_profile")
    if prof:
        rows = [(s["id"], s["type"], s["nature"], s.get("model") or s.get("platform") or "", s["parameters"])
                for s in prof["steps"]]
        counts = ", ".join(f"{k}: {n}" for k, n in sorted(prof["counts"].items()))
        sec.append(f"<h2>Process profile</h2><p class=\"muted\">Steps by nature - {escape(counts)}</p>" +
                   table(["Step", "Type", "Nature", "Model / platform", "Parameters"], rows, num_from=99))

    ch = res.get("charts")
    if ch:
        sec.append("<h2>Distributions</h2>" + histogram_svg(ch["histograms"]["cost"], "Cost per case", money) +
                   histogram_svg(ch["histograms"]["latency_s"], "End-to-end latency", secs))
        sec.append("<h2>Cost vs latency</h2>" + scatter_svg(ch["scatter"], res))

    p = res["paths"]
    sec.append(f"<h2>Path frequency map</h2><p class=\"muted\">{p['distinct_paths']} distinct paths; "
               f"the top {len(p['top_paths'])} cover {pctf(p['top_paths_cover'])} of runs.</p>" +
               table(["Path", "Share", "Runs"],
                     [(Raw(escape(x["path"]).replace("&gt;", "&rarr;")), pctf(x["share"]), x["runs"])
                      for x in p["top_paths"]], num_from=1))
    sec.append("<h3>Outcomes</h3>" + table(["Outcome", "Share"], [(k, pctf(x)) for k, x in sorted(res["outcomes"].items(), key=lambda kv: -kv[1])]))

    br = res["cost_breakdown"]
    sec.append("<h2>Cost and latency drivers</h2>" + table(
        ["Step", "Kind", "Mean cost", "Cost share", "Mean latency", "Latency share", "Cost variance share"],
        [(d["node"], d["kind"], money(d["mean_cost"]), pctf(d["share"], 0),
          secs(next((x["mean_latency_s"] for x in res["drivers"]["latency"] if x["node"] == d["node"]), 0)),
          pctf(next((x["share"] for x in res["drivers"]["latency"] if x["node"] == d["node"]), 0), 0),
          pctf(next((x["share"] for x in res["drivers"]["cost_variance"] if x["node"] == d["node"]), 0), 0))
         for d in res["drivers"]["cost"]], num_from=2) +
        f'<p class="muted">Cost split: tokens {pctf(br["shares"]["token"], 0)}, execution time {pctf(br["shares"]["execution"], 0)}, '
        f'tool/API {pctf(br["shares"]["tool_api"], 0)}, human/system tasks {pctf(br["shares"]["task"], 0)}.</p>')

    if res.get("sensitivity"):
        sec.append("<h2>Sensitivity (tornado)</h2>" + tornado_svg(res["sensitivity"]["ranked"]) +
                   f'<p class="muted">{escape(res["sensitivity"]["note"])}</p>')

    if res.get("scenarios"):
        sc = res["scenarios"]
        rows = []
        for e in sc["results"]:
            m, d = e["metrics"], e["deltas_vs_baseline"]
            rows.append((e["name"], money(m["mean_cost"]), money(m["p95_cost"]), secs(m["p95_latency_s"]),
                         pctf(m["sla_breach_probability"]), pctf(m["defect_probability"]),
                         "" if not d else f'{d["p95_cost_pct"]:+.1f}%', m["verdict"]))
        sec.append("<h2>What-if scenarios</h2>" + table(
            ["Scenario", "Mean cost", "P95 cost", "P95 latency", "SLA breach", "Defects", "P95 cost vs base", "Verdict"], rows) +
            f'<p class="muted">Best: <b>{escape(sc["best_scenario"])}</b> ({escape(sc["ranking_rule"])}).</p>')

    if res.get("auto_what_ifs"):
        w = res["auto_what_ifs"][0]
        sec.append(f'<p>Automatic what-if, {escape(w["name"])} on {escape(", ".join(w["nodes"]))}: P95 cost {w["p95_cost_pct"]:+.1f}%, '
                   f'P95 latency {w["p95_latency_pct"]:+.1f}%, defects {w["defect_pts"]:+.1f} pts, verdict {w["verdict"]}.</p>')

    sec.append("<h2>Recommendations</h2><ol>" + "".join(
        f'<li><b>{escape(r["area"])}</b>: {escape(r["finding"])} <span class="muted">{escape(r["action"])}</span></li>'
        for r in res["recommendations"]) + "</ol>")

    inp = res["inputs"]
    cal = res.get("calibration")
    cal_txt = ""
    if cal:
        cal_txt = table(["Step", "Source", "Pilot rows", "Calibrated fields"],
                        [(k, c["source"], c["samples"], ", ".join(c["calibrated_fields"]) or "none") for k, c in cal.items()], num_from=99)
    sec.append(f"<h2>Assumptions</h2><p>{escape(inp.get('assumptions') or 'None stated.')}</p>"
               f"<p class=\"muted\">Input confidence: {escape(str(inp['input_confidence']))}. Sample records: {inp['sample_data_records']}. "
               f"Pilot rows: {inp['pilot_run_rows']}. Runs: {res['runs']:,}, seed {res['seed']}.</p>{cal_txt}")

    return (f"<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>{escape(res['workflow'])} - Pre-Flight Simulation</title>"
            f"<style>{CSS}</style></head><body><main><h1>{escape(res['workflow'])}</h1>"
            f"<div class=\"muted\">Pre-Flight Simulator: {res['runs']:,} simulated runs</div>" + "".join(sec) +
            "<footer>Made with IBM Bob</footer></main></body></html>")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--result", required=True, help="result.json written by simulate.py")
    ap.add_argument("--out", default="report.html")
    args = ap.parse_args()
    try:
        with open(args.result, encoding="utf-8") as f:
            html = render(json.load(f))
    except (OSError, KeyError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(2)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Report written to {args.out}")


if __name__ == "__main__":
    main()
