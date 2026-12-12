# Dataiku Operations Rules

- Read and follow [skills/dataiku-ops/SKILL.md](skills/dataiku-ops/SKILL.md) for all Dataiku DSS tasks.
- Route all Dataiku DSS inspection, SQL/virtualization diagnosis, bundle, admin, and mutation work through the `dku-tool` CLI (or `python3 -m dku_tool`), rather than writing ad-hoc mutating `dataikuapi` one-liners.
- Keep `DKU_API_KEY` values and raw profile credentials out of prompts, chat output, plan artifacts, and git-tracked KB files; select environments with `--profile`.
- Generate a dry-run `diff-plan` (or `--dry-run` plan) and obtain explicit user approval before executing any `apply-plan`, `--execute`, bundle activation, or platform mutation.
- On `AUTOMATION` and `DEPLOYER` nodes, never attempt flow/dataset/recipe authoring edits; restrict mutations to approved bundle, deployment, scenario, or local-variable workflows.
