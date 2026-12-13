---
name: dataiku-ops
description: >-
  Discover, diagnose, and safely modify Dataiku DSS projects via dku-tool
  (dataikuapi). Use when locating projects, tracing lineage, diagnosing
  SQL dialects or virtualization, patching schemas (maxLength/types) or
  recipes/metadata, inspecting or deploying bundles (.zip and Deployer),
  or querying DSS admin state.
license: Apache-2.0
metadata:
  author: Andrew Lin
  repository: https://github.com/AndrewYeLin/dataiku-ops
---

# Dataiku Operations & Rationale Workflow

Pair `dku-tool` live state (`DSS 14 / latest` baseline) with DSS-native metadata and `$DKU_KB_ROOT` rationale. Keep context lean: load subtrees, team overlays, dialect/DDL checks, and legacy version deltas only when triggered.

## Core Vocabulary

- **Live-digest**: Current DSS state or offline `.zip` inspection via `dku-tool`.
- **Rationale**: Human *why* from DSS metadata (`shortDesc`, `description`, `tags`, `DSSWiki`) + `$DKU_KB_ROOT`.
- **Blast-radius**: Downstream flow graph, `get_usages()`, and `compute_schema_updates()` impact.
- **Diff-plan**: Snapshot-hashed dry-run patch (`--out <plan.json>`) or `--dry-run` preview before any write.

## Steps

1. **Route via decision tree**
   Read [decision-tree.yaml](references/decision-tree.yaml) (`Action Mode -> Target Domain -> Context Gate -> Outcome`).
   Load selectively:
   - P2 / P3 subtrees ([deployer.yaml](references/trees/deployer.yaml), [admin.yaml](references/trees/admin.yaml)) when matched.
   - `$DKU_KB_ROOT/trees/index.yaml` team subtrees ONLY when `trigger_domains`, `detected_signals`, or `matched_team_trees` match.
   - `conditional_refs` ([redshift.md](references/dialects/redshift.md), [manual-ddl-alignment.md](references/checks/manual-ddl-alignment.md)) ONLY when both action and live state match.
   - Version delta ([dss-13.md](references/versions/dss-13.md), [dss-12.md](references/versions/dss-12.md), [dss-11.md](references/versions/dss-11.md)) ONLY when `auth-check` or `project-digest` emits `version_delta` (`dss_version < 14.0`).
   If unmatched, follow the 3-tier fallback ladder (`raw-get` -> `guarded-patch` -> `tree-promote`).

2. **Resolve target, node role, and version**
   Select a user-defined alias via `--profile <name>` (from `profiles.yaml` or `DKU_<PROFILE>_URL`), or pass `--bundle-zip <path>` for offline `.zip` reads (`bundle-inspect`, `bundle-diff`).
   On live DSS, run `dku-tool auth-check` first for `node_type`, `dss_version` vs `dataikuapi_version`, and optional `version_delta`.
   Locate unknown `<PROJECT_KEY>` with `dku-tool discover --query "<terms>"`, then inspect with `project-digest` and the leaf read command (`inspect-object` or `explain-sql-mode`).

3. **Load invariants & rationale (project operations only)**
   Skip for standalone `auth-check` or offline `.zip` reads. Otherwise read `$DKU_KB_ROOT/CONTEXT.md` (or [CONTEXT.md](resources/kb-templates/CONTEXT.md)) and `$DKU_KB_ROOT/global-invariants.yaml` (or [global-invariants.yaml](resources/kb-templates/global-invariants.yaml)).
   If `$DKU_KB_ROOT/projects/<PROJECT_KEY>/` exists, load its `invariants.yaml` and matching `adr/*.md`; otherwise fall back to DSS `shortDesc`, `description`, `tags`, and `DSSWiki`. Load the leaf's `ref`/`refs`.

4. **Branch: Answer (`T0`) OR Prepare Plan / Dry-Run (`T1`–`T3`)**
   - **Read-only (`T0`)**: Answer citing live `[STATE]` + `[WHY]` rationale and stop.
   - **Write / Deploy / Admin (`T1`–`T3`)**: Read [mutation-playbook.md](references/mutation-playbook.md). Run `dku-tool lineage` (flow objects) and `diff-plan` (or `--dry-run [--plan-out <plan.json>]`) to verify node role, invariants, and blast-radius, then wait for explicit user approval.

5. **Apply, verify, and capture ADRs**
   Execute via `dku-tool apply-plan --plan <plan.json>` or `--execute` (with `--confirm` / `--confirm-destructive` for `T3`). Re-fetch target state to confirm. For hard-to-reverse flow trade-offs, propose an ADR in `$DKU_KB_ROOT/projects/<PROJECT_KEY>/adr/` plus tag `kb:adr-NNNN`.

## Hard Guardrails

- Always run `dku-tool` (or `python3 -m dku_tool`), never relative `scripts/` paths from workspace `cwd`; consult [api-gotchas.md](references/api-gotchas.md) only on Level-2 fallback.
- On `AUTOMATION` or `DEPLOYER` nodes, restrict writes to approved bundles, deployments, scenarios, or local variables; author flow/code edits only on `DESIGN`.
- Under Personal API Keys, treat `admin-*` P3 commands as best-effort and report HTTP `403` limits clearly without retrying.
