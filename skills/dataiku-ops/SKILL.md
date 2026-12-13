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

Pair **live-digest** output from `dku-tool` (sole source of truth for topology,
schemas, and settings) with **rationale** from Dataiku-native metadata and
`$DKU_KB_ROOT` (vocabulary, structural invariants, and high-stakes ADRs).

## Core Vocabulary (Leading Words)

- **Live-digest**: Current DSS state or offline `.zip` inspection via `dku-tool`.
- **Rationale**: Human *why* from DSS-native metadata (`shortDesc`, `description`, `tags`, `DSSWiki`) + `$DKU_KB_ROOT`.
- **Blast-radius**: Downstream flow graph, `get_usages()`, and `compute_schema_updates()` impact.
- **Diff-plan**: Snapshot-hashed dry-run patch (`--out <plan.json>`) or `--dry-run` preview before any write.

## Steps

1. **Traverse the decision tree**
   Read [decision-tree.yaml](references/decision-tree.yaml) and walk `Action Mode -> Target Domain -> Context Gate -> Outcome`.
   Load subtrees only when matched: [deployer.yaml](references/trees/deployer.yaml) (P2) or [admin.yaml](references/trees/admin.yaml) (P3).
   If `$DKU_KB_ROOT/trees/index.yaml` exists, scan its trigger index and load a team subtree ONLY when `trigger_domains` or `dku-tool` `detected_signals` / `matched_team_trees` match.
   Load `conditional_refs` / `contextual_checks` ([redshift.md](references/dialects/redshift.md), [manual-ddl-alignment.md](references/checks/manual-ddl-alignment.md)) ONLY when both the action and live state trigger them.
   If no leaf matches, follow the 3-tier fallback ladder (`raw-get` -> `guarded-patch` -> `tree-promote`).

2. **Resolve profile, target, or offline bundle**
   Select any user-defined environment alias with `--profile <name>` (from `profiles.yaml` or `DKU_<PROFILE>_URL`).
   On live DSS targets, run `dku-tool auth-check` first to confirm `node_type`, `dss_version`, and `dataikuapi_version` compatibility before version-sensitive calls or Level-2 scripting.
   For offline `.zip` bundles, run `dku-tool bundle-inspect --bundle-zip <path>` or `bundle-diff` directly.
   When operating on a DSS project, resolve `<PROJECT_KEY>` via `dku-tool discover --query "<terms>"` if unknown, then run `dku-tool project-digest` and the leaf's read command (`inspect-object` or `explain-sql-mode`).
   *Done when*: You hold active `node_type`, `dss_version` compatibility, identity, and target state.

3. **Load project invariants & rationale (only for project inspection/mutation)**
   When inspecting, planning, or modifying a DSS project (skip for standalone `auth-check` or offline `.zip` reads), read `$DKU_KB_ROOT/CONTEXT.md` (or [CONTEXT.md template](resources/kb-templates/CONTEXT.md)) and `$DKU_KB_ROOT/global-invariants.yaml` (or [global-invariants.yaml](resources/kb-templates/global-invariants.yaml)).
   If `$DKU_KB_ROOT/projects/<PROJECT_KEY>/` exists, read its `invariants.yaml` and matching `adr/*.md`; otherwise use live DSS `shortDesc`, `description`, `tags`, and `DSSWiki` as Tier-1 KB.
   Load branch playbooks referenced by the matched tree leaf (`ref` / `refs`).
   *Done when*: Every non-default configuration on inspected project objects is explained by rationale or flagged as drift.

4. **Branch: Answer (`T0`) OR Prepare Plan / Dry-Run (`T1`–`T3`)**
   - **Read-only (`T0`)**: Answer citing live `[STATE]` alongside `[WHY]` rationale. Stop here.
   - **Write / Deploy / Admin (`T1`–`T3`)**: Read [mutation-playbook.md](references/mutation-playbook.md). Run `dku-tool lineage` (for flow objects) and `dku-tool diff-plan` (or `--dry-run [--plan-out <plan.json>]`) to verify node eligibility, invariants, and blast-radius.
   *Done when*: Complete diff-plan / dry-run impact is presented and explicit user approval is obtained.

5. **Apply, verify, and capture decisions**
   Run `dku-tool apply-plan --plan <plan.json>` or `--execute` (with `--confirm` / `--confirm-destructive` for `T3`).
   If a flow change introduces a hard-to-reverse, non-obvious trade-off, propose a tight ADR in `$DKU_KB_ROOT/projects/<PROJECT_KEY>/adr/` and pointer tag `kb:adr-NNNN` in DSS.
   *Done when*: Re-fetched object/deployment state matches the approved plan, post-write checks pass, and every modified target is accounted for.

## Hard Guardrails

- Invoke `dku-tool` (or `python3 -m dku_tool`), never relative `scripts/` paths from workspace `cwd`; consult [api-gotchas.md](references/api-gotchas.md) only on Level-2 fallback.
- On `AUTOMATION` or `DEPLOYER` nodes, restrict mutations to approved bundles, deployments, scenarios, or local variables; author flow/code changes only on `DESIGN`.
- Treat P3 admin endpoints (`admin-*`) as best-effort under Personal API Keys; report HTTP 403 permission limits transparently rather than retrying.
