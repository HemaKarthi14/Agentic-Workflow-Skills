---
name: agentic-workflow-simulation
description: Pre-Flight Simulator. Runs a Monte Carlo simulation (thousands of runs) on an agentic workflow blueprint with optional client sample data to project P50-P99 latency, token usage and cost at expected volumes, quality defects, SLA/budget breach and tail risk, with sensitivity analysis, what-if scenario comparison (models, retry limits, volume spikes), ranked cost/variance drivers, recommendations and a go/no-go verdict before go-live. Use when the user wants to simulate, stress-test, cost-estimate, risk-assess or compare variants of an AI-agent process.
license: Apache-2.0
allowed-tools:
  - execute_command
  - write_file
metadata:
  version: 2.0.0
  author: Skillathon Team
---

# Agentic Workflow Simulation (Pre-Flight Simulator)

Agentic processes are non-deterministic, so one test run cannot predict cost, latency tail risk or outcome
variance at scale. This skill simulates a JSON blueprint (see the `agentic-node-modeling` skill for the
schema) thousands of times, sampling routing, token counts, latency, retries, errors and output quality, and
reports ranges instead of point estimates. It works on any blueprint, not one use case.

## Steps

1. **Locate the blueprint.** If none exists, use the `agentic-node-modeling` skill first. For a go/no-go
   verdict the blueprint should have `sla_seconds`, `budget_per_run`, and ideally `volume` and `targets`.
2. **Collect optional inputs.**
   - **Client sample data** (`--sample-data`, JSON or CSV): per-record `input_scale`, `output_scale`,
     `latency_scale` (1.0 = typical). Derive them from the client's real items, e.g. document length divided by
     the median length. Each simulated run draws one record at random. See `templates/sample-records.json`.
   - **What-if scenarios** (`--scenarios`): model swaps, retry limits, routing changes, volume spikes.
     See `templates/scenarios.json`.
   - **Volume**: `volume.runs_per_day` in the blueprint, or `--volume-per-day N`.
3. **Run the script** with `execute_command` (`python`, from the workspace root; the script writes the `--out` file):
   `python skills/agentic-workflow-simulation/scripts/simulate.py <blueprint.json> --runs 10000 --seed 42 --out result.json [--sample-data records.json] [--scenarios scenarios.json] [--volume-per-day N] [--sensitivity-runs 3000]`
   - Standard library only (Python 3).
   - The script validates the blueprint first and exits with code 2 and a list of errors; fix the blueprint and rerun. Bad scenario or sample-data files also exit with code 2.
   - Keep the seed fixed for reproducibility; vary it to check stability.
   - Sensitivity runs one extra simulation per parameter. For large blueprints lower `--sensitivity-runs` or set it to 0.
4. **Report from the JSON output**, in this order:
   - **Verdict** (`verdict.status`: `GO` / `CONDITIONAL_GO` / `NO_GO`) and `verdict.reasons`. State `verdict.provisional` when inputs are assumed.
   - **Distributions**: `latency_s`, `cost`, `tokens_in`, `tokens_out` (mean, p50, p90, p95, p99) - emphasise the tail.
   - **Cost at volume**: `projection` (day, month, spike_day; p50-p99) and `cost_breakdown` (token vs execution time vs human/system task).
   - **Risk**: `sla_breach_probability`, `budget_breach_probability`, `outcomes`, `quality.defect_probability` (wrong output that was not caught), `tail_risk.flags`.
   - **Drivers**: `drivers.cost`, `drivers.latency`, `drivers.cost_variance`, `drivers.latency_variance` (ranked; variance = what makes results unpredictable).
   - **Sensitivity**: `sensitivity.ranked` - which inputs move the result most; these are what to measure first.
   - **Scenarios**: `scenarios.results` with `deltas_vs_baseline` and `best_scenario`.
   - **Recommendations**: `recommendations` (which steps to simplify, cap, or move to a smaller model).
5. **Compare and iterate.** Offer to run new scenarios or a modified blueprint to quantify a recommendation.

## Blueprint fields used (all optional, backward compatible)

- Agent: `quality_probability` (chance a successful output is actually correct), `execution_cost_per_second`.
- Task: `defect_catch_probability` (chance a human step corrects upstream defects).
- Top level: `pricing.execution_per_second`, `volume` {`runs_per_day`, `days_per_month`, `spike_multiplier`},
  `targets` (verdict thresholds; defaults: SLA breach 5%, budget breach 5%, defects 5%, p99/p50 ratio 10),
  `input_confidence` (`"measured"` or `"assumed"`, default `assumed`).

## How the verdict works

`NO_GO` if any hard check exceeds its target (SLA breach, budget breach, defect probability, max outcome rates).
`CONDITIONAL_GO` if a hard check is within 20% of its limit, or p99 exceeds SLA/budget, or the tail ratio is
above target. Otherwise `GO`. The verdict is `provisional` until `input_confidence` is `measured`. Thresholds
are policy: confirm them with the user rather than relying on defaults.

## Limits to state

- Independent sampling, lognormal assumptions, no queueing/concurrency or rate limits.
- Sample data only scales tokens and latency per record; it does not drive routing or quality. Routing and
  success rates still come from blueprint probabilities.
- Volume ranges are a normal approximation of summed independent runs. They show sampling variability only,
  not uncertainty in the inputs; use sensitivity and scenarios for that.
- Sensitivity is one-at-a-time and ignores interactions.
- Inputs must be validated against real watsonx.ai / Orchestrate pilot traces; prices in templates are
  placeholders and must never be presented as real watsonx rates.
