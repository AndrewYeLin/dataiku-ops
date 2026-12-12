# Redshift Dialect & Precision Reference

Load ONLY when diagnosing/auditing SQL or modifying schema/SQL columns **AND** the target dataset uses Redshift or IEEE 754 `float`/`double` columns.

## 1. Inspect Physical DDL First
- Run `dku-tool sql-check --connection <conn> --query "SHOW TABLE <schema>.<table>"` (or `SHOW VIEW <schema>.<view>`) before modifying manual DDL or column types.
- Physical DB column order, encoding, `DISTKEY`/`SORTKEY`, and exact `DECIMAL(p, s)` precision are authoritative on Redshift.

## 2. IEEE 754 Float / Precision Traps
- Dataiku `float` (32-bit `REAL`/`FLOAT4`) and `double` (64-bit `FLOAT8`/`DOUBLE PRECISION`) are lossy binary floats—unsafe for financial amounts, exact counts, or high-precision IDs.
- `tableCreationMode="auto"` emits `REAL`/`DOUBLE PRECISION`, **not** `DECIMAL(p, s)`.
- For exact precision: use `tableCreationMode="manual"` with `DECIMAL(p, s)` / `NUMERIC` DDL **and** explicit SQL `CAST(... AS DECIMAL(p, s))` in the upstream recipe.
- Watch for Python/Pandas `NaN` or `Infinity` (rejected by Redshift `DECIMAL`) and `autodetect` widening integer/numeric columns to `double`.
