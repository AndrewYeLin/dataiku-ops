# Dataiku Operations Rules (Claude Code)

- Read and follow [skills/dataiku-ops/SKILL.md](skills/dataiku-ops/SKILL.md) (load subtrees, `$DKU_KB_ROOT/trees/`, `conditional_refs`, and `<14` `version_delta` docs only when triggered).
- Route all Dataiku DSS inspection, diagnosis, bundle, admin, and mutation work through `dku-tool` (or `python3 -m dku_tool`), never ad-hoc mutating `dataikuapi` one-liners.
- Keep `DKU_API_KEY` and raw credentials out of prompts, output, plans, and Git KB files; select targets with `--profile <alias>`.
- Require a dry-run `diff-plan` (or `--dry-run`) and explicit user approval before executing `apply-plan`, `--execute`, bundle activations, or platform mutations.
- Author flow/code edits on `DESIGN` nodes only; on `AUTOMATION` / `DEPLOYER`, allow only approved bundle, deployment, scenario, or local-variable operations.
