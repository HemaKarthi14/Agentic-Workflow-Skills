# Agentic Workflow Skills

Skills for dynamic agentic workflow blueprinting and pre-flight simulation.

| Skill | Purpose |
|---|---|
| `agentic-node-modeling` | Model watsonx.ai / watsonx Orchestrate agent nodes in a process as a JSON blueprint |
| `agentic-workflow-simulation` | Pre-Flight Simulator: Monte Carlo simulation of P50-P99 latency, token usage and cost at volume, quality defects, SLA/budget/tail risk, sensitivity, what-if scenarios, recommendations and a go/no-go verdict |

Configure the `skills/` folder as the source. Only skill directories live inside it.

```
skills/
  agentic-node-modeling/
    SKILL.md
    templates/example-blueprint.json
  agentic-workflow-simulation/
    SKILL.md
    scripts/simulate.py
    templates/sample-records.json
    templates/scenarios.json
```

## Quick start

```
python skills/agentic-workflow-simulation/scripts/simulate.py skills/agentic-node-modeling/templates/example-blueprint.json \
  --runs 10000 --seed 42 \
  --sample-data skills/agentic-workflow-simulation/templates/sample-records.json \
  --scenarios skills/agentic-workflow-simulation/templates/scenarios.json \
  --out result.json
```

All new blueprint fields are optional, so existing blueprints run unchanged.
