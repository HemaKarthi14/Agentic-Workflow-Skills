---
name: agentic-node-modeling
description: Models a business process (for example banking customer complaint handling) as a JSON workflow blueprint. Tags each step as agentic (watsonx.ai or watsonx Orchestrate LLM / tool use), deterministic (rule or lookup), human/system task, decision or parallel branch, with probabilistic routing, retries and escalation. Produces the blueprint and a process flow diagram that the agentic-workflow-simulation skill simulates. Use when the user wants to design, document or change an agentic process flow or add autonomous agent steps to a BPM process.
license: Apache-2.0
metadata:
  version: 2.0.0
  author: Skillathon Team
---

# Agentic Node Modeling

Traditional BPM uses deterministic If/Else branching. Agent nodes reason over unstructured input, so their
outcome, latency and token use are probabilistic. This skill captures a process as a JSON blueprint that the
`agentic-workflow-simulation` skill can simulate. There is no canvas in a skill: any visual designer
(for example Process Studio) can export to the same schema.

## Steps

1. **Gather the process.** Ask only for facts you cannot infer:
   - The steps, and for each whether it is `agent` (LLM reasoning or tool use), `rule` (deterministic rule,
     lookup or API call), `task` (human or system work), `decision` (probabilistic routing) or `parallel`.
   - Per agent: median latency (s), median input/output tokens, success probability, retries, average extra
     tool calls and per-call tool/API fee.
   - Price per 1K input/output tokens, SLA (seconds), budget per run, expected volume (runs per day), and
     go/no-go thresholds if the user has them.
   - How often a technically successful output is still wrong (`quality_probability`) and whether a later
     check or human review catches it (`defect_catch_probability`).
   If the user has no measured numbers, use clearly labelled assumptions and put them in `assumptions`.
   Never present assumed prices as real watsonx rates.
2. **Write the spec.** Save the process as `process-spec.json` in the workspace. Start from
   `templates/example-spec.json` (banking complaint handling) and adapt it. Do not stop to ask for
   confirmation once you have the steps; fill gaps with labelled assumptions.
3. **Generate the blueprint** with `run_skill_script`:
   `scripts/generate_blueprint.py --spec process-spec.json --output workflow-blueprint.json`
   (`--spec` defaults to `process-spec.json`; a missing file exits with code 2, so write it first).
   - It adds the `start` node, builds the edges and checks that decision routes sum to 1.0, that every
     step has its links, and that parallel branches exist. On error it exits with code 2 with a list of
     problems; fix the spec and rerun.
   - `templates/example-blueprint.json` shows the generated format.
4. **Show the process flow.** Draw the blueprint as a mermaid flowchart in the reply: one box per step
   labelled with its nature (agentic / deterministic / human), decision edges with their probabilities,
   success and failure edges on agents, parallel branches as a fork and join.
5. **Model failure paths explicitly** (retry, human escalation, fallback). This is where non-determinism
   matters. Every agent should have an `on_failure` route unless failure should end the process.
6. **Hand off.** Scripts are scoped to their own skill, so `run_skill_script` cannot run the simulator from
   here. Do not tell the user the simulation is unavailable. Instead, if the user wants a simulation (or
   asked for the full flow), activate the `agentic-workflow-simulation` skill (`use_skill`) and follow its
   steps with the blueprint you just wrote as `--blueprint`. Only if that skill cannot be activated, give
   the user the blueprint path and the exact command from the simulation skill's Steps 3-4. Do not ask
   whether to adjust parameters first unless the user has not confirmed SLA, budget and targets.

## Spec schema (input to the generator)

- Top level: `name`, `start` (first step id), `steps`, plus passthrough fields below.
- Step types and links:
  - `agent` - `on_success` required, `on_failure` optional.
  - `rule`, `task` - `next` required.
  - `decision` - `routes` {step id: probability}, summing to 1.0.
  - `parallel` - `branches` (two or more step ids), `on_success` required, `on_failure` optional. Each
    branch step must set `"branch": true` and has no links of its own.
  - `end` - at least one; optional `outcome` (e.g. `auto_resolved`, `escalated`).

## Blueprint schema (output, input to the simulator)

- Top level: `name`, `sla_seconds`, `budget_per_run`, `pricing` {`input`, `output`} per 1K tokens (optional
  `execution_per_second`), `nodes`, `edges`. Optional: `volume` {`runs_per_day`, `days_per_month`,
  `spike_multiplier`}, `targets` {`max_sla_breach_probability`, `max_budget_breach_probability`,
  `max_defect_probability`, `max_tail_ratio`, `max_outcome_rates`}, `input_confidence`, `assumptions`.
- Node fields:
  - `agent` - required `latency_median_s`, `input_tokens_median`, `output_tokens_median`; optional
    `latency_sigma`, `input_tokens_sigma`, `output_tokens_sigma` (lognormal spread, defaults 0.5 / 0.3 / 0.4),
    `success_probability`, `quality_probability`, `defect_catch_probability`, `max_retries`,
    `tool_calls_mean`, `tool_cost_per_call`, `platform`, `model`, `price_per_1k_input`,
    `price_per_1k_output`, `execution_cost_per_second`.
  - `rule` / `task` - `latency_median_s`, `latency_sigma`, `cost`; `task` may set `defect_catch_probability`
    (human review) and `actor: "system"` to be profiled as deterministic rather than human.
  - `parallel` - `branches`.
- Edges: `{from, to}` plus either `probability` (decisions) or `when` (`"success"` / `"failure"` after an
  agent or parallel node).
