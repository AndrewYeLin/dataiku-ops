# Verified `dataikuapi` Gotchas & Level-2 Fallback Rules

Consult this document when `decision-tree.yaml` routes to the Level-2 Fallback Ladder (`guarded-patch`) or when extending `dku-tool`.

## Critical SDK Asymmetries & Traps

1. **Full-Object `PUT` Overwrites**: `settings.save()`, `set_metadata()`, and `set_variables()` replace the entire server object. Always fetch fresh (`get_settings()` / `get_metadata()` / `get_variables()`), mutate in place, and save immediately. Prefer `project.update_variables(vars, type="standard"|"local")` for read-merge-PUT variable edits.
2. **`DSSRecipeSettings` Lacks `.get_raw()`**: Datasets, projects, scenarios, and connections expose `.get_raw()`. `DSSRecipeSettings` exposes `.data` (the full `PUT` dict `{"recipe": ..., "payload": ...}`) and `.get_recipe_raw_definition()` (`data["recipe"]`). Calling `.get_raw()` on a recipe raises `AttributeError`.
3. **`sql_query` vs. `sql_script` Recipe Asymmetry**:
   - `sql_query` returns base `DSSRecipeSettings`: read/write SQL with `.get_payload()` / `.set_payload()` (or `.str_payload`). Calling `.get_code()` raises `AttributeError`. `project.new_recipe("sql_query")` returns `SQLQueryRecipeCreator` (`.with_new_output(...)`, **no `.with_script()`**).
   - `sql_script` returns `CodeRecipeSettings`: read/write SQL with `.get_code()` / `.set_code()`. `project.new_recipe("sql_script")` returns `CodeRecipeCreator` (`.with_script(...)`, `.with_new_output_dataset(...)`).
   - `.create()` replaces deprecated `.build()` on recipe creators.
   - Accessing `.obj_payload` on ANY SQL/code recipe raises `JSONDecodeError`.
4. **Recipe Metadata Omissions**: `DSSRecipe.get_metadata()` does **not** return `label`, `description`, or `customFields` (`customFields` is unsupported on recipes). Use `recipe.get_settings().short_description` / `.description` + `.save()` for recipe prose, and avoid interleaving stale `set_metadata()` and `settings.save()` calls.
5. **`autodetect_settings()` Pitfalls**: Fails on `managed=True` datasets; ignores non-empty schemas unless cleared (`del settings.schema_columns[:]; settings.save()`); returns a **new `DSSDatasetSettings` object** in memory without persisting until you call `.save()` on the returned object.
6. **Dangerous Schema Defaults**: `RequiredSchemaUpdates.drop_and_recreate` defaults to `True`; `DSSSchemaPropagationRunBuilder` (`flow.new_schema_propagation()`) defaults `autoRebuild` to `True`. Override both to `False` unless explicitly intended.
7. **Cascade Deletion**: `dataset.delete()` deletes all downstream/associated recipes and analyses. Always inspect `dataset.get_usages()` first.
8. **Admin-Only vs. Personal API Key Endpoints**: `client.list_connections()`, `conn.get_settings()`, `client.get_global_variables()`, `client.get_general_settings()`, and `client.list_users()` require admin rights. Non-admin keys can call `client.get_own_user()`, `list_users_info()`, `list_groups_info()`, and `client.list_connections_names("all")` (handling HTTP 403 cleanly on `conn.get_info()`).
9. **Ad-Hoc SQL & Streaming**: Always call `q.verify()` after iterating `client.sql_query(...).iter_rows()` (otherwise mid-stream SQL/network failures vanish). Note `read_timestamp_without_timezone_as_string` defaults to `True`. Always close binary download streams (`with ... as fp:`, including `get_exported_bundle_archive_stream()` and `get_bundle_stream()`) and reuse a single `DSSClient` instance.
10. **Scenarios & In-Process Variables**: `scenario.run()` fires a `DSSTriggerFire` that concurrent runs can supersede/cancel (`scenario.run_and_wait()` waits directly). Updating project variables inside a running Python recipe does not refresh that recipe's already-loaded variable snapshot.
11. **Flow Graph & Data Quality Traversal**: Use `flow.get_graph().get_items_in_traversal_order(as_type="dict")` rather than `"object"` (which raises on unmapped node types alongside `RUNNABLE_IMPLICIT_RECIPE`). `DSSDataQualityRuleSet` has **no `get_rule()` method**—call `list_rules()` and filter by `id`/`name`.
12. **Deployer & Bundle Zip Quirks**: `DSSProjectDeployerProject` has **no `list_bundles()`/`get_bundle()`**—call `proj.get_status().get_bundles()`. Offline bundle `.zip` internal layouts vary by DSS version (`project_config/` prefix mirrors `DATA_DIR/config/projects/<KEY>/`), so always discover entries dynamically via `zipfile.ZipFile.namelist()`.
13. **DSS Version Matching & Version Deltas**:
    - **Baseline**: `SKILL.md` and `api-gotchas.md` target **DSS 14 (`/latest/`)**. When `dku-tool auth-check` or `project-digest` detects `< 14.0`, it emits `version_delta` pointing to the compact delta sheet (`references/versions/dss-13.md`, `dss-12.md`, or `dss-11.md`) and archived docs URL—zero overhead on DSS 14+.
    - **Major.Minor Alignment**: Pin `dataiku-api-client` to the server's `dssVersion` **major.minor** (`pip install "dataiku-api-client==<major>.<minor>.*"`).
    - **Built-in Gates**: `dssVersion` requires **DSS 10.0.5+**; Data Quality Rules (`get_data_quality_rules()`) require **DSS 12.6.0+** (`dku-tool` skips cleanly below 12.6); `dku-tool` falls back gracefully on legacy `list_*` calls without `as_type`.

## Level-2 Fallback Checklist

Any fallback Python script outside `dku-tool` must:
1. Run read-only probing (`dku-tool raw-get`) first to confirm exact live keys (including connection/version-dependent `params` keys).
2. Check `client.get_instance_info().node_type == "DESIGN"` before any flow write.
3. Capture a fresh SHA-256 snapshot before mutating and present a diff preview to the user before saving.
