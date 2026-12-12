# Platform Administration & Personal API Key Boundaries (P3)

`dku-tool` supports **Personal API Keys** across all `admin-*` commands. Non-admin endpoints execute normally; admin-gated endpoints degrade gracefully with a structured HTTP `403` permission explanation instead of crashing or retrying.

## 1. Personal API Key vs. Global Admin Access Matrix

| Command | Non-Admin Personal Key Endpoints | Admin / Specific-Permission Endpoints (Graceful 403) |
| :--- | :--- | :--- |
| **`admin-users`** | `client.get_own_user().get_settings()` (`--own`)<br>`client.list_users_info()`, `client.get_user(login).get_info()`<br>`client.list_groups_info()` | `client.list_users()`, `DSSUser.get_settings()`, `.get_activity()`, `client.list_groups()`, `get_group(name).get_definition()` (**Admin**) |
| **`admin-code-envs`** | `get_code_env(lang, name)` inspection & `.update_packages()` if user holds **`Create code envs` / `Manage all code envs`** | `client.list_code_envs()` (**Admin**); splits `DSSDesignCodeEnvSettings` vs `DSSAutomationCodeEnvSettings` (`data.get("versions") is not None`) |
| **`admin-plugins`** | `DSSPlugin.get_settings()`, `.list_usages()`, `.update_from_git()` if user holds **Admin or `Develop plugins`** on that plugin | `client.list_plugins()` (**Admin** marked in REST docs) |
| **`admin-connections`** | `client.list_connections_names("all")` + best-effort `conn.get_info()` (requires `detailsReadability`; omits `allow_write`) | `client.list_connections()` & `conn.get_settings()` (`allow_write`, `allow_managed_datasets`, `usable_by` — **Admin**) |
| **`admin-globals`** | Project-level `project.get_variables()` (via `project-digest`) | `client.get_global_variables()`, `client.get_general_settings()`, `client.get_licensing_status()` (**Admin**) |
| **`admin-logs`** | Job-level logs via `dku-tool inspect-object` / `run-job` (`DSSJob.get_log()`) | `client.list_logs()` & `client.get_log(name)` — **Admin-only instance logs**, truncated to last 1,000 lines |

## 2. Guardrailed P3 Mutations (`T3`)

Always check usages (`--usages`) and run `--dry-run [--plan-out <PLAN>]` before `--execute --confirm <TOKEN>` (or `dku-tool apply-plan --plan <PLAN> --confirm <TOKEN>`):

- **Update Code Env Packages**:
  ```bash
  dku-tool admin-code-envs --lang python --name py311_ml --update-packages --dry-run --plan-out ./plan.json --profile admin
  dku-tool admin-code-envs --lang python --name py311_ml --update-packages --execute --confirm py311_ml --profile admin
  # Or execute saved plan: dku-tool apply-plan --plan ./plan.json --confirm py311_ml --profile admin
  ```
- **Update Plugin from Git**:
  ```bash
  dku-tool admin-plugins --plugin my-plugin --update-from-git --git-url https://git.example.com/my-plugin.git --branch main --dry-run --plan-out ./plan.json --profile admin
  dku-tool admin-plugins --plugin my-plugin --update-from-git --git-url https://git.example.com/my-plugin.git --branch main --execute --confirm my-plugin --profile admin
  # Or execute saved plan: dku-tool apply-plan --plan ./plan.json --confirm my-plugin --profile admin
  ```

Both `--execute` and `apply-plan` calls trigger `"force_ask"` confirmation in Antigravity (`"ask"` in Claude Code).
