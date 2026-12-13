"""Unit tests for config, stdlib YAML parser, client error handling, and structural invariants."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import tests  # noqa: F401
from dku_tool.client import classify_api_error, is_permission_error
from dku_tool.config import ConfigError, parse_yaml, redact_secrets, resolve_config
from dku_tool.invariants import (
    build_dataset_structural_context,
    evaluate_invariants,
    extract_frontmatter,
    load_kb_context,
    match_team_trees,
)
from tests.fakes import FakeAPIError

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestYamlAndConfig(unittest.TestCase):
    def test_parse_repo_yaml_files_with_stdlib_parser(self) -> None:
        tree_path = REPO_ROOT / "skills" / "dataiku-ops" / "references" / "decision-tree.yaml"
        deployer_tree_path = REPO_ROOT / "skills" / "dataiku-ops" / "references" / "trees" / "deployer.yaml"
        admin_tree_path = REPO_ROOT / "skills" / "dataiku-ops" / "references" / "trees" / "admin.yaml"
        inv_path = REPO_ROOT / "skills" / "dataiku-ops" / "resources" / "kb-templates" / "global-invariants.yaml"
        team_index_path = REPO_ROOT / "skills" / "dataiku-ops" / "resources" / "kb-templates" / "trees" / "index.yaml"
        team_ext_path = REPO_ROOT / "skills" / "dataiku-ops" / "resources" / "kb-templates" / "trees" / "external-ci-variables.yaml"

        tree = parse_yaml(tree_path.read_text(encoding="utf-8"))
        d_tree = parse_yaml(deployer_tree_path.read_text(encoding="utf-8"))
        a_tree = parse_yaml(admin_tree_path.read_text(encoding="utf-8"))
        inv = parse_yaml(inv_path.read_text(encoding="utf-8"))
        t_idx = parse_yaml(team_index_path.read_text(encoding="utf-8"))
        t_ext = parse_yaml(team_ext_path.read_text(encoding="utf-8"))

        self.assertEqual(tree["version"], 1)
        self.assertIn("subtrees", tree)
        self.assertIn("team_subtrees", tree)
        self.assertIn("version_deltas", tree)
        for v_ref in tree["version_deltas"]["refs"].values():
            self.assertTrue((REPO_ROOT / "skills" / "dataiku-ops" / v_ref).is_file(), msg=f"Missing version delta: {v_ref}")
        self.assertIn("explain", tree["tree"])
        self.assertIn("deploy", d_tree["tree"])
        self.assertIn("inspect", a_tree["tree"])
        self.assertIn("external_ci_variables", t_idx["subtrees"])
        self.assertIn("inspect_or_diagnose", t_ext["tree"])

        skill_fm, _ = extract_frontmatter((REPO_ROOT / "skills" / "dataiku-ops" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual(skill_fm["license"], "Apache-2.0")
        self.assertEqual(skill_fm["metadata"]["author"], "Andrew Lin")

        cff = parse_yaml((REPO_ROOT / "CITATION.cff").read_text(encoding="utf-8"))
        self.assertEqual(cff["license"], "Apache-2.0")
        self.assertEqual(cff["authors"][0]["family-names"], "Lin")
        self.assertEqual(inv["allowed_write_node_types"], ["DESIGN"])
        self.assertEqual(len(inv["global_rules"]), 3)
        self.assertEqual(inv["global_rules"][0]["match"]["dataset_managed"], True)
        self.assertEqual(inv["global_rules"][0]["match"]["dataset_params_tableCreationMode"], "manual")

    def test_multi_profile_resolution_and_secret_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            profiles_yaml = tmp_path / "profiles.yaml"
            profiles_yaml.write_text(
                "\n".join(
                    [
                        "default_profile: design",
                        f"kb_root: {tmp_path / 'kb'}",
                        "profiles:",
                        "  design:",
                        "    url: https://dss-design.example.com/",
                        "    api_key_env: DKU_DESIGN_KEY",
                        "    node_type: DESIGN",
                        "  automation:",
                        "    url: https://dss-auto.example.com",
                        "    api_key: literal-auto-secret-1234",
                        "    no_check_certificate: true",
                    ]
                ),
                encoding="utf-8",
            )

            env = {"DKU_DESIGN_KEY": "dkuaps-design-secret-9999", "DKU_API_KEY": "fallback-key"}
            cfg_design = resolve_config(profiles_file=profiles_yaml, env=env)
            self.assertEqual(cfg_design.profile_name, "design")
            self.assertEqual(cfg_design.url, "https://dss-design.example.com")
            self.assertEqual(cfg_design.api_key, "dkuaps-design-secret-9999")
            self.assertEqual(cfg_design.api_key_source, "env:DKU_DESIGN_KEY")
            self.assertEqual(cfg_design.kb_root, tmp_path / "kb")
            pub = cfg_design.to_public_dict()
            self.assertNotIn("dkuaps-design-secret-9999", str(pub))

            cfg_auto = resolve_config(profile="automation", profiles_file=profiles_yaml, env=env)
            self.assertEqual(cfg_auto.url, "https://dss-auto.example.com")
            self.assertTrue(cfg_auto.no_check_certificate)
            self.assertEqual(cfg_auto.api_key, "literal-auto-secret-1234")

            redacted = redact_secrets(
                {"err": "Failed with literal-auto-secret-1234"},
                cfg_auto.collected_secrets(),
            )
            self.assertNotIn("literal-auto-secret-1234", redacted["err"])

            # Unknown explicit profile must NOT silently fall back to DKU_DSS_URL
            with self.assertRaises(ConfigError):
                resolve_config(
                    profile="prod",
                    profiles_file=profiles_yaml,
                    env={"DKU_DSS_URL": "https://other", "DKU_API_KEY": "secret"},
                )

            # XDG_CONFIG_HOME Linux standard lookup
            xdg_root = tmp_path / "xdg"
            (xdg_root / "dataiku-ops").mkdir(parents=True)
            (xdg_root / "dataiku-ops" / "profiles.yaml").write_text(
                "default_profile: linux_dev\nprofiles:\n  linux_dev:\n    url: https://dss-linux.example.com\n    api_key_env: DKU_LINUX_KEY\n",
                encoding="utf-8",
            )
            cfg_xdg = resolve_config(
                env={"XDG_CONFIG_HOME": str(xdg_root), "DKU_LINUX_KEY": "dkuaps-linux-9999"}
            )
            self.assertEqual(cfg_xdg.profile_name, "linux_dev")
            self.assertEqual(cfg_xdg.url, "https://dss-linux.example.com")

    def test_403_classification(self) -> None:
        exc = FakeAPIError("HTTP 403 Forbidden: Admin privileges required", status_code=403)
        self.assertTrue(is_permission_error(exc))
        info = classify_api_error(exc, "admin.list_users", is_admin_endpoint=True, secrets=["secret123"])
        self.assertEqual(info["status"], "restricted_403")
        self.assertTrue(info["admin_required"])


class TestInvariantsAndKB(unittest.TestCase):
    def test_structural_invariants_ignore_missing_tags_and_block_unsafe_ops(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            kb_root = Path(tmp)
            (kb_root / "projects" / "FIN_CORE" / "adr").mkdir(parents=True)
            (kb_root / "projects" / "FIN_CORE" / "invariants.yaml").write_text(
                "\n".join(
                    [
                        "project_key: FIN_CORE",
                        "rules:",
                        "  - id: protect_bi_zone",
                        "    match:",
                        '      zone_name: "03_BI_Explore_Ready"',
                        "      flowOptions_virtualizable: false",
                        "    forbid_operations:",
                        '      - "set_virtualizable_true"',
                        '    message: "BI zone must remain materialized."',
                        "  - id: forbid_raw_recursive_forced",
                        "    match:",
                        '      zone_name: "00_Raw_External"',
                        "    forbid_job_types:",
                        '      - "RECURSIVE_FORCED_BUILD"',
                        '    message: "Do not force recursive build on raw OLTP."',
                    ]
                ),
                encoding="utf-8",
            )
            (kb_root / "projects" / "FIN_CORE" / "adr" / "0001-manual-ddl.md").write_text(
                "---\nstatus: accepted\ndss_pointer_tag: kb:adr-0001\nscope:\n  datasets: [CORE_LEDGER]\n---\n# Manual DDL\n\nReason here.\n",
                encoding="utf-8",
            )

            kb = load_kb_context(kb_root, "FIN_CORE")
            self.assertTrue(kb["project_kb_present"])
            self.assertEqual(len(kb["adrs"]), 1)

            # Dataset with manual DDL and NO UI tags at all -> still protected structurally!
            ds_ctx = build_dataset_structural_context(
                project_key="FIN_CORE",
                dataset_name="CORE_LEDGER",
                ds_raw={
                    "managed": True,
                    "params": {"mode": "table", "tableCreationMode": "manual"},
                    "flowOptions": {"virtualizable": False},
                },
                zone_name="03_BI_Explore_Ready",
                node_type="DESIGN",
            )
            res_drop = evaluate_invariants(ds_ctx, operation="schema_propagation_drop_and_recreate", kb_bundle=kb)
            self.assertFalse(res_drop["allowed"])
            self.assertEqual(res_drop["violations"][0]["id"], "global_protect_manual_ddl")

            res_virt = evaluate_invariants(ds_ctx, operation="set_virtualizable_true", kb_bundle=kb)
            self.assertFalse(res_virt["allowed"])
            self.assertEqual(res_virt["violations"][0]["id"], "protect_bi_zone")

            raw_ctx = build_dataset_structural_context(
                project_key="FIN_CORE",
                dataset_name="RAW_TX",
                ds_raw={"managed": False, "params": {"mode": "table"}},
                zone_name="00_Raw_External",
                node_type="AUTOMATION",
            )
            res_job = evaluate_invariants(raw_ctx, job_type="RECURSIVE_FORCED_BUILD", kb_bundle=kb)
            self.assertFalse(res_job["allowed"])
            self.assertEqual(res_job["violations"][0]["id"], "forbid_raw_recursive_forced")

            res_design = evaluate_invariants(raw_ctx, operation="set_sql_payload", kb_bundle=kb, require_design_node=True)
            self.assertFalse(res_design["allowed"])
            self.assertEqual(res_design["violations"][0]["id"], "node_type_write_guard")

    def test_extract_frontmatter(self) -> None:
        fm, body = extract_frontmatter("---\nstatus: accepted\n---\n# Title\nBody\n")
        self.assertEqual(fm["status"], "accepted")
        self.assertTrue(body.startswith("# Title"))

    def test_team_trees_index_and_signal_matching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            kb_root = Path(tmp)
            (kb_root / "trees").mkdir(parents=True)
            (kb_root / "trees" / "index.yaml").write_text(
                "\n".join(
                    [
                        "version: 1",
                        "subtrees:",
                        "  ci_vars:",
                        '    trigger_domains: ["orchestrator", "variable"]',
                        '    live_signals: ["parameterized_variables"]',
                        '    file: "trees/ci-vars.yaml"',
                        '    description: "Resolve CI-injected schema/table variables."',
                    ]
                ),
                encoding="utf-8",
            )
            (kb_root / "trees" / "ci-vars.yaml").write_text("version: 1\ntree: {}\n", encoding="utf-8")

            kb = load_kb_context(kb_root, "ANY_PROJ")
            self.assertEqual(kb["team_trees_index_path"], str(kb_root / "trees" / "index.yaml"))
            self.assertIn("ci_vars", kb["team_trees_index"])
            # Unmatched signals -> zero team subtrees suggested
            self.assertEqual(match_team_trees(kb, signals=[]), [])
            self.assertEqual(match_team_trees(kb, signals=["unrelated_signal"]), [])

            hits = match_team_trees(kb, signals=["parameterized_variables"])
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["id"], "ci_vars")
            self.assertTrue(hits[0]["exists"])
            self.assertEqual(hits[0]["matched_signals"], ["parameterized_variables"])


if __name__ == "__main__":
    unittest.main()
