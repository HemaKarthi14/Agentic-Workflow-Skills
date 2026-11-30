#!/usr/bin/env python3
"""Pre-Flight Monte Carlo simulator for agentic workflow blueprints (stdlib only).

Usage:
  python simulate.py blueprint.json [--runs 10000] [--seed 42] [--out result.json]
         [--sample-data records.json|csv] [--pilot-runs pilot.json|csv]
         [--scenarios scenarios.json] [--volume-per-day N] [--sensitivity-runs 3000]

Step types: agent (LLM / tool use), rule (deterministic lookup or rule), task (human or system work),
decision (probabilistic routing), parallel (concurrent branches), start, end.

Reports P50-P99 for latency/cost/tokens, cost split (token / execution time / tool-API / task),
path frequency map, quality defects, volume projections, tail-risk flags, ranked cost/variance drivers,
sensitivity analysis, what-if scenario comparison, quantified recommendations, chart data and a
GO / CONDITIONAL_GO / NO_GO verdict. With --out the full result is written to the file and only a
short summary is printed.
"""
import argparse
import copy
import csv
import json
import math
import random
import statistics
import sys
from collections import defaultdict

MAX_STEPS = 200  # guard against loops in the graph
Z = {"p50": 0.0, "p90": 1.2816, "p95": 1.6449, "p99": 2.3263}
SCALE_FIELDS = ("input_scale", "output_scale", "latency_scale")
UNIT_RECORD = {k: 1.0 for k in SCALE_FIELDS}
DEFAULT_TARGETS = {
    "max_sla_breach_probability": 0.05,
    "max_budget_breach_probability": 0.05,
    "max_defect_probability": 0.05,
    "max_tail_ratio": 10.0,  # p99 / p50
}
VERDICT_RANK = {"GO": 0, "CONDITIONAL_GO": 1, "NO_GO": 2}
STEP_TYPES = ("start", "end", "agent", "task", "rule", "decision", "parallel")
BRANCH_TYPES = ("agent", "task", "rule")
MIN_PILOT_SAMPLES = 5  # pilot rows needed per node and field before an assumed value is replaced


# ----------------------------------------------------------------------------- helpers
def lognormal(rng, median, sigma):
    """Sample a lognormal with the given median; sigma=0 is deterministic."""
    if median <= 0:
        return 0.0
    if sigma <= 0:
        return median
    return rng.lognormvariate(math.log(median), sigma)


def pct(sorted_vals, p):
    if not sorted_vals:
        return 0.0
    k = min(len(sorted_vals) - 1, max(0, int(round(p / 100 * (len(sorted_vals) - 1)))))
    return sorted_vals[k]


def summarize(vals):
    s = sorted(vals)
    return {
        "mean": statistics.fmean(s), "p50": pct(s, 50), "p90": pct(s, 90),
        "p95": pct(s, 95), "p99": pct(s, 99), "max": s[-1],
    }


def _prob_ok(v):
    return isinstance(v, (int, float)) and 0 <= v <= 1


def _num(row, key):
    v = row.get(key)
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        raise ValueError(f"'{key}' is not a number: {v!r}")


def _bool(v):
    if isinstance(v, bool):
        return v
    if v in (None, ""):
        return None
    return str(v).strip().lower() in ("1", "true", "yes", "y", "pass", "passed", "ok", "success")


# ----------------------------------------------------------------------------- validation
def validate(bp):
    errors = []
    nodes = {n["id"]: n for n in bp.get("nodes", [])}
    if len(nodes) != len(bp.get("nodes", [])):
        errors.append("duplicate node ids")
    starts = [n for n in nodes.values() if n.get("type") == "start"]
    if len(starts) != 1:
        errors.append("exactly one node of type 'start' is required")
    if not any(n.get("type") == "end" for n in nodes.values()):
        errors.append("at least one node of type 'end' is required")
    out = defaultdict(list)
    for e in bp.get("edges", []):
        if e["from"] not in nodes or e["to"] not in nodes:
            errors.append(f"edge references unknown node: {e}")
        out[e["from"]].append(e)
    branch_ids = set()
    for nid, n in nodes.items():
        if n.get("type") != "parallel":
            continue
        branches = n.get("branches")
        if not isinstance(branches, list) or len(branches) < 2:
            errors.append(f"parallel '{nid}' needs a 'branches' list of at least 2 nodes")
            continue
        for b in branches:
            if b not in nodes or nodes[b].get("type") not in BRANCH_TYPES:
                errors.append(f"parallel '{nid}' branch '{b}' must be an existing agent, task or rule node")
            else:
                branch_ids.add(b)
    for nid, n in nodes.items():
        t = n.get("type")
        if t not in STEP_TYPES:
            errors.append(f"node '{nid}' has unknown type '{t}'")
            continue
        if t == "decision":
            total = sum(e.get("probability", 0) for e in out[nid])
            if abs(total - 1.0) > 1e-6:
                errors.append(f"decision '{nid}' edge probabilities sum to {total}, expected 1.0")
        if t != "end" and not out[nid] and nid not in branch_ids:
            errors.append(f"node '{nid}' has no outgoing edge")
        if t == "agent":
            for k in ("latency_median_s", "input_tokens_median", "output_tokens_median"):
                if k not in n:
                    errors.append(f"agent '{nid}' missing '{k}'")
            for k in ("success_probability", "quality_probability", "defect_catch_probability"):
                if k in n and not _prob_ok(n[k]):
                    errors.append(f"agent '{nid}' {k} must be between 0 and 1")
        if t in ("task", "rule") and "defect_catch_probability" in n and not _prob_ok(n["defect_catch_probability"]):
            errors.append(f"{t} '{nid}' defect_catch_probability must be between 0 and 1")
    vol = bp.get("volume")
    if vol is not None and not vol.get("runs_per_day", 0) > 0:
        errors.append("volume.runs_per_day must be > 0")
    return errors


def load_records(path):
    """Load client sample data (JSON array / {"records": [...]} / CSV) as per-run scale factors."""
    if path.lower().endswith(".csv"):
        with open(path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    else:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        rows = data["records"] if isinstance(data, dict) else data
    recs = []
    for i, row in enumerate(rows):
        rec = {}
        for k in SCALE_FIELDS:
            v = row.get(k)
            if v in (None, ""):
                rec[k] = 1.0
                continue
            try:
                rec[k] = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"sample record {i}: '{k}' is not a number: {v!r}")
            if rec[k] <= 0:
                raise ValueError(f"sample record {i}: '{k}' must be > 0")
        recs.append(rec)
    if not recs:
        raise ValueError("sample data contains no records")
    return recs


# ----------------------------------------------------------------------------- calibration
def load_pilot(path):
    """Load pilot / test-run traces: one row per node execution attempt.

    Columns: node, latency_s, input_tokens, output_tokens, success (true/false), correct (true/false).
    """
    if path.lower().endswith(".csv"):
        with open(path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    else:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        rows = data.get("runs") if isinstance(data, dict) else data
    if not isinstance(rows, list) or not rows:
        raise ValueError("pilot data must be a non-empty list of rows (JSON array, {\"runs\": [...]} or CSV)")
    for i, r in enumerate(rows):
        if not r.get("node"):
            raise ValueError(f"pilot row {i}: 'node' is required")
    return rows


def _log_sigma(vals):
    return statistics.stdev([math.log(v) for v in vals]) if len(vals) > 1 else 0.0


def calibrate(bp, rows, min_samples=MIN_PILOT_SAMPLES):
    """Replace assumed distributions with pilot-derived ones (in place); return a per-node report.

    Needs at least `min_samples` usable rows per node and field, otherwise the assumed value is kept.
    input_confidence becomes 'measured' only when every agent node was calibrated.
    """
    ids = {n["id"] for n in bp["nodes"]}
    by = defaultdict(list)
    for i, r in enumerate(rows):
        if r["node"] not in ids:
            raise ValueError(f"pilot row {i}: unknown node '{r['node']}'")
        by[r["node"]].append(r)
    report = {}
    for n in bp["nodes"]:
        t = n["type"]
        if t not in BRANCH_TYPES:
            continue
        rs = by.get(n["id"], [])
        fields = []
        specs = [("latency_s", "latency_median_s", "latency_sigma")]
        if t == "agent":
            specs += [("input_tokens", "input_tokens_median", "input_tokens_sigma"),
                      ("output_tokens", "output_tokens_median", "output_tokens_sigma")]
        for col, med_k, sig_k in specs:
            vals = [v for v in (_num(r, col) for r in rs) if v is not None and v > 0]
            if len(vals) >= min_samples:
                n[med_k] = statistics.median(vals)
                n[sig_k] = _log_sigma(vals)
                fields += [med_k, sig_k]
        if t == "agent":
            succ = [s for s in (_bool(r.get("success")) for r in rs) if s is not None]
            if len(succ) >= min_samples:
                n["success_probability"] = sum(succ) / len(succ)
                fields.append("success_probability")
            corr = [c for r in rs if _bool(r.get("success")) is not False
                    for c in [_bool(r.get("correct"))] if c is not None]
            if len(corr) >= min_samples:
                n["quality_probability"] = sum(corr) / len(corr)
                fields.append("quality_probability")
        report[n["id"]] = {"source": "calibrated" if fields else "assumed",
                           "samples": len(rs), "calibrated_fields": fields}
    agents = [n["id"] for n in bp["nodes"] if n["type"] == "agent"]
    done = [a for a in agents if report[a]["source"] == "calibrated"]
    if agents and len(done) == len(agents):
        bp["input_confidence"] = "measured"
    elif done:
        bp["input_confidence"] = "partially_measured"
    return report


# ----------------------------------------------------------------------------- simulation
def next_node(rng, edges, label):
    """Pick next edge. For a label, prefer edges with that 'when'; else probability-weighted."""
    cand = [e for e in edges if e.get("when") == label] or [e for e in edges if "when" not in e]
    if not cand:
        cand = edges
    if len(cand) == 1:
        return cand[0]["to"]
    r, acc = rng.random(), 0.0
    for e in cand:
        acc += e.get("probability", 1 / len(cand))
        if r <= acc:
            return e["to"]
    return cand[-1]["to"]


def run_agent(rng, n, price, rec):
    """Execute one agent node (with retries).

    Returns latency, tokens_in, tokens_out, token_cost, exec_cost, tool_cost, ok, quality_ok,
    attempts, retry_cost. Extra tool calls (tool_calls_mean) each add a model round-trip and a
    tool/API fee (tool_cost_per_call).
    """
    lat = t_in = t_out = tok_cost = tool_cost = 0.0
    retry_cost = 0.0
    attempts = 1 + int(n.get("max_retries", 0))
    p_ok = n.get("success_probability", 1.0)
    pin = n.get("price_per_1k_input", price.get("input", 0.0))
    pout = n.get("price_per_1k_output", price.get("output", 0.0))
    rate = n.get("execution_cost_per_second", price.get("execution_per_second", 0.0))
    tool_fee = n.get("tool_cost_per_call", 0.0)
    in_s, out_s, lat_s = rec["input_scale"], rec["output_scale"], rec["latency_scale"]
    ok = False
    used = 0
    for i in range(attempts):
        used += 1
        a_lat = a_tok = a_tool = 0.0
        extra = n.get("tool_calls_mean", 0.0)  # extra LLM/tool round-trips per attempt
        calls = 1 + int(extra) + (1 if rng.random() < extra % 1 else 0)
        for _ in range(calls):
            a = lognormal(rng, n["input_tokens_median"], n.get("input_tokens_sigma", 0.3)) * in_s
            b = lognormal(rng, n["output_tokens_median"], n.get("output_tokens_sigma", 0.4)) * out_s
            d = lognormal(rng, n["latency_median_s"], n.get("latency_sigma", 0.5)) * lat_s
            a_lat += d
            a_tok += a / 1000 * pin + b / 1000 * pout
            t_in += a
            t_out += b
        a_tool = (calls - 1) * tool_fee
        lat += a_lat
        tok_cost += a_tok
        tool_cost += a_tool
        if i > 0:
            retry_cost += a_tok + a_tool + a_lat * rate
        if rng.random() < p_ok:
            ok = True
            break
    quality_ok = True
    q = n.get("quality_probability", 1.0)
    if ok and q < 1.0:  # a technically successful output may still be wrong
        quality_ok = rng.random() < q
    return lat, t_in, t_out, tok_cost, lat * rate, tool_cost, ok, quality_ok, used, retry_cost


def exec_node(rng, n, price, rec, defects, per_node, acc):
    """Run one agent / task / rule node; update accumulators; return (latency, ok).

    acc = [latency, tokens_in, tokens_out, token_cost, exec_cost, tool_cost, task_cost]. The caller
    decides how latency is combined (summed in sequence, max across parallel branches).
    per_node[id] = [latency, cost, retry_cost, defects generated, attempts, visits].
    """
    nid = n["id"]
    pn = per_node[nid]
    ok = True
    if n["type"] == "agent":
        d, a, b, tc, ec, xc, ok, q_ok, used, rc = run_agent(rng, n, price, rec)
        p = n.get("defect_catch_probability", 0.0)
        if ok and defects and p > 0 and rng.random() < p:  # a checking agent catches upstream defects
            defects.clear()
        acc[1] += a
        acc[2] += b
        acc[3] += tc
        acc[4] += ec
        acc[5] += xc
        pn[1] += tc + ec + xc
        pn[2] += rc
        pn[4] += used
        if not q_ok:
            pn[3] += 1
            defects.add(nid)
    else:  # task (human/system) or rule (deterministic)
        d = lognormal(rng, n.get("latency_median_s", 0.0), n.get("latency_sigma", 0.0))
        c = n.get("cost", 0.0)
        acc[6] += c
        pn[1] += c
        p = n.get("defect_catch_probability", 0.0)
        if defects and p > 0 and rng.random() < p:  # human review catches upstream defects
            defects.clear()
    pn[0] += d
    pn[5] += 1
    return d, ok


def simulate_once(rng, nodes, out, price, rec, start):
    cur = start
    acc = [0.0] * 7
    per_node = defaultdict(lambda: [0.0, 0.0, 0.0, 0, 0, 0])
    defects = set()
    path = []
    outcome = "stuck"
    for _ in range(MAX_STEPS):
        n = nodes[cur]
        t = n["type"]
        if t != "start":
            path.append(cur)
        label = None
        if t == "end":
            outcome = n.get("outcome", "success")
            break
        if t in ("task", "rule"):
            d, _ok = exec_node(rng, n, price, rec, defects, per_node, acc)
            acc[0] += d
        elif t == "agent":
            d, ok = exec_node(rng, n, price, rec, defects, per_node, acc)
            acc[0] += d
            label = "success" if ok else "failure"
        elif t == "parallel":
            results = []
            all_ok = True
            for bid in n["branches"]:
                d, ok = exec_node(rng, nodes[bid], price, rec, defects, per_node, acc)
                results.append((d, bid))
                all_ok = all_ok and ok
            slowest = max(results)
            acc[0] += slowest[0]  # end-to-end time is the slowest branch
            for d, bid in results:
                if bid != slowest[1]:
                    per_node[bid][0] -= d  # only the critical-path branch is attributed latency
            label = "success" if all_ok else "failure"
        cur = next_node(rng, out[cur], label)
    return acc, outcome, per_node, defects, tuple(path)


def simulate_core(bp, runs, seed, records=None):
    nodes = {n["id"]: n for n in bp["nodes"]}
    out = defaultdict(list)
    for e in bp["edges"]:
        out[e["from"]].append(e)
    price = bp.get("pricing", {})
    start = next(i for i, n in nodes.items() if n["type"] == "start")
    rng = random.Random(seed)
    core = {
        "L": [], "C": [], "TI": [], "TO": [], "OC": [],
        "tok": 0.0, "exe": 0.0, "tool": 0.0, "task": 0.0,
        "outcomes": defaultdict(int), "defect_runs": 0, "defect_by_outcome": defaultdict(int),
        "paths": defaultdict(int),
        "nlat": defaultdict(lambda: [0.0] * runs), "ncost": defaultdict(lambda: [0.0] * runs),
        "nstat": defaultdict(lambda: [0.0, 0, 0, 0]),  # retry_cost, defects, attempts, visits
        "residual": defaultdict(int),
    }
    for i in range(runs):
        rec = records[rng.randrange(len(records))] if records else UNIT_RECORD
        acc, oc, pn, defects, path = simulate_once(rng, nodes, out, price, rec, start)
        lat, tin, tout, tok, exe, tool, task = acc
        core["L"].append(lat)
        core["C"].append(tok + exe + tool + task)
        core["TI"].append(tin)
        core["TO"].append(tout)
        core["OC"].append(oc)
        core["tok"] += tok
        core["exe"] += exe
        core["tool"] += tool
        core["task"] += task
        core["outcomes"][oc] += 1
        core["paths"][path] += 1
        if defects:
            core["defect_runs"] += 1
            core["defect_by_outcome"][oc] += 1
            for k in defects:
                core["residual"][k] += 1
        for k, v in pn.items():
            core["nlat"][k][i] = v[0]
            core["ncost"][k][i] = v[1]
            s = core["nstat"][k]
            s[0] += v[2]
            s[1] += v[3]
            s[2] += v[4]
            s[3] += v[5]
    return core


# ----------------------------------------------------------------------------- analysis
def variance_shares(series, total):
    """Share of Var(total) attributable to each component: Cov(x_i, total) / Var(total)."""
    n = len(total)
    mt = sum(total) / n
    var = sum((t - mt) ** 2 for t in total) / n
    if var <= 0:
        return {k: 0.0 for k in series}
    res = {}
    for k, xs in series.items():
        mx = sum(xs) / n
        res[k] = sum((x - mx) * (t - mt) for x, t in zip(xs, total)) / n / var
    return res


def project(bp, C, TI, TO, outcomes_rate, volume_mult):
    vol = bp.get("volume")
    if not vol:
        return None
    per_day = vol["runs_per_day"] * volume_mult
    days = vol.get("days_per_month", 30)
    spike = vol.get("spike_multiplier", 1.0)
    mean = statistics.fmean(C)
    sd = statistics.pstdev(C)
    tok_mean = statistics.fmean(TI) + statistics.fmean(TO)
    periods = {"day": per_day, "month": per_day * days}
    if spike != 1.0:
        periods["spike_day"] = per_day * spike
    proj = {}
    for name, runs in periods.items():
        total_mean = runs * mean
        total_sd = math.sqrt(runs) * sd
        proj[name] = {
            "runs": runs,
            "cost": {k: max(0.0, total_mean + z * total_sd) for k, z in Z.items()},
            "tokens_mean": runs * tok_mean,
            "expected_outcomes": {k: v * runs for k, v in outcomes_rate.items()},
        }
    proj["note"] = ("Normal approximation of the sum of independent runs. The range reflects sampling "
                    "variability only, not uncertainty in the input assumptions - see 'sensitivity'.")
    return proj


def assess(bp, res, quality_modeled):
    """Build checks, tail-risk flags and the go/no-go verdict."""
    targets = dict(DEFAULT_TARGETS)
    targets.update(bp.get("targets", {}))
    checks = []

    def add(name, value, limit, hard=True):
        if value is None:
            return
        if value > limit:
            status = "fail" if hard else "warn"
        elif hard and value > 0.8 * limit:
            status = "warn"
        else:
            status = "pass"
        checks.append({"check": name, "value": value, "limit": limit, "status": status, "hard": hard})

    add("sla_breach_probability", res["sla_breach_probability"], targets["max_sla_breach_probability"])
    add("budget_breach_probability", res["budget_breach_probability"], targets["max_budget_breach_probability"])
    if quality_modeled:
        add("defect_probability", res["quality"]["defect_probability"], targets["max_defect_probability"])
    for oc, limit in targets.get("max_outcome_rates", {}).items():
        add(f"outcome_rate[{oc}]", res["outcomes"].get(oc, 0.0), limit)
    sla, budget = bp.get("sla_seconds"), bp.get("budget_per_run")
    if sla:
        add("latency_p99_vs_sla", res["latency_s"]["p99"] / sla, 1.0, hard=False)
    if budget:
        add("cost_p99_vs_budget", res["cost"]["p99"] / budget, 1.0, hard=False)
    tail = {}
    for key, label in (("latency_s", "latency_p99_over_p50"), ("cost", "cost_p99_over_p50")):
        p50 = res[key]["p50"]
        ratio = res[key]["p99"] / p50 if p50 > 0 else None
        tail[label] = ratio
        add(label, ratio, targets["max_tail_ratio"], hard=False)
    tail["flags"] = [
        f"{c['check']} = {c['value']:.4g} (limit {c['limit']})"
        for c in checks if not c["hard"] and c["status"] != "pass"
    ]
    statuses = {c["status"] for c in checks}
    status = "NO_GO" if "fail" in statuses else "CONDITIONAL_GO" if "warn" in statuses else "GO"
    confidence = bp.get("input_confidence", "assumed")
    verdict = {
        "status": status,
        "provisional": confidence != "measured",
        "input_confidence": confidence,
        "reasons": [f"{c['status'].upper()}: {c['check']} = {c['value']:.4g} (limit {c['limit']})"
                    for c in checks if c["status"] != "pass"],
        "targets_used": targets,
    }
    return checks, tail, verdict


def process_profile(bp, calibration=None):
    """Tag every step as agentic or deterministic (or human) and say whether its numbers are assumed."""
    steps = []
    for n in bp["nodes"]:
        t = n["type"]
        if t in ("start", "end"):
            continue
        if t == "agent":
            nature = "agentic"
        elif t == "task":
            nature = "deterministic" if n.get("actor") == "system" else "human"
        else:  # rule, decision, parallel
            nature = "deterministic"
        cal = (calibration or {}).get(n["id"])
        steps.append({
            "id": n["id"], "type": t, "nature": nature,
            "platform": n.get("platform"), "model": n.get("model"),
            "parameters": cal["source"] if cal else "assumed",
        })
    counts = defaultdict(int)
    for s in steps:
        counts[s["nature"]] += 1
    return {"steps": steps, "counts": dict(counts)}


def path_summary(core, n, top=12):
    items = sorted(core["paths"].items(), key=lambda kv: -kv[1])
    return {
        "distinct_paths": len(items),
        "top_paths": [{"path": " > ".join(p), "runs": c, "share": c / n} for p, c in items[:top]],
        "top_paths_cover": sum(c for _, c in items[:top]) / n,
        "mean_visits_per_run": {k: s[3] / n for k, s in core["nstat"].items()},
    }


def histogram(vals, bins=30):
    """Equal-width bins from the minimum to P99; the rest is counted in above_p99."""
    s = sorted(vals)
    lo, hi = s[0], pct(s, 99)
    width = (hi - lo) / bins if hi > lo else 1.0
    counts = [0] * bins
    over = 0
    for v in vals:
        if v > hi:
            over += 1
        else:
            counts[min(bins - 1, int((v - lo) / width))] += 1
    return {"lo": lo, "hi": hi, "bin_width": width, "counts": counts, "above_p99": over,
            "p50": pct(s, 50), "p95": pct(s, 95), "p99": pct(s, 99)}


def build_charts(core, n, max_points=500):
    L, C, OC = core["L"], core["C"], core["OC"]
    step = max(1, n // max_points)
    idx = set(range(0, n, step)) | set(sorted(range(n), key=lambda i: -C[i])[:20])
    return {
        "histograms": {"cost": histogram(C), "latency_s": histogram(L)},
        "scatter": [{"latency_s": L[i], "cost": C[i], "outcome": OC[i]} for i in sorted(idx)],
    }


def build_result(bp, core, runs, seed, volume_mult=1.0):
    n = runs
    L, C, TI, TO = core["L"], core["C"], core["TI"], core["TO"]
    sla, budget = bp.get("sla_seconds"), bp.get("budget_per_run")
    types = {nd["id"]: nd["type"] for nd in bp["nodes"]}
    quality_modeled = any(nd["type"] == "agent" and nd.get("quality_probability", 1.0) < 1.0
                          for nd in bp["nodes"])
    outcomes = {k: v / n for k, v in core["outcomes"].items()}
    nlat, ncost, nstat = core["nlat"], core["ncost"], core["nstat"]
    node_lat = {k: sum(v) / n for k, v in nlat.items()}
    node_cost = {k: sum(v) / n for k, v in ncost.items()}
    mean_cost = statistics.fmean(C)
    mean_lat = statistics.fmean(L)

    cost_var = variance_shares(ncost, C)
    lat_var = variance_shares(nlat, L)

    def ranked(d):
        return sorted(d, key=lambda k: -d[k])

    def share(x):
        return x / n / mean_cost if mean_cost else 0.0

    res = {
        "workflow": bp.get("name", "unnamed"),
        "runs": n, "seed": seed,
        "latency_s": summarize(L),
        "cost": summarize(C),
        "tokens_in": summarize(TI),
        "tokens_out": summarize(TO),
        "outcomes": outcomes,
        "sla_breach_probability": (sum(x > sla for x in L) / n) if sla else None,
        "budget_breach_probability": (sum(x > budget for x in C) / n) if budget else None,
        "paths": path_summary(core, n),
        "node_contribution": {
            k: {"mean_latency_s": node_lat[k], "mean_cost": node_cost[k]}
            for k in sorted(node_lat, key=lambda k: -node_cost[k])
        },
        "cost_breakdown": {
            "mean_token_cost": core["tok"] / n,
            "mean_execution_cost": core["exe"] / n,
            "mean_tool_api_cost": core["tool"] / n,
            "mean_task_cost": core["task"] / n,
            "shares": {
                "token": share(core["tok"]), "execution": share(core["exe"]),
                "tool_api": share(core["tool"]), "task": share(core["task"]),
            },
        },
        "quality": {
            "modeled": quality_modeled,
            "defect_probability": core["defect_runs"] / n,
            "defect_probability_by_outcome": {
                k: core["defect_by_outcome"][k] / v for k, v in core["outcomes"].items()
            },
            "per_node": {
                k: {"defect_rate_per_execution": s[1] / s[3] if s[3] else 0.0,
                    "residual_defects_per_run": core["residual"][k] / n}
                for k, s in nstat.items() if types.get(k) == "agent"
            } if quality_modeled else {},
        },
        "drivers": {
            "cost": [
                {"node": k, "kind": types.get(k), "mean_cost": node_cost[k],
                 "share": node_cost[k] / mean_cost if mean_cost else 0.0,
                 "retry_cost_share_of_node": (nstat[k][0] / n / node_cost[k]) if node_cost[k] else 0.0,
                 "mean_attempts": (nstat[k][2] / nstat[k][3]) if nstat[k][3] and types.get(k) == "agent" else None}
                for k in ranked(node_cost)
            ],
            "latency": [
                {"node": k, "kind": types.get(k), "mean_latency_s": node_lat[k],
                 "share": node_lat[k] / mean_lat if mean_lat else 0.0}
                for k in ranked(node_lat)
            ],
            "cost_variance": [{"node": k, "share": cost_var[k]} for k in ranked(cost_var)],
            "latency_variance": [{"node": k, "share": lat_var[k]} for k in ranked(lat_var)],
        },
    }
    res["projection"] = project(bp, C, TI, TO, outcomes, volume_mult)
    res["checks"], res["tail_risk"], res["verdict"] = assess(bp, res, quality_modeled)
    return res


def headline(res):
    proj = res["projection"]
    return {
        "mean_cost": res["cost"]["mean"], "p95_cost": res["cost"]["p95"], "p99_cost": res["cost"]["p99"],
        "p95_latency_s": res["latency_s"]["p95"], "p99_latency_s": res["latency_s"]["p99"],
        "sla_breach_probability": res["sla_breach_probability"],
        "budget_breach_probability": res["budget_breach_probability"],
        "defect_probability": res["quality"]["defect_probability"],
        "outcomes": res["outcomes"],
        "month_cost_p95": proj["month"]["cost"]["p95"] if proj else None,
        "verdict": res["verdict"]["status"],
    }


def pct_change(new, base):
    return (new - base) / base * 100 if base else 0.0


# ----------------------------------------------------------------------------- sensitivity
def perturbations(bp, step=0.2, shift=0.05):
    """Yield (label, perturbed blueprint) - one parameter changed at a time."""
    nodes = bp["nodes"]
    for idx, n in enumerate(nodes):
        nid, t = n["id"], n["type"]
        changes = []
        if t == "agent":
            for k in ("input_tokens_median", "output_tokens_median", "latency_median_s"):
                changes.append((f"{nid}.{k} +{int(step * 100)}%", k, n[k] * (1 + step)))
            if "success_probability" in n:
                changes.append((f"{nid}.success_probability -{int(shift * 100)}pts",
                                "success_probability", max(0.0, n["success_probability"] - shift)))
            if "quality_probability" in n:
                changes.append((f"{nid}.quality_probability -{int(shift * 100)}pts",
                                "quality_probability", max(0.0, n["quality_probability"] - shift)))
        elif t in ("task", "rule"):
            if n.get("latency_median_s"):
                changes.append((f"{nid}.latency_median_s +{int(step * 100)}%",
                                "latency_median_s", n["latency_median_s"] * (1 + step)))
            if n.get("cost"):
                changes.append((f"{nid}.cost +{int(step * 100)}%", "cost", n["cost"] * (1 + step)))
        for label, k, v in changes:
            b = copy.deepcopy(bp)
            b["nodes"][idx][k] = v
            yield label, b
    by_src = defaultdict(list)
    for i, e in enumerate(bp["edges"]):
        by_src[e["from"]].append(i)
    for src, idxs in by_src.items():
        if len(idxs) < 2 or any("probability" not in bp["edges"][i] for i in idxs):
            continue
        for i in idxs:
            p = bp["edges"][i]["probability"]
            if p + shift > 1:
                continue
            b = copy.deepcopy(bp)
            for j in idxs:
                q = b["edges"][j]["probability"]
                b["edges"][j]["probability"] = p + shift if j == i else q * (1 - p - shift) / (1 - p)
            yield f"route {src}->{bp['edges'][i]['to']} +{int(shift * 100)}pts", b


def sensitivity(bp, runs, seed, records):
    base = headline(build_result(bp, simulate_core(bp, runs, seed, records), runs, seed))
    rows = []
    for label, b in perturbations(bp):
        h = headline(build_result(b, simulate_core(b, runs, seed, records), runs, seed))
        rows.append({
            "change": label,
            "mean_cost_pct": pct_change(h["mean_cost"], base["mean_cost"]),
            "p95_latency_pct": pct_change(h["p95_latency_s"], base["p95_latency_s"]),
            "sla_breach_pts": ((h["sla_breach_probability"] - base["sla_breach_probability"]) * 100
                               if base["sla_breach_probability"] is not None else None),
            "defect_pts": (h["defect_probability"] - base["defect_probability"]) * 100,
        })
    rows.sort(key=lambda r: -max(abs(r["mean_cost_pct"]), abs(r["p95_latency_pct"])))
    return {
        "runs_per_case": runs,
        "note": "One-at-a-time changes with a common seed; treat differences under ~1-2% as noise.",
        "ranked": rows,
    }


# ----------------------------------------------------------------------------- scenarios
def apply_scenario(bp, sc):
    """Return (blueprint, volume_multiplier) with the scenario overrides applied."""
    b = copy.deepcopy(bp)
    node_map = {n["id"]: n for n in b["nodes"]}
    overrides = sc.get("nodes", {})
    if "*" in overrides:
        for n in b["nodes"]:
            if n["type"] == "agent":
                n.update(overrides["*"])
    for nid, ov in overrides.items():
        if nid == "*":
            continue
        if nid not in node_map:
            raise ValueError(f"scenario '{sc.get('name')}': unknown node '{nid}'")
        node_map[nid].update(ov)
    for key, p in sc.get("edge_probabilities", {}).items():
        src, _, dst = key.partition("->")
        hit = [e for e in b["edges"] if e["from"] == src and e["to"] == dst]
        if not hit:
            raise ValueError(f"scenario '{sc.get('name')}': unknown edge '{key}'")
        for e in hit:
            e["probability"] = p
    b.setdefault("pricing", {}).update(sc.get("pricing", {}))
    for k in ("sla_seconds", "budget_per_run"):
        if k in sc:
            b[k] = sc[k]
    if "volume" in sc:
        b.setdefault("volume", {}).update(sc["volume"])
    return b, sc.get("volume_multiplier", 1.0)


def run_scenarios(bp, scenarios, runs, seed, records, base_res):
    base_h = headline(base_res)
    entries = [{"name": "baseline", "metrics": base_h, "deltas_vs_baseline": None,
                "verdict_reasons": base_res["verdict"]["reasons"]}]
    for sc in scenarios:
        b, vm = apply_scenario(bp, sc)
        errs = validate(b)
        if errs:
            raise ValueError(f"scenario '{sc.get('name')}' invalid: " + "; ".join(errs))
        r = build_result(b, simulate_core(b, runs, seed, records), runs, seed, vm)
        h = headline(r)
        entries.append({
            "name": sc.get("name", "unnamed"),
            "description": sc.get("description"),
            "metrics": h,
            "deltas_vs_baseline": {
                "mean_cost_pct": pct_change(h["mean_cost"], base_h["mean_cost"]),
                "p95_cost_pct": pct_change(h["p95_cost"], base_h["p95_cost"]),
                "p95_latency_pct": pct_change(h["p95_latency_s"], base_h["p95_latency_s"]),
                "sla_breach_pts": ((h["sla_breach_probability"] - base_h["sla_breach_probability"]) * 100
                                   if base_h["sla_breach_probability"] is not None else None),
                "defect_pts": (h["defect_probability"] - base_h["defect_probability"]) * 100,
                "month_cost_p95_pct": (pct_change(h["month_cost_p95"], base_h["month_cost_p95"])
                                       if h["month_cost_p95"] is not None and base_h["month_cost_p95"] else None),
            },
            "verdict_reasons": r["verdict"]["reasons"],
        })

    def key(e):
        fails = sum(1 for x in e["verdict_reasons"] if x.startswith("FAIL"))
        return (VERDICT_RANK[e["metrics"]["verdict"]], fails, e["metrics"]["mean_cost"])

    order = sorted(entries, key=key)
    return {"results": entries, "best_scenario": order[0]["name"],
            "ranking_rule": "lowest verdict severity, then fewest failed checks, then lowest mean cost"}


def retry_cap_whatif(bp, runs, seed, records, base_res, cap=1):
    """Quantify capping retries on every agent that allows more than `cap`."""
    agents = [n["id"] for n in bp["nodes"] if n["type"] == "agent" and n.get("max_retries", 0) > cap]
    if not agents:
        return None
    b = copy.deepcopy(bp)
    for n in b["nodes"]:
        if n["id"] in agents:
            n["max_retries"] = cap
    r = build_result(b, simulate_core(b, runs, seed, records), runs, seed)
    return {
        "name": f"cap retries at {cap}", "nodes": agents,
        "mean_cost_pct": pct_change(r["cost"]["mean"], base_res["cost"]["mean"]),
        "p95_cost_pct": pct_change(r["cost"]["p95"], base_res["cost"]["p95"]),
        "p95_latency_pct": pct_change(r["latency_s"]["p95"], base_res["latency_s"]["p95"]),
        "defect_pts": (r["quality"]["defect_probability"] - base_res["quality"]["defect_probability"]) * 100,
        "verdict": r["verdict"]["status"],
    }


# ----------------------------------------------------------------------------- recommendations
def recommend(res, sens, whatifs=None):
    recs = []
    drv = res["drivers"]
    checks = {c["check"]: c for c in res["checks"]}

    def add(area, finding, action):
        recs.append({"area": area, "finding": finding, "action": action})

    if drv["cost"] and drv["cost"][0]["share"] >= 0.3:
        top = drv["cost"][0]
        if top["kind"] == "task":
            add("cost", f"Task '{top['node']}' is {top['share']:.0%} of mean cost per run.",
                "Reduce how many runs reach it: confidence-based routing, better auto-resolution upstream, "
                "or a cheaper review tier. Quantify with a what-if on the edge probabilities.")
        elif top["kind"] == "agent":
            add("cost", f"Agent '{top['node']}' is {top['share']:.0%} of mean cost per run.",
                "Try a smaller model or shorter prompt/output; run a what-if with the alternative model's "
                "price, latency and quality_probability.")
    for d in drv["cost"]:
        if d["kind"] == "agent" and d["retry_cost_share_of_node"] >= 0.15:
            add("retries", f"Retries add {d['retry_cost_share_of_node']:.0%} to the cost of '{d['node']}' "
                           f"(mean {d['mean_attempts']:.2f} attempts).",
                "Cap max_retries or fix the cause of failures (prompt, tool reliability) and compare in a what-if.")
    for w in whatifs or []:
        add("retries", f"{w['name'].capitalize()} on {', '.join(w['nodes'])}: P95 cost {w['p95_cost_pct']:+.1f}%, "
                       f"P95 latency {w['p95_latency_pct']:+.1f}%, mean cost {w['mean_cost_pct']:+.1f}%, "
                       f"defects {w['defect_pts']:+.1f} pts, verdict {w['verdict']}.",
            "Adopt the cap only if the escalations it causes are acceptable; failed runs fall back to a human.")
    if drv["cost_variance"] and drv["cost_variance"][0]["share"] >= 0.5:
        v = drv["cost_variance"][0]
        add("variance", f"'{v['node']}' explains {v['share']:.0%} of cost variance (rare expensive path).",
            "Add per-run caps or timeouts and review what triggers this path; budget on P95/P99, not the mean.")
    sla_c = checks.get("sla_breach_probability")
    if sla_c and sla_c["status"] != "pass" and drv["latency"]:
        lt = drv["latency"][0]
        action = ("Add SLA timers, parallelise or make the human step asynchronous, or route fewer runs to it."
                  if lt["kind"] == "task" else
                  "Use a faster model, cut tokens or tool calls, or cap retries.")
        add("latency", f"SLA breach probability {sla_c['value']:.1%} (limit {sla_c['limit']:.1%}); "
                       f"'{lt['node']}' is {lt['share']:.0%} of mean latency.", action)
    q_c = checks.get("defect_probability")
    if q_c and q_c["status"] != "pass" and res["quality"]["per_node"]:
        worst = max(res["quality"]["per_node"].items(), key=lambda kv: kv[1]["residual_defects_per_run"])
        add("quality", f"Defect probability {q_c['value']:.1%} (limit {q_c['limit']:.1%}); "
                       f"'{worst[0]}' is the largest source.",
            "Add validation or a human review step after it (set defect_catch_probability), or use a stronger model.")
    if res["tail_risk"]["flags"]:
        add("tail_risk", "; ".join(res["tail_risk"]["flags"]),
            "Set per-step timeouts and per-run token caps; budget and staff to P95/P99 rather than the mean.")
    sc = res.get("scenarios")
    if sc:
        base = sc["results"][0]
        best = next(e for e in sc["results"] if e["name"] == sc["best_scenario"])
        if best["name"] == "baseline":
            add("scenario", "No tested what-if beat the baseline.", "Try other levers: routing, review share, model mix.")
        else:
            d = best["deltas_vs_baseline"]
            add("scenario", f"Best what-if '{best['name']}': mean cost {d['mean_cost_pct']:+.1f}%, "
                            f"P95 cost {d['p95_cost_pct']:+.1f}%, P95 latency {d['p95_latency_pct']:+.1f}%, "
                            f"defects {d['defect_pts']:+.1f} pts, verdict {base['metrics']['verdict']} -> "
                            f"{best['metrics']['verdict']}.",
                "Adopt it or refine it, then re-run with measured inputs.")
    if sens and sens["ranked"]:
        s = sens["ranked"][0]
        add("sensitivity", f"Most sensitive input: {s['change']} "
                           f"(mean cost {s['mean_cost_pct']:+.1f}%, p95 latency {s['p95_latency_pct']:+.1f}%).",
            "Measure this parameter first in a pilot; it matters most to the result.")
    if res["verdict"]["provisional"]:
        assumed = [k for k, v in (res.get("calibration") or {}).items() if v["source"] == "assumed"]
        extra = f" Still assumed: {', '.join(assumed)}." if assumed else ""
        add("confidence", f"Inputs are not marked as measured, so the verdict is provisional.{extra}",
            "Replace assumed latency, token, price and success values with pilot traces "
            "(--pilot-runs), then set input_confidence to 'measured'.")
    return recs


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("blueprint", nargs="?", help="blueprint JSON (or use --blueprint)")
    ap.add_argument("--blueprint", dest="blueprint_opt", help="blueprint JSON (same as the positional argument)")
    ap.add_argument("--runs", type=int, default=10000)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out")
    ap.add_argument("--sample-data", help="client sample records (JSON or CSV) with per-record scale factors")
    ap.add_argument("--pilot-runs", help="pilot / test-run traces (JSON or CSV) used to calibrate assumed values")
    ap.add_argument("--scenarios", help="JSON file with what-if scenarios")
    ap.add_argument("--volume-per-day", type=float, help="override volume.runs_per_day")
    ap.add_argument("--sensitivity-runs", type=int, default=3000, help="runs per sensitivity case; 0 disables")
    args = ap.parse_args()
    args.blueprint = args.blueprint_opt or args.blueprint
    if not args.blueprint:
        ap.error("a blueprint is required (positional or --blueprint)")

    with open(args.blueprint, encoding="utf-8") as f:
        bp = json.load(f)
    if args.volume_per_day:
        bp.setdefault("volume", {})["runs_per_day"] = args.volume_per_day
    errs = validate(bp)
    if errs:
        print("Blueprint validation failed:\n- " + "\n- ".join(errs), file=sys.stderr)
        sys.exit(2)

    try:
        records = load_records(args.sample_data) if args.sample_data else None
        pilot = load_pilot(args.pilot_runs) if args.pilot_runs else None
        scenarios = []
        if args.scenarios:
            with open(args.scenarios, encoding="utf-8") as f:
                data = json.load(f)
            scenarios = data["scenarios"] if isinstance(data, dict) else data
        calibration = calibrate(bp, pilot) if pilot else None

        core = simulate_core(bp, args.runs, args.seed, records)
        res = build_result(bp, core, args.runs, args.seed)
        res["limits"] = {"sla_seconds": bp.get("sla_seconds"), "budget_per_run": bp.get("budget_per_run")}
        res["process_profile"] = process_profile(bp, calibration)
        res["inputs"] = {
            "input_confidence": bp.get("input_confidence", "assumed"),
            "assumptions": bp.get("assumptions"),
            "sample_data_records": len(records) if records else 0,
            "pilot_run_rows": len(pilot) if pilot else 0,
        }
        if calibration:
            res["calibration"] = calibration
        res["charts"] = build_charts(core, args.runs)
        sens = sensitivity(bp, args.sensitivity_runs, args.seed, records) if args.sensitivity_runs > 0 else None
        if sens:
            res["sensitivity"] = sens
        if scenarios:
            res["scenarios"] = run_scenarios(bp, scenarios, args.runs, args.seed, records, res)
        whatif = retry_cap_whatif(bp, args.runs, args.seed, records, res)
        if whatif:
            res["auto_what_ifs"] = [whatif]
        res["recommendations"] = recommend(res, sens, res.get("auto_what_ifs"))
    except (ValueError, KeyError, OSError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(2)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=2)
        summary = {
            "result_file": args.out,
            "verdict": res["verdict"]["status"],
            "provisional": res["verdict"]["provisional"],
            "reasons": res["verdict"]["reasons"],
            "headline": headline(res),
            "best_scenario": res.get("scenarios", {}).get("best_scenario"),
        }
        print(json.dumps(summary, indent=2))
    else:
        print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
