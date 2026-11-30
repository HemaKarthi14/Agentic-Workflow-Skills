---
name: agentic-workflow-simulation
description: Pre-Flight Simulator, an agentic Monte Carlo engine. Simulates thousands of runs of an agentic process blueprint (with optional client sample data and pilot traces) before go-live and returns distributions instead of one answer - P50-P99 cost per case, latency and SLA-breach probability, outcome and quality rates, path frequency map, monthly cost at volume, ranked cost/variance drivers, sensitivity (tornado), what-if comparison (models, retry limits, routing, volume spikes), quantified recommendations, an HTML report and a GO / CONDITIONAL_GO / NO_GO verdict. Use when the user wants to simulate, stress-test, cost-estimate, risk-assess or compare variants of an AI-agent process such as banking complaint handling.
license: Apache-2.0
metadata:
  version: 3.0.0
  author: Skillathon Team
---

# Agentic Workflow Simulation (Pre-Flight Simulator)

Agentic processes are non-deterministic: the same case can take different paths, call different tools and
produce different outputs. One happy-path test cannot say what 100,000 cases will cost, how slow the worst
1% will be, or how often outputs are wrong. This skill simulates a JSON blueprint (built with the
`agentic-node-modeling` skill) thousands of times and reports ranges, tail risk and a go-live verdict.
It works on any process, not one use case. `templates/` holds a banking complaint-handling example.

## Steps

1. **Locate the blueprint.** If none exists, use `agentic-node-modeling` first. For a verdict the blueprint
   needs `sla_seconds`, `budget_per_run`, and ideally `volume` and `targets`. Confirm SLA, budget and targets
   with the user; they are policy, not defaults to guess.
2. **Collect optional inputs.**
   - **Client sample data** (`--sample-data`, JSON or CSV): per-case `input_scale`, `output_scale`,
     `latency_scale` (1.0 = typical), e.g. complaint length divided by the median. Each run draws one record.
     See `templates/sample-records.json`.
   - **Pilot / test runs** (`--pilot-runs`, JSON or CSV): one row per node execution with `node`,
     `latency_s`, `input_tokens`, `output_tokens`, `success`, `correct`. Calibrates latency, token, success and
     quality distributions per node (needs at least 5 rows per field; otherwise the value stays assumed).
     See `templates/pilot-runs.json`.
   - **What-if scenarios** (`--scenarios`): model swaps, retry limits, routing changes, volume spikes.
     See `templates/scenarios.json`. Node and edge names must match the blueprint.
   - **Volume**: `volume.runs_per_day` in the blueprint, or `--volume-per-day N`.
3. **Run the simulation** with `run_skill_script` (declared in `scripts/manifest.json`):
   `scripts/simulate.py --blueprint <blueprint.json> --out result.json [--sample-data ...] [--pilot-runs ...] [--scenarios ...]`
   - With `--out` the full result goes to the file and only a short summary prints.
   - CLI-only options: `--runs 10000`, `--seed 42`, `--volume-per-day N`, `--sensitivity-runs 3000` (0 disables).
   - Standard library only (Python 3). Invalid blueprint, scenario, sample or pilot files exit with code 2
     and a message; fix the input and rerun.
   - Keep the seed fixed for reproducibility; vary it to check stability.
4. **Render the report** with `run_skill_script`: `scripts/report.py --result result.json --out report.html`.
   It is a static HTML page with cost and latency histograms, a cost-vs-latency scatter, the path frequency
   map, a tornado chart, scenario table and recommendations. Show or link it to the user.
5. **Explain the result** from `result.json`, in this order:
   - **Verdict** `verdict.status` and `verdict.reasons`; say it is provisional when `verdict.provisional`.
   - **Lead with the tail**: compare P99 with P50 for cost and latency (`cost`, `latency_s`, `tail_risk`).
   - **Process profile** `process_profile` (agentic vs deterministic vs human steps; assumed vs calibrated).
   - **Cost at volume** `projection` (day, month, spike_day) and `cost_breakdown` (tokens, execution time, tool/API, tasks).
   - **Risk** `sla_breach_probability`, `budget_breach_probability`, `outcomes` (e.g. escalation rate),
     `quality.defect_probability`, `tail_risk.flags`.
   - **Paths** `paths.top_paths` and `mean_visits_per_run`: which routes cases actually take.
   - **Drivers** `drivers.cost`, `drivers.latency`, `drivers.cost_variance`, `drivers.latency_variance`.
   - **Sensitivity** `sensitivity.ranked`: measure these inputs first.
   - **What-ifs** `scenarios.results` (`deltas_vs_baseline`, `best_scenario`) and `auto_what_ifs` (retry cap).
   - **Recommendations** `recommendations` with the quantified effect.
6. **Show a decision, not just charts.** Pick the what-if that changes the verdict or a threshold and state it.
   Offer new scenarios to quantify any recommendation.

## Blueprint fields used (all optional, backward compatible)

- Agent: `quality_probability`, `defect_catch_probability` (a checking agent), `execution_cost_per_second`,
  `tool_calls_mean`, `tool_cost_per_call` (per extra tool/API round-trip).
- Task / rule: `cost`, `latency_median_s`, `latency_sigma`, `defect_catch_probability` (human review).
- Parallel: `branches` (node ids run concurrently; latency is the slowest branch, cost is the sum).
- Top level: `pricing.execution_per_second`, `volume` {`runs_per_day`, `days_per_month`, `spike_multiplier`},
  `targets` (defaults: SLA breach 5%, budget breach 5%, defects 5%, p99/p50 ratio 10, `max_outcome_rates`),
  `input_confidence` (`measured` / `partially_measured` / `assumed`; calibration sets it).

## How the verdict works

`NO_GO` if any hard check exceeds its target (SLA breach, budget breach, defect probability, max outcome
rates). `CONDITIONAL_GO` if a hard check is within 20% of its limit, P99 exceeds SLA or budget, or the tail
ratio is above target. Otherwise `GO`. The verdict is `provisional` until every agent node is calibrated and
`input_confidence` is `measured`.

## Limits to state

- Every number is marked **assumed** unless calibrated from pilot rows; say which is which. Template prices,
  latencies and rates are placeholders and must never be presented as real watsonx rates.
- Independent sampling and lognormal assumptions; no queueing, concurrency limits or rate limits. Human wait
  is a distribution, not a staffed queue.
- Sample data only scales tokens and latency; routing and success rates come from blueprint probabilities
  (or pilot calibration). Routing probabilities are not calibrated from pilots; measure them separately.
- Volume ranges are a normal approximation of summed independent runs and show sampling variability only.
  Use sensitivity and scenarios for input uncertainty. Sensitivity is one-at-a-time.
- SLA is whatever the blueprint says; map it to the regulatory turnaround explicitly rather than assuming it.
