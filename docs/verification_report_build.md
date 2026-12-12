# Build Verification Report (`dataiku-ops`)

**Target**: `dataiku-ops/` (`dku-tool` CLI, `hook_gate.py`, Antigravity + Claude Code plugin/skill/trees/playbooks, and unit tests)  
**Verified Against**:
- Live command execution on Python 3.14.7 (`unittest`, `python -m dku_tool`, `hook_gate.py`)
- Official `dataiku/dataiku-api-client-python` (`master` branch): `dataset.py`, `flow.py`, `wiki.py`, `scenario.py`, `admin.py`, `projectdeployer.py`, `recipe.py`
- Reference specs: [api_p1_deployer_admin_findings.md](./api_p1_deployer_admin_findings.md)

---

## Final Verdict: **PASS (35/35 Tests Passing, Holistic Skill/YAML Parity & `allowed_write_node_types` Verified, Linux-Portable)**

Every code, SDK-fidelity, YAML schema unification, Risk Tier parity, `SKILL.md` budget, `allowed_write_node_types` enforcement, `hook_gate.py`, dual `AND`-gate check, DSS version-check, and portability check has passed after all edits.

*(Note: `dataiku-api-client` was not installed in the test environment, so runtime checks use faithful fake SDK objects in `tests/fakes.py` and synthetic `.zip` bundle fixtures. Environment activation and skill/plugin linking instructions are documented in [README.md](../README.md).)*

---

## 1. Test Suite, Hook Smoke & Offline CLI Execution

| Check | Result | Scope & Evidence |
| :--- | :--- | :--- |
| `python -m unittest discover -s tests -v` | **PASS (35/35)** | Covers YAML parsing, multi-profile config + `XDG_CONFIG_HOME`, structural invariants, Antigravity + Claude Code `PreToolUse` `hook_gate.py` protocols, offline `.zip` bundles, P0/P1/P2/P3 fakes, DSS/SDK version compatibility + `<12.6` Data Quality gate, `patch-schema`, dual `AND`-gate `contextual_checks`, and `allowed_write_node_types` override enforcement (`test_allowed_write_node_types_from_global_invariants_honored`). |
| `python -m dku_tool --help` | **PASS (rc=0)** | Lists all 26 subcommands across P0–P3 (`diff-plan --op` at [cli.py](../src/dku_tool/cli.py#L177) documents `patch-schema` and `patch-settings`). |
| Antigravity & Claude Code `PreToolUse` smoke | **PASS (rc=0)** | `apply-plan` (`tier: "T2"`) emits `{"decision": "ask"}` (Antigravity) / `permissionDecision: "ask"` (Claude Code); `T3` with `--confirm-destructive` emits `"force_ask"` (Antigravity) / `"ask"` (Claude Code) and `"deny"` without confirm; non-`Bash` (`Read`) emits `"allow"`. |

---

## 2. Holistic Skill, YAML Schema Unification & Tier Parity

| Check | Result | Verified Scope |
| :--- | :--- | :--- |
| **`SKILL.md` Budget & Workflow** | **PASS (59 lines)** | [SKILL.md](../skills/dataiku-ops/SKILL.md) stays within `<= 60` lines (59 lines), preserves Step 1 dual-AND `conditional_refs` / `contextual_checks` gating, Step 2 `auth-check`-first version check, Step 3 `CONTEXT.md` + `global-invariants.yaml` loading scoped to project ops (omitted for standalone `auth-check` and offline `.zip` inspection), and Step 4 `[--plan-out <plan.json>]` -> `apply-plan` workflow. |
| **YAML Schema Unification (`ref` / `refs`)** | **PASS (0 legacy keys)** | Audited [decision-tree.yaml](../skills/dataiku-ops/references/decision-tree.yaml) (236 lines), [trees/deployer.yaml](../skills/dataiku-ops/references/trees/deployer.yaml) (78 lines), and [trees/admin.yaml](../skills/dataiku-ops/references/trees/admin.yaml) (73 lines). Zero legacy `ref_doc`, `reference_doc`, `disclosed_refs`, or `required_refs` keys remain. `subtrees` uses `file` only; top-level/shared gates use `ref` and `refs`; all referenced files exist (0 missing). |
| **Missing Gate & Narrowed Virtualization** | **PASS** | `decision-tree.yaml` adds `gate_patch_raw_settings` (`--op patch-settings`, lines 161–173) with `conditional_refs`, sets `modify._shared_gate.ref: "references/mutation-playbook.md"` (line 88), and narrows `gate_toggle_virtualizable` (line 189) to `"toggle flowOptions.virtualizable on a dataset"`. |
| **`--plan-out` -> `apply-plan` Parity** | **PASS** | Every `--dry-run [--plan-out {plan}]` flow across `decision-tree.yaml`, `trees/deployer.yaml`, `trees/admin.yaml`, [deployer-and-bundles.md](../skills/dataiku-ops/references/deployer-and-bundles.md), and [admin-ops.md](../skills/dataiku-ops/references/admin-ops.md) explicitly shows the `dku-tool apply-plan --plan {plan} [--confirm {token}]` execution step (`bundle-export`, `bundle-import`, `bundle-activate`, `deployer-update`, `admin-code-envs --update-packages`, `admin-plugins --update-from-git`). |
| **Risk Tier Parity (`T0`–`T3`)** | **PASS** | [mutation-playbook.md](../skills/dataiku-ops/references/mutation-playbook.md#L7-L10) aligns with `trees/deployer.yaml`, `trees/admin.yaml`, and `hook_gate.py`: `T0` includes `bundle-inspect`, `bundle-diff`, `bundle-list`, `deployer-status`, read-only `admin-*`; `T1` includes `patch-wiki`; `T2` includes `patch-settings`, `bundle-export`, `bundle-import`; `T3` includes `bundle-activate`, `deployer-update`, `admin-code-envs --update-packages`, `admin-plugins --update-from-git` with exact `--confirm` tokens and `force_ask` / `ask` gating. |
| **`allowed_write_node_types` Wiring** | **PASS** | [mutate.py](../src/dku_tool/mutate.py#L274-L298) `_check_node_eligibility()` honors `global_invariants.allowed_write_node_types` (defaulting to `["DESIGN"]`, preserving `AUTOMATION` for `local` `update-variables`). Both `diff_plan()` (lines 531–532) and `apply_plan()` (lines 809–810) load KB context and enforce eligibility (`STAGING_DESIGN` rejected by default with rc=3, allowed when declared in `$DKU_KB_ROOT/global-invariants.yaml`). |
| **`api-gotchas.md` Admin Signatures** | **PASS** | [api-gotchas.md](../skills/dataiku-ops/references/api-gotchas.md) clarifies `get_own_user()`, `list_users_info()`, and `list_groups_info()` alongside `DSSConnectionInfo`, `DSSWiki`, and `DSSScenarioRun` traps. |

---

## 3. Linux Portability, Manifests & Markdown Link Verification

| Check | Result | Findings |
| :--- | :--- | :--- |
| Repo-wide local/OS path scan (all non-`__pycache__`/`.git` files) | **PASS (0 leaks)** | Matched **0** occurrences of drive-letter paths, local user/host identifiers, or OS-specific shell/symlink tooling across all code, docs, configs, and skills. Single benign hit: `skills/dataiku-ops/scripts/hook_gate.py:127` docstring describing backslash path tokenization (`shlex.split(segment, posix=False)`). |
| Manifest JSON validation | **PASS (4/4 valid)** | Validated `plugin.json` (Antigravity), `hooks.json` (`python3 ./skills/dataiku-ops/scripts/hook_gate.py`), `.claude-plugin/plugin.json` (Claude Code), and `hooks/hooks.json` (`PreToolUse` `matcher: "Bash"` -> `python3 "${CLAUDE_PLUGIN_ROOT}/skills/dataiku-ops/scripts/hook_gate.py"`). |
| Markdown relative link & YAML ref audit | **PASS (0 broken)** | All relative links across `skills/dataiku-ops/SKILL.md`, `CLAUDE.md`, `README.md`, and `docs/verification_report_build.md` resolve, and all YAML `ref` / `refs` / `conditional_refs` / `subtrees[].file` entries resolve with zero missing targets. |
| Config path hygiene | **PASS** | [config.py](../src/dku_tool/config.py) honors `$XDG_CONFIG_HOME/dataiku-ops` -> `~/.config/dataiku-ops`, `$DKU_PROFILES_FILE`, and `$DKU_KB_ROOT` with zero hardcoded machine paths. |

---

## 4. Dual `AND`-Gate Dialect, Manual DDL Alignment & Precision Checks

| Component | Verified Implementation & Gate Isolation |
| :--- | :--- |
| **References & `CONTEXT.md`** | [redshift.md](../skills/dataiku-ops/references/dialects/redshift.md) mandates `SHOW TABLE` / `SHOW VIEW` first via `dku-tool sql-check` and documents `float`/`double` (`REAL`/`FLOAT8`) vs `manual` `DECIMAL(p, s)` + `CAST(...)` + `NaN`/`Infinity` traps. [manual-ddl-alignment.md](../skills/dataiku-ops/references/checks/manual-ddl-alignment.md) enforces 3-way positional & type verification across SQL recipe `SELECT`, `schema.columns`, and `params` DDL / physical `SHOW TABLE`. [CONTEXT.md](../skills/dataiku-ops/resources/kb-templates/CONTEXT.md) provides `Team Environment Defaults` placeholders (Redshift `SHOW TABLE`/`SHOW VIEW` and `TTS Layer` stop boundary). |
| **`decision-tree.yaml` `conditional_refs`** | `conditional_refs` appear only on the intended dialect/DDL/precision leaves (`gate_four_layer_diagnosis`, `gate_sql_query`, `gate_sql_script_or_code`, `gate_patch_column_schema`, `gate_patch_raw_settings`, `gate_propagate_schema`, `gate_drift_scan`), with zero `conditional_refs` on `discover`, `inspect`, `patch-metadata`, `patch-recipe-docs`, `set-virtualizable`, `update-variables`, `run-job`, `trees/deployer.yaml`, or `trees/admin.yaml`. |
| **Runtime `build_contextual_checks` (`introspect.py`, `mutate.py`)** | Shared helper `build_contextual_checks()` emits `redshift_ddl_probe`, `three_way_alignment_required`, and `float_precision_warning` (capped at 10 columns). Wired into `explain_sql_mode()` and `diff_plan()` only for `patch-schema`, `set-sql-payload`, `set-recipe-code`, `propagate-schema`, and `patch-settings` touching `params`/`params.*`; other ops (`patch-metadata`, `patch-recipe-docs`, `patch-wiki`, `set-virtualizable`, `update-variables`, non-`params` `patch-settings`, and `T3_OPS`) return `contextual_checks == []`. |

---

## 5. Upfront DSS Version / SDK Check, `patch-schema` & `dataikuapi` Fidelity

- **DSS Version & `dataikuapi` Compatibility**: `get_version_info()` in `client.py` reads `dssVersion` (10.0.5+) and `dataikuapi` version, flags major or `client_minor > server_minor` mismatches with `Pin dataiku-api-client==<major>.<minor>.*`, and computes `data_quality_rules_supported` (`>= 12.6`). Exposed in `auth_check()`, `discover()`, and `project_digest()`; `inspect_object()` skips `get_data_quality_rules()` with `skipped_unsupported_version` when `< 12.6`.
- **First-Class `patch-schema` (`T2`)**: `T2_OPS`, `cli.py`, `decision-tree.yaml`, and `mutation-playbook.md` align. Supports `--set column=<NAME> --set maxLength=<INT> [--set type=<STR>] [--set comment=<STR>]` and `--patch-file`, validates column presence (`exit_code=2` unless `add_missing=True`) and `maxLength >= -1`, emits DDL/`ALTER TABLE` `schema_warnings` for `managed + manual`, `managed + auto`, and `managed=False`, attaches `depth=2` downstream `lineage` + `downstream_propagate_hint`, sets `userModified=True`, calls `ds.set_schema()`, and re-verifies `ds.get_schema()`.
- **Earlier CLI & SDK Fixes Verified Retained**:
  - `admin-code-envs --lang` normalizes `python|r|PYTHON|R`.
  - `bundle-import` rejects `--bundle-id` without `--bundle-zip`/`--archive` or `--preload`.
  - `deployer-update` blocks `AUTOMATION`, warns on `DESIGN`, and attaches post-update deployment status.
  - Dataset-scoped `propagate-schema` checks downstream datasets (`depth=10`) for `tableCreationMode == "manual"`.
  - `DSSConnectionInfo(dict)`, `.article_id`-only `DSSWikiArticle` via `wiki.get_settings().get_taxonomy()`, `DSSScenarioRun.get_info()` / `DSSScenarioRunDetails(dict)`, `as_type="dict"`, and single-call `ds.get_info()` remain covered by unit tests against `tests/fakes.py`.

---

## 6. Hook Gate & Security Review (`hooks.json`, `hooks/hooks.json`, `hook_gate.py`)

- Stdlib-only (`#!/usr/bin/env python3`, zero third-party imports); resolves `--plan` (including `--plan="..."`) via `payload["cwd"]`.
- Dual-protocol `PreToolUse`: auto-detects Antigravity (`toolCall.args.CommandLine` -> `{"decision", "reason"}`) vs Claude Code (`tool_name == "Bash"`, `tool_input.command` -> `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision", "permissionDecisionReason"}}`, mapping `force_ask` -> `ask`, auto-allowing non-`Bash` tools).
- Skips `PYTHON_ARG_OPTIONS` (`-W`, `-X`, `-Q`, `--check-hash-based-pycs`) before `-m dku_tool`, strips `env` flags, and blocks mutating inline `python -c` `dataikuapi` calls via `RAW_MUTATING_PATTERNS`.
- Residual limitation: script-file execution (`python3 tmp_script.py`), heredocs, or nested subshell wrappers remain outside command-string `PreToolUse` inspection; mitigated via defense-in-depth with `rules/AGENTS.md`, `CLAUDE.md`, and `SKILL.md`.
