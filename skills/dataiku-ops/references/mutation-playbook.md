# Safe Mutation Playbook (`dataikuapi`)

Every state change follows a deterministic read -> invariant -> diff -> confirm -> apply -> verify cycle.

## Pre-Flight & Risk Tiers

- **T0 (Read-Only)**: `discover`, `auth-check`, `project-digest`, `inspect-object`, `explain-sql-mode`, `raw-get`, `lineage`, `sql-check`, `audit-kb`, `bundle-inspect`, `bundle-diff`, `bundle-list`, `deployer-status`, read-only `admin-*`.
- **T1 (Docs & Tags)**: `patch-metadata`, `patch-recipe-docs`, `patch-wiki`, `$DKU_KB_ROOT` ADRs.
- **T2 (Flow, Code, Schema & Bundle Transfer)**: `set-sql-payload`, `set-recipe-code`, `set-virtualizable`, `patch-schema`, `patch-settings`, `autodetect-schema`, `propagate-schema`, `update-variables`, `run-job` (`NON_RECURSIVE_*`, `RECURSIVE_BUILD`, scenarios), `bundle-export`, `bundle-import`.
- **T3 (Destructive / Production Rollout / Platform Rebuild)**: `delete-dataset`, `delete-recipe`, `clear-dataset`, `drop_and_recreate=True` (`--confirm-destructive <KEY>:<TARGET>`), `RECURSIVE_FORCED_BUILD`, `bundle-activate` (`--confirm <KEY>:<BUNDLE_ID>`), `deployer-update` (`--confirm <DEPLOYMENT_ID>`), `admin-code-envs --update-packages` (`--confirm <ENV>`), `admin-plugins --update-from-git` (`--confirm <ID>`). Triggers `"force_ask"` in Antigravity (mapped to `"ask"` in Claude Code).

## Mandatory Guardrails

1. **Node Role Gate**: Verify `client.get_instance_info().node_type == "DESIGN"` before authoring dataset/recipe/flow/wiki changes. On `"AUTOMATION"` or `"DEPLOYER"`, limit changes to approved bundle/deployment/scenario/local-variable workflows.
2. **Snapshot-Locked Full-Object `PUT`**:
   - Datasets, Projects, Scenarios, Connections use `settings.get_raw()` (reference, not copy).
   - **Recipes (`DSSRecipeSettings`) use `settings.data` / `settings.get_recipe_raw_definition()`** — `.get_raw()` does not exist on recipes.
   - `diff-plan` computes a SHA-256 hash of the live payload; `apply-plan` re-fetches and aborts if a UI edit changed the object since `diff-plan`.
   - Mutate only the targeted field in place so undocumented DSS attributes remain intact.
3. **Recipe Docs vs. Metadata Split**:
   - Dataset/Project `shortDesc` and `description` live on `get_metadata()` and `get_settings()`.
   - **Recipe `shortDesc` and `description` live ONLY on `recipe.get_settings()`** (`recipe.get_metadata()` omits `label`, `description`, `customFields`).
   - Commit either `set_metadata()` or `settings.save()` separately and re-fetch before the next edit.
4. **Schema Propagation & External Autodetect**:
   - Always preview `recipe.compute_schema_updates()` first; force `updates.drop_and_recreate = False` (default is `True`!) and `flow.new_schema_propagation(...).set_auto_rebuild(False)` (default is `True`!) unless explicitly authorized and permitted by invariants.
   - `autodetect_settings()` works ONLY on external datasets (`managed=False`), only populates empty schemas (clear `del settings.schema_columns[:]; settings.save()` first on refreshes), and **returns a new `DSSDatasetSettings` object that must be saved with `.save()`**.
5. **Cascade Deletion Check (`T3`)**:
   - `dataset.delete()` deletes all associated recipes and analyses. Always inspect `dataset.get_usages()` and `lineage --usages` before proposing deletion, and explicitly verify `drop_data` semantics.
6. **Best-Effort Connection Probing**:
   - `allowWrite` / `allowManagedDatasets` live on admin-only `DSSConnectionSettings` (`conn.get_settings()`), and `conn.get_info()` is `detailsReadability`-gated. Treat capability inspection as best-effort under Personal API Keys; handle HTTP 403 gracefully.

## Column `maxLength` (`varchar`) & Schema Edits (`patch-schema`)

Dataiku stores `varchar` column length inside `schema["columns"][i]["maxLength"]` alongside `"type": "string"`.

- **Command**: Run `dku-tool diff-plan --project <KEY> --op patch-schema --target <DATASET> --set column=<COL> --set maxLength=<INT> [--set type=<STR>] [--set comment=<STR>] --out <plan.json>` (or `--patch-file` with `{"column": "...", "maxLength": 200}` / `{"columns": [...]}`).
- **Snapshot & Apply**: `diff-plan` hashes both live `settings` and `schema` (`{"settings": ds_raw, "schema": ds.get_schema()}`) and includes downstream `lineage` (`depth=2`). `apply-plan` sets `"userModified": true` on the schema dict, calls `ds.set_schema(new_schema)`, and re-fetches `ds.get_schema()` to confirm the saved column attributes.
- **Physical SQL Table & Manual DDL Caveat**: Updating Dataiku schema metadata does **not** automatically run `ALTER TABLE` on existing physical SQL tables and does **not** rewrite `tableCreationMode="manual"` DDL in `params`:
  - `managed=True, tableCreationMode="manual"`: also update custom DDL via `patch-settings` and run `ALTER TABLE` on the database if the table already exists.
  - `managed=True, tableCreationMode="auto"`: existing physical tables require a manual `ALTER TABLE` on the database or an explicit Tier-3 rebuild.
  - `managed=False`: external database column lengths are managed outside DSS.
- **Downstream Impact**: Review the downstream `lineage` in `diff-plan` and run `propagate-schema` (`drop_and_recreate=False`) if downstream recipes/datasets must adopt the updated column definition.
