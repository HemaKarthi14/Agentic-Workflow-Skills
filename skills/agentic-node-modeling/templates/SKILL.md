---
name: agentic-node-modeling
description: Models AI agent nodes (watsonx.ai or watsonx Orchestrate) inside a business process as a JSON workflow blueprint with probabilistic branching, retries and escalation. Use when the user wants to design, add or change autonomous agent steps in a BPM or process flow.
license: Apache-2.0
metadata:
  version: 1.0.0
  author: Skillathon Team
---

# Agentic Node Modeling

Traditional BPM uses deterministic If/Else branching. Agent nodes reason over unstructured input, so
their outcome, latency and token use are probabilistic. This skill captures a process as a JSON
blueprint that the `agentic-workflow-simulation` skill can simulate.

There is no drag-and-drop canvas in a skill: nodes are defined in the blueprint JSON, and any visual
designer can export to the same schema.

## Steps

1. **Gather the process.** Ask only for facts you cannot infer:
   - Steps, and which are `agent` nodes (watsonx.ai model or watsonx Orchestrate skill/agent), `task` nodes (human/system) and `decision` points.
   - Per agent node: median latency (s), median input/output tokens, success probability, retries, average extra tool calls.
   - Price per 1K input/output tokens, SLA (seconds), budget per run, expected volume (runs per day), and go/no-go thresholds if the user has them.
   - For pre-flight simulation: how often a technically successful output is still wrong (`quality_probability`), and whether human review catches it (`defect_catch_probability`).
   If the user has no measured numbers, use clearly labelled assumptions. Never present assumed prices as real watsonx rates.
2. **Write the blueprint.** Start from `templates/example-blueprint.json` and save the user's version (e.g. `workflow-blueprint.json`).
3. **Model failure paths explicitly** (retry, human escalation, fallback) — this is where the non-determinism matters.
4. **Hand off.** Offer to run the `agentic-workflow-simulation` skill on the blueprint.

## Blueprint schema

- Top level: `name`, `sla_seconds`, `budget_per_run`, `pricing` {`input`, `output`} (per 1K tokens; optional `execution_per_second`), `nodes`, `edges`.
- Optional top level (used by Pre-Flight simulation): `volume` {`runs_per_day`, `days_per_month`, `spike_multiplier`}, `targets` {`max_sla_breach_probability`, `max_budget_breach_probability`, `max_defect_probability`, `max_tail_ratio`, `max_outcome_rates`}, `input_confidence` (`measured` / `assumed`), `assumptions` (free text).
- Node `type`:
  - `start` — exactly one.
  - `end` — at least one; optional `outcome` (e.g. `success`, `escalated`).
  - `task` — `latency_median_s`, `latency_sigma`, `cost`; optional `defect_catch_probability`.
  - `decision` — outgoing edges carry `probability` and must sum to 1.0.
  - `agent` — required `latency_median_s`, `input_tokens_median`, `output_tokens_median`; optional `latency_sigma`, `input_tokens_sigma`, `output_tokens_sigma` (lognormal spread, defaults 0.5 / 0.3 / 0.4), `success_probability`, `quality_probability`, `max_retries`, `tool_calls_mean`, `platform`, `model`, `price_per_1k_input`, `price_per_1k_output`, `execution_cost_per_second`.
- Edges: `{from, to}` plus either `probability` or `when` (`"success"` / `"failure"` after an agent node).
