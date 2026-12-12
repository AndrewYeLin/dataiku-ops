# Dataiku Python API (`dataikuapi`) P1 Traversal, P2 Deployer/Bundles, and P3 Platform Admin Findings

**Prepared for**: `@cli-coder`, `@kb-designer`, `@coordinator` (`dataiku-ops`)  
**Companion Scope**: P0/P1 core `dataikuapi` hierarchy, SQL/virtualization layers, and metadata surfaces  
**Verified Official Sources**:
- Python API Reference: <https://developer.dataiku.com/latest/api-reference/python/index.html> (`project-deployer.html`, `api-deployer.html`, `users-groups.html`, `code-envs.html`, `plugins.html`, `connections.html`, `other-administration.html`, `flow.html`, `jobs.html`, `scenarios.html`, `data-quality.html`)
- REST API Reference: <https://doc.dataiku.com/dss/api/latest/rest/index.html>
- DSS Deployment & Admin Docs: <https://doc.dataiku.com/dss/latest/deployment/creating-bundles.html>, <https://doc.dataiku.com/dss/latest/deployment/deploying-bundles.html>, <https://doc.dataiku.com/dss/latest/deployment/manually-importing-bundles.html>, <https://doc.dataiku.com/dss/latest/operations/datadir.html>, <https://doc.dataiku.com/dss/latest/collaboration/git.html>
- Official Python Client Source: <https://github.com/dataiku/dataiku-api-client-python> (`dataikuapi/dssclient.py`, `dss/project.py`, `dss/projectdeployer.py`, `dss/apideployer.py`, `dss/admin.py`, `dss/plugin.py`, `dss/flow.py`, `dss/job.py`, `dss/scenario.py`, `dss/data_quality.py`)

---

## 1. P2: Project Bundles, Project Deployer & API Deployer

### 1.1 `DSSProject` Bundle Lifecycle APIs (`dataikuapi/dss/project.py`)

#### Design Node Bundle Export & Publish (Requires `WRITE_CONF` on project)
| Method | Exact Signature | Returns / Notes |
|---|---|---|
| `list_exported_bundles()` | `project.list_exported_bundles()` | `dict` (`GET /projects/{projectKey}/bundles/exported`), e.g. `{"bundles": [{"bundleId": "v1", "contentSummary": {}, "exportManifest": {}}]}` |
| `export_bundle(...)` | `project.export_bundle(bundle_id, release_notes=None, evaluate_project_standards_checks=True)` | JSON response (`PUT /projects/{projectKey}/bundles/exported/{bundleId}`) |
| `delete_exported_bundle(...)` | `project.delete_exported_bundle(bundle_id)` | JSON response (`DELETE /projects/{projectKey}/bundles/exported/{bundleId}`) |
| `get_exported_bundle_archive_stream(...)` | `project.get_exported_bundle_archive_stream(bundle_id)` | Raw HTTP stream (`_perform_raw` GET `.../archive`). **MUST close or use `with ... as fp:`!** |
| `download_exported_bundle_archive_to_file(...)` | `project.download_exported_bundle_archive_to_file(bundle_id, path)` | Streams chunks to `path` (or `/dev/stdout` if `"-"`) and closes stream |
| `publish_bundle(...)` | `project.publish_bundle(bundle_id, published_project_key=None)` | `dict` with `"publishedOn"`, `"publishedBy"`, `"publishedProjectKey"` (`POST /projects/{projectKey}/bundles/{bundleId}/publish`) |

#### Automation Node Bundle Import & Activation (Requires `ADMIN` on project)
| Method | Exact Signature | Returns / Notes |
|---|---|---|
| `list_imported_bundles()` | `project.list_imported_bundles()` | `dict` (`GET /projects/{projectKey}/bundles/imported`) |
| `import_bundle_from_archive(...)` | `project.import_bundle_from_archive(archive_path)` | Uses server-local `os.path.abspath(archive_path)` (`POST .../importFromArchive?archivePath=...`) |
| `import_bundle_from_stream(...)` | `project.import_bundle_from_stream(fp)` | Uploads binary zip file-like handle `fp` (`POST .../importFromStream`, `files={'file': fp}`) |
| `preload_bundle(...)` | `project.preload_bundle(bundle_id)` | Prepares code environments prior to activation (`POST .../imported/{bundleId}/actions/preload`) |
| `activate_bundle(...)` | `project.activate_bundle(bundle_id, scenarios_to_enable=None)` | `scenarios_to_enable` is `dict[str, bool]` -> JSON key `"scenariosActiveOnActivation"`. Returns report `dict` with error/warning messages. |
| `delete_imported_bundle(...)` | `project.delete_imported_bundle(bundle_id)` | Deletes an imported bundle on Automation node |
| Test Scenario Reports | `project.get_last_test_scenario_runs_report(bundle_id=None)` / `project.get_last_test_scenario_runs_html_report(bundle_id=None)` | Returns `requests.models.Response` (JUnit XML / HTML); close response or read `.content` |

> **Note on creating a brand-new Automation project from a bundle**: REST exposes `POST /projectsFromBundle/{?projectFolderId}` and `POST /projectsFromBundle/fromArchive{?archivePath,projectFolderId}`, whereas `DSSProject.import_bundle_*()` targets an already-existing project key (`project.py`). Also note Automation nodes preserve existing scenario active states and local scenarios/notebooks unless a bundle contains a scenario with the same ID (<https://doc.dataiku.com/dss/latest/deployment/manually-importing-bundles.html>).

---

### 1.2 `DSSProjectDeployer` (`client.get_projectdeployer()`) (`dataikuapi/dss/projectdeployer.py`)

Verified URL: <https://developer.dataiku.com/latest/api-reference/python/project-deployer.html>

- **Top-level (`DSSProjectDeployer`)**:
  - `list_deployments(as_objects=True)` -> `list[DSSProjectDeployerDeployment]` or `list[dict]` (REST: `READ` on infra & published project)
  - `get_deployment(deployment_id)` -> `DSSProjectDeployerDeployment`
  - `create_deployment(deployment_id, project_key, infra_id, bundle_id, deployed_project_key=None, project_folder_id=None, ignore_warnings=False)` -> `DSSProjectDeployerDeployment` (does NOT start deployment; call `.start_update()` afterward; requires `DEPLOY` on infra & published project)
  - `list_stages()` -> `list[dict]` (`id`, `desc`)
  - `list_infras(as_objects=True)` / `get_infra(infra_id)` / `create_infra(infra_id, stage, govern_check_policy="NO_CHECK")` (`create_infra` requires Deployer `ADMIN`)
  - `list_projects(as_objects=True)` / `get_project(project_key)` / `create_project(project_key)` (`create_project` requires global `mayCreatePublishedProjects`)
  - `upload_bundle(fp, project_key=None)` (uploads zip archive to `/project-deployer/projects/bundles`)

- **Published Project (`DSSProjectDeployerProject`) — CRITICAL METHOD GOTCHA**:
  - **Does NOT have `list_bundles()` or `get_bundle()`!**
  - To list published bundles: call **`proj.get_status().get_bundles()`** (`DSSProjectDeployerProjectStatus.get_bundles()`, which returns `self.light_status["packages"]` — each a dict with `"id"`).
  - Other `DSSProjectDeployerProjectStatus` methods: `.get_deployments(infra_id=None)`, `.get_infras()`, `.get_raw()`.
  - Other `DSSProjectDeployerProject` methods: `.id` (`str`), `.get_settings()` -> `DSSProjectDeployerProjectSettings` (`.get_raw()`, `.save()`), `.delete_bundle(bundle_id)`, `.get_bundle_stream(bundle_id)` (**must close / `with`!**), `.download_bundle_to_file(bundle_id, path)`, `.get_project_standards_report(bundle_id, as_type="object")`, `.delete()`.

- **Deployment (`DSSProjectDeployerDeployment`)**:
  - `get_status()` -> `DSSProjectDeployerDeploymentStatus`:
    - `.get_light()` (summary dict) / `.get_heavy()` (full status dict)
    - `.get_health()` -> `"UNKNOWN" | "ERROR" | "WARNING" | "HEALTHY" | "UNHEALTHY" | "OUT_OF_SYNC"`
    - `.get_health_messages()` -> `dict` (`"messages"` list with `severity`, `isFatal`, `code`, `title`, `message`, `details`)
  - `get_settings()` -> `DSSProjectDeployerDeploymentSettings`:
    - `.bundle_id` (getter & setter), `.published_project_key` (read-only property), `.get_raw()`, `.save(ignore_warnings=False)`
  - `start_update()` -> `DSSFuture` (`.wait_for_result()` to await deployment rollout; requires `DEPLOY` on infra & published project)
  - `get_governance_status(bundle_id="")`, `get_testing_status(bundle_id=None, automation_node_id=None)`, `run_test_scenarios(automation_node_id=None)`, `list_updates()`, `get_update(timestamp=None)`, `delete()` (only after disabled and updated).

- **Infra (`DSSProjectDeployerInfra`)**:
  - `.id`, `.get_status()` -> `DSSProjectDeployerInfraStatus` (`.get_deployments()`, `.get_raw()`), `.get_settings()` -> `DSSProjectDeployerInfraSettings` (`.get_raw()`, `.save()`), `.delete()`, `.generate_personal_api_key(label, description, for_user=None)` (creating for another user requires admin permission on the automation nodes).

---

### 1.3 `DSSAPIDeployer` (`client.get_apideployer()`) (`dataikuapi/dss/apideployer.py`)

Verified URL: <https://developer.dataiku.com/latest/api-reference/python/api-deployer.html>

- **Top-level (`DSSAPIDeployer`)**:
  - `list_deployments(as_objects=True)` / `get_deployment(deployment_id)` / `create_deployment(deployment_id, service_id, infra_id, version, endpoint_id=None, ignore_warnings=False, authorizations_to_query_through_deployer=None)`
  - `list_stages()` / `list_infras(as_objects=True)` / `get_infra(infra_id)` / `create_infra(infra_id, stage, type, govern_check_policy="NO_CHECK")`
  - `list_services(as_objects=True)` / `get_service(service_id)` / `create_service(service_id)`
- **Service (`DSSAPIDeployerService`)**:
  - `.id`, `.get_status()` -> `DSSAPIDeployerServiceStatus` (`.get_versions()` returning `light_status["packages"]`, `.get_deployments(infra_id=None)`, `.get_raw()`), `.import_version(fp)`, `.get_settings()`, `.delete_version(version)`, `.get_version_stream(version_id)`, `.download_version_to_file(version_id, path)`, `.delete()`.
- **Deployment (`DSSAPIDeployerDeployment`)**:
  - `.get_status()` -> `DSSAPIDeployerDeploymentStatus` (`.get_light()`, `.get_heavy()`, `.get_service_urls()`, `.get_health()`, `.get_health_messages()`)
  - `.get_settings()` -> `DSSAPIDeployerDeploymentSettings` (`.set_enabled(bool)`, `.set_single_version(version)`, `.get_raw()`, `.save(ignore_warnings=False)`)
  - `.start_update()` -> `DSSFuture`, `.get_open_api()`, `.run_test_queries(endpoint_id=None, test_queries=None)`, `.run_queries(queries, endpoint_id=None, adapt_query_for_infra_type=True)`, `.list_updates()`, `.get_update(timestamp=None)`, `.delete(disable_first=False, ignore_pre_delete_errors=False)`.
- **Infra (`DSSAPIDeployerInfra`)**:
  - `.get_status()`, `.get_settings()` (`.get_type()`, `.add_apinode(url, api_key, graphite_prefix=None)`, `.remove_apinode(node_url)`, `.get_raw()`, `.save()`), `.delete()`.

---

### 1.4 Offline Bundle Archive (`.zip`) Internal Layout (Verified vs Version-Dependent)

**Critical Documentation Fact**: Dataiku's official documentation (<https://doc.dataiku.com/dss/latest/deployment/creating-bundles.html#bundle-contents>) documents the **conceptual** contents of a bundle `.zip` archive (metadata snapshot: project settings, notebooks, analyses, recipes, scenarios, datasets/models/folders/MES metadata, project shared code — NOT global shared code; plus optional static dataset/model/folder data), **not** an official normative internal file-path specification.

What IS verified from official DSS docs (`datadir.html`, REST `/bundles/exported`) and official Dataiker responses on Dataiku Community (`discussion/25141`, `discussion/832`):
1. **`project_config/` prefix mirrors `<DATA_DIR>/config/projects/<PROJECT_KEY>/`**:
   - Dataiku Community Staff (`discussion/25141`) explicitly verifies that bundle zip archives contain `project_config/lib/external-libraries.json` (matching `DATADIR/config/projects/<KEY>/lib/external-libraries.json`).
   - Backend/export config files documented on Dataiku Community include `variables.json` (`config/projects/<KEY>/variables.json`, `discussion/832`), `params.json`, `recipes/`, `datasets/`, `lib/python`, `scenarios/`, etc.
2. **REST bundle metadata concepts**:
   - `GET /projects/{projectKey}/bundles/exported` returns `"bundleId"`, `"contentSummary"`, and `"exportManifest"`.
3. **Version-dependent / unstandardized paths inside `.zip`**:
   - Exact root manifest filenames (e.g., whether root holds a bundle descriptor JSON, `bundle_info.json`, or `export-manifest.json`), exact Flow zone/wiki serialization filenames (`flow_zones`, `zones/`, `wiki/`), and optional data payload directory names depend on DSS version and export options!

> **Design Requirement for `dku-tool bundle-inspect` & `bundle-diff` (for `@cli-coder`)**:  
> **Never hardcode a single fixed manifest path like `bundle.json`!** Always inspect `zipfile.ZipFile.namelist()` dynamically:
> - Inspect top-level `*.json` entries (root manifests containing keys like `bundleId`, `projectKey`, `exportManifest`, `contentSummary`, `includedDatasets`, etc.).
> - Detect the project config root prefix (`project_config/` if present, else fallback to zip root for raw project export zips).
> - Locate `params.json`, `variables.json`, `datasets/*.json`, `recipes/*`, `scenarios/*.json`, `lib/**` (including `external-libraries.json`), `wiki/**`, and zone config files by suffix/glob matching inside the archive, and flag extra non-config folders as bundled static data/models/folders.

---

## 2. P3: Platform Administration & Personal API Key Boundaries

All endpoints verified against `dataikuapi/dssclient.py`, `dataikuapi/dss/admin.py`, `dataikuapi/dss/plugin.py`, and <https://doc.dataiku.com/dss/api/latest/rest/index.html>.

### 2.1 Non-Admin Personal API Key vs Admin-Only Access Matrix

| Domain | Works WITHOUT Global Admin (Personal API Key) | Requires Global Admin / Specific Global Permission (Must Handle 403 Gracefully) |
|---|---|---|
| **Identity & Auth** | `client.get_auth_info(with_secrets=False)`<br>`client.get_instance_info()` (`node_id`, `node_name`, `node_type`) | `client.get_global_usage_summary(with_per_project=False)` (uses `/admin/monitoring/...`) |
| **Users & Groups** | `client.get_own_user()` -> `DSSOwnUser.get_settings()` (`GET/PUT /current-user`)<br>`client.list_users_info()` (`GET /users` -> `list[DSSUserInfo]`)<br>`client.get_user(login).get_info()` (`GET /users/{login}` -> `DSSUserInfo`)<br>`client.list_groups_info()` (`GET /groups` -> `list[DSSGroupInfo]`) | `client.list_users(as_objects=False, include_settings=False)` (**Admin**)<br>`client.get_user(login).get_settings()` / `.get_activity()` (**Admin**)<br>`client.create_user(...)`, `create_users()`, `edit_users()`, `delete_users()` (**Admin**)<br>`client.list_users_activity()`, `client.get_authorization_matrix()` (**Admin**)<br>`client.list_groups()`, `client.create_group(...)`, `get_group(name).get_definition()` / `.set_definition()` / `.delete()` (**Admin**)<br>`DSSUser.get_client_as()` (Impersonation, **Admin**) |
| **API Keys** | `client.list_personal_api_keys(as_type='listitems')` (own keys)<br>`client.get_personal_api_key(id)`, `create_personal_api_key(...)` | `client.list_all_personal_api_keys()`, `create_personal_api_key_for_user(...)` (**Admin**)<br>`client.list_global_api_keys()`, `create_global_api_key(...)` (**Admin**) |
| **Connections** | `client.list_connections_names("all")` (`GET /connections/get-names`)<br>`client.get_connection(name).get_info(contextual_project_key=None)` (requires `detailsReadability`; returns `DSSConnectionInfo`: `get_type()`, `get_params()`, `get_resolved_params()`, `get_credential_mode()` — **no** `allow_write`/`allow_managed_datasets`) | `client.list_connections(as_type="dictitems")` (`GET /admin/connections/`, **Admin**)<br>`client.create_connection(...)`, `conn.delete()` (**Admin**)<br>`conn.get_settings()` -> `DSSConnectionSettings` (`allow_write`, `allow_managed_datasets`, `allow_managed_folders`, `allow_knowledge_banks`, `details_readability`, `usable_by`, `set_usability()`, `.save()` — **Admin**) |
| **Code Envs** | `client.create_code_env(...)`, `get_code_env(lang, name).get_settings()`, `.update_packages(...)`, `.set_jupyter_support(...)` require **`Create code envs` or `Manage all code envs`** permission (and REST docs note `/admin/code-envs` endpoints require **Admin** / code-env permissions) | `client.list_code_envs(as_objects=False)` (REST: `ADMIN`), `DSSCodeEnv.delete()` (**`Manage all code envs`**), `DSSCodeEnv.update_images()` (**Admin**) |
| **Plugins** | `DSSPlugin` methods (`get_settings()`, `get_project_settings(project_key)`, `create_code_env()`, `update_code_env()`, `update_from_zip()`, `update_from_store()`, `update_from_git()`, `list_usages(project_key=None)`, `delete()`) accept **DSS Admin OR `Develop plugins` / plugin-admin** on that plugin | `client.list_plugins()` (`GET /plugins/` marked `ADMIN` in REST docs; `dssclient.py` calls `/plugins/`), `install_plugin_from_archive/store/git()` |
| **Globals, Settings, Logs, License** | Project variables: `project.get_variables()` (`READ_CONF` on project) | `client.get_global_variables()` -> `DSSInstanceVariables` (**Admin**)<br>`client.get_general_settings()` -> `DSSGeneralSettings` (**Admin**)<br>`client.get_licensing_status()` (`GET /admin/licensing/status`, REST: **Admin**)<br>`client.list_logs()` / `client.get_log(name)` (`GET /admin/logs/...`, **Admin**; returns **instance** logs limited to last 1,000 lines, NOT job logs!) |
| **Deployers** | `DSSProjectDeployer` / `DSSAPIDeployer` read/deploy calls filtered by per-project & per-infra `READ`/`DEPLOY` permissions | Creating infras (`create_infra`), creating published projects (`mayCreatePublishedProjects`), multi-node key generation for other users (**Admin**) |

### 2.2 Important Class Details for P3 Modules

1. **`DSSUserSettings` vs `DSSOwnUserSettings`** (`admin.py`):
   - `DSSOwnUser.get_settings()` calls `GET /current-user` (safe for Personal API keys; exposes `.user_properties`, `.add_secret()`, `.set_basic_connection_credential()`, `.get_raw()`, `.save()`).
   - `DSSUser.get_settings()` calls `GET /admin/users/{login}` (Admin-only; adds `.admin_properties`, `.enabled`, `.creation_date`, `.preferences`).
2. **`DSSCodeEnv` Design vs Automation Settings Split** (`admin.py`):
   - `codeenv = client.get_code_env(env_lang, env_name)` (`env_lang` is `"PYTHON"` or `"R"`).
   - `codeenv.get_settings()` checks `if data.get("versions", None) is not None:` -> returns **`DSSAutomationCodeEnvSettings`** (on Automation node; call `.get_version(version_id=None)` -> `DSSAutomationCodeEnvVersionSettings` to edit packages), else **`DSSDesignCodeEnvSettings`** (directly inherits `DSSCodeEnvPackageListBearer`: `.get_required_packages(as_list=False)`, `.set_required_packages(*packages)`, `.get_required_conda_spec()`, `.set_required_conda_spec()`).
   - Action methods: `codeenv.update_packages(force_rebuild_env=False, version=None, wait=True)` (returns message dict or `DSSFuture` if `wait=False`), `codeenv.list_usages()`, `codeenv.get_version_for_project(project_key)`, `codeenv.list_logs()`, `codeenv.get_log(log_name)`.
3. **`DSSPlugin` Details** (`plugin.py`):
   - `plugin = client.get_plugin(plugin_id)`
   - `plugin.get_settings()` -> `DSSPluginSettings` (`.set_code_env(name)`, `.list_parameter_sets()`, `.get_parameter_set(name)`, `.get_raw()`, `.save()`)
   - `plugin.list_usages(project_key=None)` -> `DSSPluginUsages` (`.usages` -> `list[DSSPluginUsage]`, `.missing_types`, `.maybe_used()`)
   - `plugin.update_from_git(repository_url, checkout="master", subpath=None)` (returns future/result)
4. **`DSSGlobalUsageSummary` Properties** (`admin.py`):
   - `.raw`, `.projects_count`, `.total_datasets_count`, `.total_recipes_count`, `.total_jupyter_notebooks_count`, `.total_sql_notebooks_count`, `.total_scenarios_count`, `.total_active_with_trigger_scenarios_count`.

---

## 3. P1: Exact Traversal, Jobs, Scenarios & Data Quality Details

### 3.1 `DSSProjectFlowGraph` (`project.get_flow().get_graph()`, `dataikuapi/dss/flow.py`)

Verified exact source of `DSSProjectFlowGraph`:
- **Raw attributes**:
  - `graph.data`: raw JSON returned by `GET /projects/{projectKey}/flow/graph/`
  - `graph.nodes`: `dict[str, dict]` (`data["nodes"]`), mapping node reference key -> node dict
- **Node dict structure** (used directly in `flow.py`):
  - `"type"`: `"COMPUTABLE_DATASET"`, `"COMPUTABLE_FOLDER"`, `"COMPUTABLE_SAVED_MODEL"`, `"COMPUTABLE_STREAMING_ENDPOINT"`, `"COMPUTABLE_RETRIEVABLE_KNOWLEDGE"`, `"RUNNABLE_RECIPE"`, `"RUNNABLE_LABELING_TASK"`, `"RUNNABLE_IMPLICIT_RECIPE"` (and note docstring also mentions `DSSModelEvaluationStore`)
  - `"ref"`: `str` (dataset/folder/recipe identifier)
  - `"predecessors"`: `list[str]` (node keys in `self.nodes`)
  - `"successors"`: `list[str]` (node keys in `self.nodes`)
- **Verified methods** (`as_type="dict"` or `"object"` / `"objects"`):
  - `get_source_computables(as_type="dict")` -> nodes with `len(node["predecessors"]) == 0` and `node["type"].startswith("COMPUTABLE")`
  - `get_source_recipes(as_type="dict")` -> nodes with `len(node["predecessors"]) == 0` and `node["type"] == "RUNNABLE_RECIPE"`
  - `get_source_datasets()` -> `list[DSSDataset]`
  - `get_successor_recipes(node, as_type="dict")` -> accepts `str` or `DSSDataset`
  - `get_successor_computables(node, as_type="dict")` -> accepts `str` or `DSSRecipe`
  - `get_items_in_traversal_order(as_type="dict")` -> left-to-right DFS order across computables/recipes. **Subtlety**: `_convert_nodes_list` filters out `RUNNABLE_IMPLICIT_RECIPE` ONLY when `as_type in ("object", "objects")`, and raises `Exception("unsupported node type: ...")` if an unmapped node type (such as `COMPUTABLE_MODEL_EVALUATION_STORE` if present) is converted to `"object"`! Treat `as_type="dict"` as safer for generic CLI graph inspection.

### 3.2 `JobDefinitionBuilder` & `DSSJob` (`project.py`, `job.py`)

- `jb = project.new_job(job_type="NON_RECURSIVE_FORCED_BUILD")` (or `project.new_job_definition_builder(...)`)
  - `jb.with_type(job_type)` — `RECURSIVE_BUILD`, `NON_RECURSIVE_FORCED_BUILD`, `RECURSIVE_FORCED_BUILD`, `RECURSIVE_MISSING_ONLY_BUILD`
  - `jb.with_output(name, object_type=None, object_project_key=None, partition=None)` — `object_type`: `"DATASET"`, `"MANAGED_FOLDER"`, `"SAVED_MODEL"`, `"STREAMING_ENDPOINT"`, `"KNOWLEDGE_BANK"`
  - `jb.with_refresh_metastore(bool)`
  - `jb.with_auto_update_schema_before_each_recipe_run(bool)` (defaults to `False`)
  - `jb.get_definition()` -> `dict`
  - `jb.start()` -> `DSSJob` | `jb.start_and_wait(no_fail=False)` -> `DSSJob` (wraps `DSSJobWaiter(job).wait(no_fail)`)
- `DSSJob`:
  - `job.get_status()` -> `dict` (completion state checked at `status.get("baseStatus", {}).get("state", "")` in `{"DONE", "ABORTED", "FAILED"}`)
  - `job.get_log(activity=None)` -> `str` (job execution log, distinct from `client.get_log()`!)
  - `job.abort()` -> `dict`
- `project.list_jobs(as_type="listitems")` / `project.list_running_jobs(as_type="listitems", all_users=True)` -> `list[DSSJobListItem]` (`.project_key`, `.job_id`, `.start_time`, `.end_time`, `.to_job()`) or `dict`.

### 3.3 `DSSScenario` & Run Details (`scenario.py`)

- `scenario.get_status()` -> `DSSScenarioStatus` (`.running`, `.next_run`, `.get_raw()`)
- `scenario.get_settings()` -> `StepBasedScenarioSettings` (`data["type"] == "step_based"`) or `PythonScriptBasedScenarioSettings` (else):
  - `StepBasedScenarioSettings.raw_steps` -> `self.data["params"]["steps"]` (`list[dict]` with `"id"`, `"name"`, `"type"`, `"params"`)
  - `PythonScriptBasedScenarioSettings.code` (getter/setter; `.save()` writes both scenario JSON + `/payload`)
  - Base `DSSScenarioSettings`: `.get_raw()`, `.active` (bool), `.run_as`, `.effective_run_as`, `.raw_triggers`, `.raw_reporters`, trigger helpers (`add_periodic_trigger`, `add_hourly_trigger`, `add_daily_trigger`, `add_monthly_trigger`), `.save()`.
- Run queries & details:
  - `scenario.get_last_runs(limit=10, only_finished_runs=False)` -> `list[DSSScenarioRun]`
  - `scenario.get_runs_by_date(from_date, to_date=...)` -> `list[DSSScenarioRun]`
  - `scenario.get_last_finished_run()` / `get_last_successful_run()` / `get_current_run()` / `get_run(run_id)`
  - `run.get_details()` -> `DSSScenarioRunDetails(dict)`: `.steps` (`list[DSSStepRunDetails]`), `.last_step`, `.first_error_details`
  - `step` (`DSSStepRunDetails`): `.outcome` (`SUCCESS`, `WARNING`, `FAILED`, `ABORTED`), `.job_ids`, `.first_error_details`.

### 3.4 `DSSDataQualityRuleSet` (`dataset.get_data_quality_rules()`, `data_quality.py`)

- **Important**: `DSSDataQualityRuleSet` does **NOT** implement `get_rule()`! Use `list_rules(as_type="objects"|"dict")` and filter by `id`/`name`.
- Verified `DSSDataQualityRuleSet` methods:
  - `list_rules(as_type="objects")` -> `list[DSSDataQualityRule]` or `list[dict]` (`self.ruleset["checks"]`)
  - `create_rule(config)` -> `DSSDataQualityRule` (`POST .../data-quality/rules`)
  - `compute_rules(partition="NP")` -> `DSSFuture`
  - `get_status()` -> `str`
  - `get_status_by_partition(include_all_partitions=False)` -> `dict`
  - `get_partitions_status(partitions="NP")` -> `dict`
  - `get_last_rules_results(partition="NP")` -> `list[DSSDataQualityRuleResult]`
  - `get_rules_history(min_timestamp=None, max_timestamp=None, results_per_page=10000, page=0, rule_ids=None)`
- Verified `DSSDataQualityRule` methods:
  - `.id`, `.name`, `.get_raw()`, `.compute(partition="NP")` -> `DSSFuture`, `.save()`, `.delete()`, `.get_last_result(partition="NP")` -> `DSSDataQualityRuleResult | None`
- Verified `DSSDataQualityRuleResult` properties:
  - `.id`, `.name`, `.outcome`, `.message`, `.compute_date`, `.run_origin`, `.partition`, `.get_raw()`.
