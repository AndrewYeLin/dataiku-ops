# Dataiku DSS 12 Version Delta (vs. DSS 14 Baseline)

Load ONLY when `dku-tool auth-check` or `project-digest` emits `version_delta` for `dss_major == 12`.

- **Official Docs**: <https://developer.dataiku.com/version/12/> | <https://doc.dataiku.com/dss/12/>
- **Client Pin**: `pip install "dataiku-api-client==12.*"` (match `dssVersion` major.minor).
- **Key Differences vs. DSS 14**:
  - **Data Quality Rules (`< 12.6`)**: `dataset.get_data_quality_rules()` (`DSSDataQualityRuleSet`) requires **DSS >= 12.6.0**. On `12.0`–`12.5`, `dku-tool inspect-object` automatically skips it cleanly (`skipped_unsupported_version`).
  - **Level-2 Recipe Creation**: Current `project.new_recipe(...)` creators use `.create()` (some early legacy code examples still reference deprecated `.build()`).
  - **GenAI / Newer Endpoints**: DSS 13/14 GenAI recipes, Secrets Manager APIs, and newer Deployer status/governance attributes may be missing; inspect live keys via `dku-tool raw-get` first and verify signatures in `/version/12/` docs.
