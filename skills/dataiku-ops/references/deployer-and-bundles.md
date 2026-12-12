# Deployer & Bundle Playbook (P2)

Supports both **offline `.zip` Dataiku bundle archives** (no DSS connection required) and **live DSS bundle / Deployer APIs** (`DESIGN`, `AUTOMATION`, and `DEPLOYER` nodes).

## 1. Offline `.zip` Bundle Inspection & Diff (`bundle-inspect`, `bundle-diff`)

Dataiku documents bundle zip contents conceptually rather than a single normative internal manifest filename across DSS versions. `dku-tool` therefore scans `zipfile.ZipFile.namelist()` dynamically instead of assuming a hardcoded `bundle.json`:

- Inspects root `*.json` descriptors (`bundleId`, `projectKey`, `exportManifest`, `contentSummary`, etc.).
- Detects config prefix (`project_config/`, mirroring `DATA_DIR/config/projects/<KEY>/`, or root fallback).
- Indexes `params.json`, `variables.json`, `datasets/`, `recipes/`, `scenarios/`, `lib/` (e.g., `external-libraries.json`), `wiki/`, flow zones, and any bundled static data/model/folder payload directories.

```bash
dku-tool bundle-inspect --bundle-zip ./FIN_CORE_v4.zip --format md
dku-tool bundle-diff --old-zip ./FIN_CORE_v3.zip --new-zip ./FIN_CORE_v4.zip --format md
```

## 2. Live Project Bundles (`DESIGN` & `AUTOMATION`)

| Action | Node | Verified `dataikuapi` Method | CLI Command & Tier |
| :--- | :--- | :--- | :--- |
| **List bundles** | `DESIGN` / `AUTOMATION` | `project.list_exported_bundles()` / `project.list_imported_bundles()` | `dku-tool bundle-list --project <KEY> [--source exported\|imported\|all]` (**T0**) |
| **Export & download** | `DESIGN` (`WRITE_CONF`) | `project.export_bundle(bundle_id, ...)` + `download_exported_bundle_archive_to_file()` (or closed `get_exported_bundle_archive_stream()`) | `dku-tool bundle-export --project <KEY> --bundle-id <ID> [--out-zip <PATH>] (--dry-run [--plan-out <PLAN>] \| --execute)` (**T2**) |
| **Import & preload** | `AUTOMATION` (`ADMIN`) | `project.import_bundle_from_stream(fp)` (local `.zip`) or `import_bundle_from_archive(path)` (server-local); optional `project.preload_bundle(bundle_id)` | `dku-tool bundle-import --project <KEY> (--bundle-zip <PATH> \| --bundle-id <ID>) [--preload] (--dry-run [--plan-out <PLAN>] \| --execute)` (**T2**) |
| **Activate bundle** | `AUTOMATION` (`ADMIN`) | `project.activate_bundle(bundle_id, scenarios_to_enable=...)` | `dku-tool bundle-activate --project <KEY> --bundle-id <ID> (--dry-run [--plan-out <PLAN>] \| --execute --confirm <KEY>:<ID>)` (**T3**) |

> **Automation Node Caveats**:
> - `project.import_bundle_*()` targets an **existing** project key on the Automation node (creating a brand-new Automation project from a bundle uses REST `/projectsFromBundle`).
> - Importing preserves existing Automation scenario active states and node-local scenarios/notebooks unless overwritten by matching IDs.
> - Pair `--preload` when a bundle updates Python/R code environments before live activation.
> - Any `--plan-out <PLAN>` output from `bundle-export`, `bundle-import`, `bundle-activate`, or `deployer-update` can be executed via `dku-tool apply-plan --plan <PLAN> [--confirm <TOKEN>]`.

## 3. Live `DSSProjectDeployer` & `DSSAPIDeployer` (`DEPLOYER` Node)

1. **Critical `DSSProjectDeployerProject` Gotcha**: `proj = deployer.get_project(key)` has **NO `list_bundles()` or `get_bundle()` method**. List published bundles via **`proj.get_status().get_bundles()`** (`light_status["packages"]`).
2. **Project Deployer Status**: `dku-tool deployer-status [--kind project|api|all]` inspects `DSSProjectDeployer` (`list_deployments`, `get_status().get_health()` & `.get_health_messages()`, `list_infras`) and `DSSAPIDeployer` (`list_services`, `service.get_status().get_versions()`, `list_deployments`, `get_service_urls()`).
3. **Deployment Rollout (`T3`)**: `dku-tool deployer-update --deployment <ID> --bundle-id <ID> [--kind project|api]` supports `--dry-run [--plan-out <PLAN>]` before `--execute --confirm <ID>` (or `apply-plan --plan <PLAN> --confirm <ID>`):
   - Project Deployer: updates `settings = deployment.get_settings(); settings.bundle_id = ...; settings.save()`, then awaits `deployment.start_update().wait_for_result()`.
   - API Deployer: calls `settings.set_single_version(version); settings.save()`, then awaits `deployment.start_update().wait_for_result()`.
   - Always check `deployment.get_status().get_health()` and `.get_health_messages()` post-update.
