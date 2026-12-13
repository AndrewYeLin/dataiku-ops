# Dataiku Engineering Context

Canonical vocabulary for interpreting heterogeneous Dataiku DSS projects, preventing overloaded shorthand across prompts, decision trees, and ADRs.

## Language

**Manual Creation DDL**:
A managed SQL dataset (`managed=True`, `params.mode="table"`) whose `params.tableCreationMode` is `"manual"` so custom DB DDL (distribution keys, engines, column encodings) runs when DSS creates the table.
_Avoid_: "Manual SQL", "Custom SQL dataset", "Raw SQL"

**External SQL Query Dataset**:
An unmanaged SQL dataset (`managed=False`, `params.mode="query"`) backed by a `SELECT` query rather than a physical table; read-only and unsupported as a SQL recipe input.
_Avoid_: "Virtual dataset" (ambiguous with pipeline virtualization), "SQL view dataset"

**Pipeline Virtualized Dataset**:
An intermediate dataset with `flowOptions.virtualizable=True` inside a pipeline-enabled project/recipe chain that DSS folds into a temporary `DSSVIEW_*` view during builds instead of materializing rows.
_Avoid_: "Virtual dataset", "Lazy dataset"

**SQL Query Recipe vs. SQL Script Recipe**:
`sql_query` lets DSS manage table DDL and participate in SQL pipelines (`.get_payload()`/`.set_payload()` on `DSSRecipeSettings`); `sql_script` runs arbitrary DDL/DML manually with no pipeline participation (`.get_code()`/`.set_code()` on `CodeRecipeSettings`).
_Avoid_: "SQL recipe" (without specifying `sql_query` vs `sql_script`)

**DSS Node Role (`DESIGN` / `AUTOMATION` / `DEPLOYER`)**:
Authoring happens only on `DESIGN`; `AUTOMATION` runs deployed bundles and scenarios; `DEPLOYER` manages project/API bundle repositories and deployments across infrastructures.
_Avoid_: "Production DSS" (ambiguous between `AUTOMATION` runtime and `DEPLOYER` control plane)

**Dataiku Project Bundle**:
An immutable versioned archive (`.zip` or published deployer package) exported from a `DESIGN` project for import/activation on `AUTOMATION` via `DSSProject` bundle APIs or `DSSProjectDeployer`.
_Avoid_: "Project export" (distinct from full project backup archives)

## Team Environment Defaults (Customize in `$DKU_KB_ROOT/CONTEXT.md`)

**Primary SQL Warehouse (`<WAREHOUSE_DIALECT>`)**:
Document your team's primary SQL warehouse dialect and preferred physical DDL inspection command here if non-standard (for example `SHOW TABLE` / `SHOW VIEW` on Redshift, `GET_DDL` on Snowflake, or `SHOW CREATE TABLE` on Spark/Databricks).

**Architecture Layers (`<SOURCE_LAYER>` / `<CURATED_LAYER>` Boundaries)**:
Define project zone boundaries and warehouse tiers here (for example, marking `<SOURCE_LAYER>` as a lineage/mutation stop boundary) so agents halt traversal at the intended layer rather than modifying upstream source tiers.

**Pluggable Team Workflow Subtrees (`$DKU_KB_ROOT/trees/index.yaml`)**:
Do not bloat `CONTEXT.md` with conditional CI/orchestrator rules (such as external variable injection or environment-specific SQL cleanup). Register modular YAML subtrees in `$DKU_KB_ROOT/trees/index.yaml` so they load only when matched by intent or `dku-tool` runtime signals.
