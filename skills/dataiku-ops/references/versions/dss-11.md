# Dataiku DSS <= 11 Version Delta (vs. DSS 14 Baseline)

Load ONLY when `dku-tool auth-check` or `project-digest` emits `version_delta` for `dss_major <= 11`.

- **Official Docs**: <https://developer.dataiku.com/version/11/python-apis/reference/dataikuapi/index.html> | <https://doc.dataiku.com/dss/11/>
- **Client Pin**: `pip install "dataiku-api-client==<major>.<minor>.*"` matching server `dssVersion`.
- **Key Differences vs. DSS 14**:
  - **Docs URL Layout**: DSS 11 Python API docs sit under `/version/11/python-apis/reference/dataikuapi/` rather than `/version/<X>/api-reference/python/`.
  - **Unsupported APIs**: `dataset.get_data_quality_rules()` (added in 12.6) does not exist; on `< 10.0.5`, `dssVersion` may be missing from `get_instance_info().raw`.
  - **Legacy Method Signatures**: Older `dataikuapi` clients may omit `as_type="listitems"` on `list_*` helpers (`dku-tool` falls back automatically) and use `.build()` on legacy creators.
  - **Deployer & Bundles**: Expect fewer Deployer governance/testing fields and older bundle internal layouts; verify with `dku-tool raw-get` and `/version/11/` docs before any Level-2 script.
