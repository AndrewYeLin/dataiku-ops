# Dataiku DSS 13 Version Delta (vs. DSS 14 Baseline)

Load ONLY when `dku-tool auth-check` or `project-digest` emits `version_delta` for `dss_major == 13`.

- **Official Docs**: <https://developer.dataiku.com/version/13/> | <https://doc.dataiku.com/dss/13/>
- **Client Pin**: `pip install "dataiku-api-client==13.*"` (match `dssVersion` major.minor).
- **API Parity**: Core `DSSProject`, `DSSDataset`, `DSSRecipeSettings`, `DSSDataQualityRuleSet` (since 12.6), `DSSProjectDeployer`, and `DSSAPIDeployer` flows match the DSS 14 baseline.
- **Key Differences vs. DSS 14**:
  - Newer DSS 14+ GenAI/Agent recipe types (e.g., Agent Eval, Split/Extract Content) and Secrets Manager public helpers are absent or experimental; run `dku-tool raw-get` before editing unfamiliar recipe `params`.
  - Python 2.7 envs were removed in DSS 13; default container/code-env Python targets remain older than DSS 14+.
  - Admin key lookup methods validate secrets more strictly; project-level API keys are deprecated (prefer Personal API keys).
