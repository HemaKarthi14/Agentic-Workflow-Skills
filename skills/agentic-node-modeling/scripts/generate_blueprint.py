#!/usr/bin/env python3
"""Generate an agentic workflow blueprint JSON from a compact process spec.

Usage:
  python generate_blueprint.py --spec process-spec.json [--output workflow-blueprint.json]

The spec lists steps and how they connect; this script adds the start node and builds the
edges. The output is the blueprint schema used by agentic-workflow-simulation.
Standard library only.
"""
import argparse
import json
import sys

PASSTHROUGH = ("name", "sla_seconds", "budget_per_run", "pricing", "input_confidence",
               "assumptions", "volume", "targets")
LINK_KEYS = ("on_success", "on_failure", "next", "routes", "start")


def build(spec):
    errors = []
    steps = spec.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("spec needs a non-empty 'steps' list")

    ids = [s.get("id") for s in steps]
    if None in ids or len(ids) != len(set(ids)):
        raise ValueError("every step needs a unique 'id'")

    nodes = [{"id": "start", "type": "start"}]
    edges = []
    entry = spec.get("start", ids[0])
    if entry not in ids:
        errors.append(f"start step '{entry}' is not defined")
    edges.append({"from": "start", "to": entry})

    for s in steps:
        sid, stype = s["id"], s.get("type")
        if stype not in ("agent", "task", "decision", "end"):
            errors.append(f"step '{sid}' has invalid type '{stype}'")
            continue
        nodes.append({k: v for k, v in s.items() if k not in LINK_KEYS})

        if stype == "end":
            continue
        if stype == "decision":
            routes = s.get("routes") or {}
            if abs(sum(routes.values()) - 1.0) > 1e-6:
                errors.append(f"decision '{sid}' routes sum to {sum(routes.values())}, expected 1.0")
            for to, p in routes.items():
                edges.append({"from": sid, "to": to, "probability": p})
        elif stype == "agent":
            if "on_success" not in s:
                errors.append(f"agent '{sid}' needs 'on_success'")
            else:
                edges.append({"from": sid, "to": s["on_success"], "when": "success"})
            if "on_failure" in s:
                edges.append({"from": sid, "to": s["on_failure"], "when": "failure"})
        else:  # task
            if "next" not in s:
                errors.append(f"task '{sid}' needs 'next'")
            else:
                edges.append({"from": sid, "to": s["next"]})

    known = set(ids) | {"start"}
    for e in edges:
        if e["to"] not in known:
            errors.append(f"edge {e['from']} -> {e['to']} points to an unknown step")
    if not any(s.get("type") == "end" for s in steps):
        errors.append("at least one step of type 'end' is required")
    if errors:
        raise ValueError("\n- ".join(["Spec validation failed:"] + errors))

    bp = {k: spec[k] for k in PASSTHROUGH if k in spec}
    bp.setdefault("input_confidence", "assumed")
    bp["nodes"] = nodes
    bp["edges"] = edges
    return bp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True, help="process spec JSON")
    ap.add_argument("--output", default="workflow-blueprint.json", help="blueprint JSON to write")
    args = ap.parse_args()
    try:
        with open(args.spec, encoding="utf-8") as f:
            bp = build(json.load(f))
    except (ValueError, OSError) as e:
        print(e, file=sys.stderr)
        sys.exit(2)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(bp, f, indent=2)
    print(json.dumps(bp, indent=2))


if __name__ == "__main__":
    main()
