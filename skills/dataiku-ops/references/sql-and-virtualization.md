# SQL Modes & Virtualization in Dataiku

Teams frequently conflate **four distinct Dataiku mechanisms** under "manual creation SQL" vs. "virtualized". Always run `dku-tool explain-sql-mode --project <KEY> --dataset <NAME>` so all four layers are inspected together.

## The Four Layers

| Layer | Verified `dataikuapi` Fields | Physical DB Object | Hard Rules & Caveats |
| :--- | :--- | :--- | :--- |
| **1. Managed SQL w/ Manual DDL** | `ds_raw["managed"] == True`<br>`ds_raw["params"]["mode"] == "table"`<br>`ds_raw["params"]["tableCreationMode"] == "manual"` *(dialect DDL key in `params` varies by connection/version — inspect live JSON)* | Physical table built using custom DDL | Used for DB-specific clauses DSS doesn't generate (e.g., Greenplum `DISTRIBUTE BY`/`SORT BY`, ClickHouse non-`Nullable`/Engine, MemSQL columnstore, Oracle `VARCHAR2`). Schema propagation with `drop_and_recreate=True` will **not** rewrite custom DDL safely. |
| **2. External SQL Query Dataset** | `ds_raw["managed"] == False`<br>`ds_raw["params"]["mode"] == "query"` *(query field key varies by dataset type/version)* | **No physical table**; DSS docs call this a **"virtual dataset"** | Read-only; `Build only modified` cannot detect upstream DB changes; **cannot be selected as input to SQL recipes** (only SQL table datasets are supported). |
| **3. Pipeline Build Virtualization** | `ds_raw["flowOptions"]["virtualizable"]` (`bool`)<br>Project setting in `project.get_settings().get_raw()["settings"]` *(inspect live JSON)*<br>Recipe pipelining flags in `recipe.get_settings().get_recipe_raw_definition()["params"]` | Intermediate dataset skipped during build; DSS creates temporary `DSSVIEW_<tableName>_<partition>_<rand>` SQL views and drops them post-build | Initial inputs and final build targets never virtualize. DSS can override virtualization when technical constraints prevent merging. Direct Explore/Charts fail or see stale/unbuilt data unless materialized (`virtualizable=False`) or built directly. Failed pipelines can leave orphaned `DSSVIEW_*` views (cleanable via DSS Admin macro "Drop pipeline views"). Also applies to Spark / CDE pipelines. |
| **4. `sql_query` vs. `sql_script` Recipe** | `recipe_settings.type == "sql_query"` (`DSSRecipeSettings`: `.get_payload()`/`.set_payload()`) vs. `"sql_script"` (`CodeRecipeSettings`: `.get_code()`/`.set_code()`) | Output managed/external table(s) | `sql_query` takes `SELECT` (+ optional `-- DKU_END_STATEMENT`), lets DSS generate DDL, validates schema, and can join SQL pipelines. `sql_script` runs arbitrary DDL/DML (`CREATE`, `MERGE`, multi-output writes), skips validation, cannot join SQL pipelines, and infers schema only after execution. |

## Diagnostic Checklist

1. **User asks "Why can't dataset X feed a SQL recipe?"**
   Check `managed == False` and `params.get("mode") == "query"`. If true, explain that External SQL Query datasets are unsupported as SQL recipe inputs; propose `mode == "table"` (or an upstream DB view / Python recipe if read-only).
2. **User asks "Why did intermediate dataset X materialize even with `virtualizable=True`?"**
   Check: (a) was X built directly as a target? (b) is SQL pipelining enabled in Project Settings? (c) is the upstream/downstream recipe `sql_script` or cross-connection? (d) are recipe pipelining flags disabled?
3. **User asks "Can we flip `virtualizable=True` to save storage?"**
   Check `$DKU_KB_ROOT` ADRs/invariants and downstream Explore/BI dependencies before proposing `set-virtualizable`.
