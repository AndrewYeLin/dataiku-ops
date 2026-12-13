# Manual DDL 3-Way Alignment Checklist

Load ONLY when diagnosing/auditing SQL or modifying schema/SQL columns **AND** `tableCreationMode == "manual"` is paired with an upstream or downstream SQL recipe (`sql_query` / `sql_script`).

## Why Alignment Matters
`sql_query` builds `INSERT INTO ... SELECT ...` positionally by column order, and Dataiku never rewrites custom `manual` DDL automatically. Any positional or type drift causes **silent column swaps** across same-type columns or runtime cast/insert errors.

## 3-Way Verification Order & Type Checklist
1. **SQL Recipe `SELECT` Output**: Verify column order, aliases, and explicit output expression types (`CAST(...)`) in `sql_query` / `sql_script`.
2. **Dataset `schema.columns`**: Verify exact column order, `type`, and `maxLength` match the recipe output (`userModified=true` when overridden via `patch-schema`).
3. **Manual DDL (`params`) & Physical DB Table DDL**: Verify custom table creation SQL in `params` **and** live physical table DDL (`ALTER TABLE` if existing; inspect via your SQL dialect's metadata command such as `SHOW TABLE`, `SHOW CREATE TABLE`, or catalog tables) match positions and types 1-to-1.
