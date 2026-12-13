"""Unit tests for P0/P1 introspection and snapshot-locked mutations."""

from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import tests  # noqa: F401
from dku_tool.client import DkuToolError, get_version_info
from dku_tool.config import ProfileConfig
from dku_tool.introspect import (
    audit_kb,
    auth_check,
    discover,
    explain_sql_mode,
    inspect_object,
    lineage,
    project_digest,
    raw_get,
    sql_check,
)
from dku_tool.mutate import apply_plan, diff_plan, parse_patch_inputs, run_job
from tests.fakes import (
    FakeAPIError,
    FakeConnection,
    FakeDSSClient,
    FakeDataset,
    FakeFlowGraph,
    FakeFlowZone,
    FakeProject,
    FakeProjectFlow,
    FakeRecipe,
    FakeSQLQuery,
    FakeScenario,
    FakeWiki,
    FakeWikiArticle,
)


def _build_fixture_client(node_type: str = "DESIGN", dss_version: str | None = "13.2.1") -> FakeDSSClient:
    zone_bi = FakeFlowZone(
        "zone_bi",
        "03_BI_Explore_Ready",
        items=[
            {"objectType": "DATASET", "objectId": "CORE_LEDGER"},
            {"objectType": "RECIPE", "objectId": "build_ledger"},
        ],
    )
    ds_manual = FakeDataset(
        "CORE_LEDGER",
        raw={
            "name": "CORE_LEDGER",
            "type": "Greenplum",
            "managed": True,
            "params": {
                "mode": "table",
                "connection": "gp_mart",
                "tableCreationMode": "manual",
                "customCreateStatement": "CREATE TABLE ... DISTRIBUTED BY (id)",
            },
            "flowOptions": {"virtualizable": False, "rebuildBehavior": "NORMAL"},
            "schema": {"columns": [{"name": "id", "type": "bigint"}]},
            "shortDesc": "Manual DDL core ledger",
            "tags": ["kb:adr-0001"],
        },
        zone=zone_bi,
        usages=[{"projectKey": "FIN_CORE", "type": "RECIPE", "objectId": "downstream_agg"}],
    )
    ds_query = FakeDataset(
        "EXT_ORDERS_QUERY",
        raw={
            "name": "EXT_ORDERS_QUERY",
            "type": "PostgreSQL",
            "managed": False,
            "params": {"mode": "query", "connection": "pg_ro", "query": "SELECT * FROM orders"},
            "flowOptions": {"virtualizable": False},
            "schema": {"columns": [{"name": "order_id", "type": "string"}]},
        },
    )
    ds_ext_table = FakeDataset(
        "EXT_USERS_TABLE",
        raw={
            "name": "EXT_USERS_TABLE",
            "type": "PostgreSQL",
            "managed": False,
            "params": {"mode": "table", "connection": "pg_ro", "table": "users", "schema": "public"},
            "flowOptions": {"virtualizable": False},
            "schema": {"columns": [{"name": "old_col", "type": "string"}]},
        },
        detected_columns=[{"name": "user_id", "type": "bigint"}, {"name": "email", "type": "string"}],
    )
    rec_sql_query = FakeRecipe(
        "prep_orders",
        "sql_query",
        payload="SELECT order_id FROM ext_orders",
        inputs={"main": {"items": [{"ref": "EXT_USERS_TABLE"}]}},
        outputs={"main": {"items": [{"ref": "CORE_LEDGER"}]}},
        short_desc="Prep orders",
        description="Uses sql_query for pipeline merging.",
    )
    rec_sql_script = FakeRecipe(
        "build_ledger",
        "sql_script",
        payload="INSERT INTO core_ledger SELECT * FROM src;",
        inputs={"main": {"items": [{"ref": "EXT_USERS_TABLE"}]}},
        outputs={"main": {"items": [{"ref": "CORE_LEDGER"}]}},
    )
    graph = FakeFlowGraph(
        {
            "dataset_EXT_USERS_TABLE": {
                "type": "DATASET",
                "ref": "EXT_USERS_TABLE",
                "predecessors": [],
                "successors": ["recipe_build_ledger"],
            },
            "recipe_build_ledger": {
                "type": "RECIPE",
                "subType": "sql_script",
                "ref": "build_ledger",
                "predecessors": ["dataset_EXT_USERS_TABLE"],
                "successors": ["dataset_CORE_LEDGER"],
            },
            "dataset_CORE_LEDGER": {
                "type": "DATASET",
                "ref": "CORE_LEDGER",
                "predecessors": ["recipe_build_ledger"],
                "successors": ["recipe_downstream_agg"],
            },
            "recipe_downstream_agg": {
                "type": "RECIPE",
                "subType": "grouping",
                "ref": "downstream_agg",
                "predecessors": ["dataset_CORE_LEDGER"],
                "successors": [],
            },
        }
    )
    proj = FakeProject(
        "FIN_CORE",
        name="Finance Core",
        metadata={"label": "Finance Core", "shortDesc": "Core EMEA finance flow", "description": "", "tags": ["finance"], "custom": {"kv": {}}},
        datasets=[ds_manual, ds_query, ds_ext_table],
        recipes=[rec_sql_query, rec_sql_script],
        flow=FakeProjectFlow(graph, [zone_bi]),
        wiki=FakeWiki([FakeWikiArticle("home", "Home", "# Finance Core Wiki")]),
        scenarios=[FakeScenario("nightly", "Nightly Refresh")],
    )
    conns = {
        "gp_mart": FakeConnection("gp_mart", info_error=FakeAPIError("403 Forbidden: detailsReadability", 403)),
        "pg_ro": FakeConnection(
            "pg_ro",
            info_raw={"type": "PostgreSQL"},
            settings_error=FakeAPIError("403 Forbidden: Admin required", 403),
        ),
    }
    return FakeDSSClient(node_type=node_type, dss_version=dss_version, projects=[proj], connections=conns)


class TestIntrospect(unittest.TestCase):
    def test_discover_auth_check_and_project_digest_graceful_403(self) -> None:
        client = _build_fixture_client()
        disc = discover(client, query="finance", dataset="core_ledger")
        self.assertEqual(disc["returned_count"], 1)
        self.assertEqual(disc["projects"][0]["matched_datasets"], ["CORE_LEDGER"])

        auth = auth_check(client, ProfileConfig(profile_name="design", url="https://dss.example.com", api_key="secret123"))
        self.assertEqual(auth["instance"]["node_type"], "DESIGN")
        self.assertTrue(auth["auth"]["is_personal_api_key"])
        self.assertNotIn("secret123", json.dumps(auth))

        digest = project_digest(client, project_key="FIN_CORE")
        self.assertEqual(digest["projectKey"], "FIN_CORE")
        self.assertEqual(len(digest["wiki_articles"]), 1)
        self.assertEqual(digest["wiki_articles"][0]["name"], "Home")
        # gp_mart degraded gracefully on 403; pg_ro connection info extracted cleanly from dict subclass
        gp = next(c for c in digest["connections"] if c["name"] == "gp_mart")
        self.assertEqual(gp["capability_probe"], "restricted_403")
        pg = next(c for c in digest["connections"] if c["name"] == "pg_ro")
        self.assertEqual(pg["type"], "PostgreSQL")
        raw_pg = raw_get(client, project_key="FIN_CORE", obj_type="connection", name="pg_ro")
        self.assertEqual(raw_pg["connection_type"], "PostgreSQL")
        self.assertEqual(raw_pg["raw"]["type"], "PostgreSQL")
        self.assertTrue(len(digest["warnings"]) >= 1)

        # Scenario inspection & run details match real DSSScenarioRun (.get_info) + DSSScenarioRunDetails (dict)
        sc_insp = inspect_object(client, project_key="FIN_CORE", obj_type="scenario", name="nightly")
        self.assertEqual(sc_insp["last_runs"][0]["outcome"], "SUCCESS")

    def test_version_compatibility_and_dss_lt_12_6_dq_gate(self) -> None:
        # 1) Mismatched major.minor SDK vs server emits warning and recommendation
        client_old = _build_fixture_client(dss_version="12.4.0")
        fake_sdk = types.ModuleType("dataikuapi")
        fake_sdk.__version__ = "13.2.0"  # client minor/major > server
        with patch.dict(sys.modules, {"dataikuapi": fake_sdk}):
            auth = auth_check(client_old, ProfileConfig(profile_name="design", url="https://dss.example.com", api_key="k1234"))
            self.assertEqual(auth["instance"]["dss_version"], "12.4.0")
            self.assertEqual(auth["instance"]["dataikuapi_version"], "13.2.0")
            compat = auth["instance"]["version_compatibility"]
            self.assertEqual(compat["status"], "mismatch")
            self.assertFalse(compat["compatible"])
            self.assertIn("dataiku-api-client==12.4.*", compat["recommendation"])
            self.assertTrue(any(w.get("status") == "version_mismatch" for w in auth["warnings"]))
            self.assertEqual(auth["instance"]["version_delta"]["ref"], "references/versions/dss-12.md")
            self.assertEqual(auth["instance"]["version_delta"]["dss_major"], 12)

            disc = discover(client_old, query="finance")
            self.assertEqual(disc["dss_version"], "12.4.0")
            digest = project_digest(client_old, project_key="FIN_CORE")
            self.assertEqual(digest["dss_version"], "12.4.0")
            self.assertEqual(digest["version_delta"]["ref"], "references/versions/dss-12.md")

        # 2) DSS < 12.6 skips calling get_data_quality_rules() cleanly; >= 12.6 calls it
        ds_old_inspect = inspect_object(client_old, project_key="FIN_CORE", obj_type="dataset", name="CORE_LEDGER")
        self.assertIsNone(ds_old_inspect["data_quality_rules"])
        self.assertEqual(client_old.get_project("FIN_CORE").get_dataset("CORE_LEDGER").dq_rules_calls, 0)
        self.assertTrue(any(w.get("status") == "skipped_unsupported_version" for w in ds_old_inspect["warnings"]))

        client_13 = _build_fixture_client(dss_version="13.2.1")
        ds_13_inspect = inspect_object(client_13, project_key="FIN_CORE", obj_type="dataset", name="CORE_LEDGER")
        self.assertEqual(client_13.get_project("FIN_CORE").get_dataset("CORE_LEDGER").dq_rules_calls, 1)
        self.assertEqual(ds_13_inspect["data_quality_rules"][0]["id"], "rule_1")

        # 3) Matching major.minor reports compatible
        fake_sdk_match = types.ModuleType("dataikuapi")
        fake_sdk_match.__version__ = "13.2.0"
        with patch.dict(sys.modules, {"dataikuapi": fake_sdk_match}):
            vinfo = get_version_info(client_13)
            self.assertEqual(vinfo["version_compatibility"]["status"], "compatible")
            self.assertTrue(vinfo["version_compatibility"]["compatible"])
            self.assertEqual(vinfo["version_delta"]["ref"], "references/versions/dss-13.md")

        # 4) DSS 14+ baseline emits ZERO version_delta noise (both auth-check and project-digest)
        client_14 = _build_fixture_client(dss_version="14.1.0")
        auth_14 = auth_check(client_14, ProfileConfig(profile_name="dev", url="https://dss.example.com", api_key="k1234"))
        digest_14 = project_digest(client_14, project_key="FIN_CORE")
        self.assertNotIn("version_delta", auth_14["instance"])
        self.assertNotIn("version_delta", digest_14)

        # 5) Legacy list_* fallback without as_type keyword works cleanly (e.g. DSS 11 client)
        client_11 = _build_fixture_client(dss_version="11.4.2")
        proj_11 = client_11.get_project("FIN_CORE")
        orig_list_ds = proj_11.list_datasets
        orig_list_rc = proj_11.list_recipes

        def _legacy_ds():
            return orig_list_ds()

        def _legacy_rc():
            return orig_list_rc()

        proj_11.list_datasets = _legacy_ds
        proj_11.list_recipes = _legacy_rc
        digest_11 = project_digest(client_11, project_key="FIN_CORE")
        self.assertEqual(digest_11["version_delta"]["ref"], "references/versions/dss-11.md")
        self.assertGreaterEqual(len(digest_11["datasets"]), 1)

    def test_inspect_recipe_and_explain_sql_mode(self) -> None:
        client = _build_fixture_client()
        # sql_query uses .get_payload() (not .get_code()), and .data (not .get_raw())
        r_query = inspect_object(client, project_key="FIN_CORE", obj_type="recipe", name="prep_orders")
        self.assertEqual(r_query["payload_mode"], "sql_payload")
        self.assertIn("SELECT", r_query["payload"])
        self.assertEqual(r_query["docs"]["description"], "Uses sql_query for pipeline merging.")

        r_script = inspect_object(client, project_key="FIN_CORE", obj_type="recipe", name="build_ledger")
        self.assertEqual(r_script["payload_mode"], "code")

        raw_r = raw_get(client, project_key="FIN_CORE", obj_type="recipe", name="prep_orders")
        self.assertIn("recipe", raw_r["raw"])

        exp_manual = explain_sql_mode(client, project_key="FIN_CORE", dataset_name="CORE_LEDGER")
        self.assertTrue(exp_manual["layers"]["layer1_managed_manual_ddl"]["active"])
        self.assertFalse(exp_manual["layers"]["layer2_external_sql_query"]["active"])
        self.assertEqual(exp_manual["layers"]["layer4_upstream_recipes"][0]["type"], "sql_script")

        exp_query = explain_sql_mode(client, project_key="FIN_CORE", dataset_name="EXT_ORDERS_QUERY")
        self.assertTrue(exp_query["layers"]["layer2_external_sql_query"]["active"])
        self.assertFalse(exp_query["layers"]["layer2_external_sql_query"]["can_feed_sql_recipe"])

        lin = lineage(client, project_key="FIN_CORE", obj_name="CORE_LEDGER", depth=2, column="id", include_usages=True)
        self.assertEqual(lin["upstream"][0]["ref"], "build_ledger")
        self.assertEqual(lin["downstream"][0]["ref"], "downstream_agg")
        self.assertEqual(lin["column_lineage"][0]["column"], "id")

    def test_sql_check_calls_verify_and_blocks_dml(self) -> None:
        q = FakeSQLQuery([{"name": "n", "type": "int"}], [[1], [2], [3]])
        client = FakeDSSClient(sql_query_obj=q)
        res = sql_check(client, connection="pg_ro", query="SELECT 1", limit=2)
        self.assertTrue(q.verify_called)
        self.assertEqual(res["row_count"], 2)

        with self.assertRaises(DkuToolError) as ctx:
            sql_check(client, connection="pg_ro", query="DELETE FROM users")
        self.assertEqual(ctx.exception.exit_code, 3)

    def test_audit_kb_flags_undocumented_and_stale(self) -> None:
        client = _build_fixture_client()
        with tempfile.TemporaryDirectory() as tmp:
            kb_root = Path(tmp)
            adr_dir = kb_root / "projects" / "FIN_CORE" / "adr"
            adr_dir.mkdir(parents=True)
            (adr_dir / "0009-retired.md").write_text(
                "---\nstatus: accepted\ndss_pointer_tag: kb:adr-0009\nscope:\n  datasets: [DELETED_TABLE]\n---\n# Old\n",
                encoding="utf-8",
            )
            audit = audit_kb(client, project_key="FIN_CORE", kb_root=kb_root)
            self.assertFalse(audit["clean"])
            anomalies = {a["name"]: a["anomaly"] for a in audit["undocumented_anomalies"]}
            self.assertEqual(anomalies["EXT_ORDERS_QUERY"], "external_sql_query_missing_rationale")
            self.assertEqual(anomalies["build_ledger"], "sql_script_missing_rationale")
            self.assertEqual(audit["stale_kb_references"][0]["missing_object"], "DELETED_TABLE")
            self.assertEqual(audit["orphaned_dss_adr_tags"][0]["tag"], "kb:adr-0001")


class TestMutate(unittest.TestCase):
    def test_diff_apply_snapshot_lock_and_recipe_asymmetry(self) -> None:
        client = _build_fixture_client()
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / "plan.json"
            plan = diff_plan(
                client,
                project_key="FIN_CORE",
                op="set-sql-payload",
                target="prep_orders",
                patch={"payload": "SELECT order_id, 1 AS v FROM ext_orders"},
                out_path=plan_path,
            )
            self.assertEqual(plan["tier"], "T2")

            # Applying works when unchanged
            res = apply_plan(client, plan_path=plan_path)
            self.assertTrue(res["applied"])
            self.assertIn("1 AS v", client.get_project("FIN_CORE").get_recipe("prep_orders").get_settings().get_payload())

            # Re-applying stale plan fails with snapshot mismatch (exit 3)
            with self.assertRaises(DkuToolError) as ctx:
                apply_plan(client, plan_path=plan_path)
            self.assertEqual(ctx.exception.exit_code, 3)

    def test_autodetect_clears_existing_schema_and_saves_and_blocks_managed(self) -> None:
        client = _build_fixture_client()
        with tempfile.TemporaryDirectory() as tmp:
            # Managed dataset blocked by global invariant
            with self.assertRaises(DkuToolError) as ctx:
                diff_plan(
                    client,
                    project_key="FIN_CORE",
                    op="autodetect-schema",
                    target="CORE_LEDGER",
                    out_path=Path(tmp) / "bad.json",
                )
            self.assertEqual(ctx.exception.exit_code, 3)

            # External dataset clears schema_columns, calls autodetect_settings().save()
            plan_path = Path(tmp) / "auto.json"
            diff_plan(client, project_key="FIN_CORE", op="autodetect-schema", target="EXT_USERS_TABLE", out_path=plan_path)
            res = apply_plan(client, plan_path=plan_path)
            self.assertEqual(res["verification"]["schema_columns_count"], 2)

    def test_propagate_schema_defaults_safe_and_blocks_drop_on_manual_ddl(self) -> None:
        client = _build_fixture_client()
        with tempfile.TemporaryDirectory() as tmp:
            # Default drop_and_recreate=False succeeds
            plan_path = Path(tmp) / "prop.json"
            plan = diff_plan(
                client,
                project_key="FIN_CORE",
                op="propagate-schema",
                target="prep_orders",
                patch={"scope": "recipe"},
                out_path=plan_path,
            )
            self.assertEqual(plan["tier"], "T2")
            res = apply_plan(client, plan_path=plan_path)
            self.assertFalse(res["verification"]["drop_and_recreate"])

            # Escalating drop_and_recreate=True on recipe outputting to manual-DDL dataset CORE_LEDGER is blocked!
            with self.assertRaises(DkuToolError) as ctx:
                diff_plan(
                    client,
                    project_key="FIN_CORE",
                    op="propagate-schema",
                    target="prep_orders",
                    patch={"scope": "recipe"},
                    allow_drop_and_recreate=True,
                )
            self.assertEqual(ctx.exception.exit_code, 3)

            # Dataset-scoped propagate-schema records downstream manual-DDL datasets in blast_radius & blocks drop_and_recreate
            ds_prop = diff_plan(
                client,
                project_key="FIN_CORE",
                op="propagate-schema",
                target="EXT_USERS_TABLE",
                out_path=Path(tmp) / "ds_prop.json",
            )
            self.assertIn("CORE_LEDGER", ds_prop["blast_radius"]["downstream_manual_ddl_datasets"])
            with self.assertRaises(DkuToolError) as ctx_ds:
                diff_plan(
                    client,
                    project_key="FIN_CORE",
                    op="propagate-schema",
                    target="EXT_USERS_TABLE",
                    allow_drop_and_recreate=True,
                )
            self.assertEqual(ctx_ds.exception.exit_code, 3)

    def test_automation_node_blocks_design_writes_allows_local_vars_and_jobs(self) -> None:
        client = _build_fixture_client(node_type="AUTOMATION")
        with self.assertRaises(DkuToolError) as ctx:
            diff_plan(
                client,
                project_key="FIN_CORE",
                op="set-sql-payload",
                target="prep_orders",
                patch={"payload": "SELECT 1"},
            )
        self.assertEqual(ctx.exception.exit_code, 3)

        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / "vars.json"
            diff_plan(
                client,
                project_key="FIN_CORE",
                op="update-variables",
                target="FIN_CORE",
                patch={"type": "local", "variables": {"TARGET_DB": "PROD_DB"}},
                out_path=plan_path,
            )
            res = apply_plan(client, plan_path=plan_path)
            self.assertTrue(res["applied"])

        dry = run_job(client, project_key="FIN_CORE", target="nightly", kind="scenario", execute=False)
        self.assertTrue(dry["dry_run"])
        exe = run_job(client, project_key="FIN_CORE", target="nightly", kind="scenario", execute=True)
        self.assertTrue(exe["executed"])
        self.assertEqual(exe["outcome"], "SUCCESS")

    def test_t3_delete_requires_flags_and_confirm_token(self) -> None:
        client = _build_fixture_client()
        with self.assertRaises(DkuToolError):
            diff_plan(client, project_key="FIN_CORE", op="delete-dataset", target="EXT_USERS_TABLE")

        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / "del.json"
            plan = diff_plan(
                client,
                project_key="FIN_CORE",
                op="delete-dataset",
                target="EXT_USERS_TABLE",
                allow_destructive=True,
                out_path=plan_path,
            )
            self.assertEqual(plan["tier"], "T3")
            with self.assertRaises(DkuToolError):
                apply_plan(client, plan_path=plan_path, confirm_destructive="WRONG")
            res = apply_plan(client, plan_path=plan_path, confirm_destructive="FIN_CORE:EXT_USERS_TABLE")
            self.assertTrue(res["verification"]["deleted"])

    def test_patch_recipe_docs_wiki_virtualizable_and_job_object_run(self) -> None:
        client = _build_fixture_client(node_type="DESIGN")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # patch-recipe-docs writes shortDesc/description on settings (NOT recipe.get_metadata())
            p_doc = tmp_path / "rdoc.json"
            diff_plan(
                client,
                project_key="FIN_CORE",
                op="patch-recipe-docs",
                target="build_ledger",
                patch={"shortDesc": "Custom SQL script", "description": "Uses MERGE", "tags": ["kb:sql-script"]},
                out_path=p_doc,
            )
            res_doc = apply_plan(client, plan_path=p_doc)
            self.assertEqual(res_doc["verification"]["description"], "Uses MERGE")
            self.assertNotIn("description", client.get_project("FIN_CORE").get_recipe("build_ledger").get_metadata())

            # patch-wiki creates/updates DSSWiki article
            p_wiki = tmp_path / "wiki.json"
            diff_plan(
                client,
                project_key="FIN_CORE",
                op="patch-wiki",
                target="home",
                patch={"body": "# Updated Home\nDocs here."},
                out_path=p_wiki,
            )
            res_wiki = apply_plan(client, plan_path=p_wiki)
            self.assertTrue(res_wiki["verification"]["updated"])

            # set-virtualizable respects project invariants and mutates flowOptions.virtualizable
            p_virt = tmp_path / "virt.json"
            diff_plan(
                client,
                project_key="FIN_CORE",
                op="set-virtualizable",
                target="EXT_USERS_TABLE",
                patch={"virtualizable": True},
                out_path=p_virt,
            )
            res_virt = apply_plan(client, plan_path=p_virt)
            self.assertTrue(res_virt["verification"]["virtualizable"])

        # run-job dataset & recipe dry-run and execute
        dry = run_job(client, project_key="FIN_CORE", target="EXT_USERS_TABLE", kind="dataset", execute=False)
        self.assertTrue(dry["dry_run"])
        exe = run_job(client, project_key="FIN_CORE", target="EXT_USERS_TABLE", kind="dataset", execute=True)
        self.assertEqual(exe["result"]["state"], "DONE")

    def test_patch_schema_maxlength_type_warnings_and_snapshot_lock(self) -> None:
        client = _build_fixture_client(node_type="DESIGN")
        # Give CORE_LEDGER a string column too so we can test manual-DDL vs external dataset warnings
        ledger = client.get_project("FIN_CORE").get_dataset("CORE_LEDGER")
        ledger_raw = ledger.get_settings().get_raw()
        ledger_raw["schema"]["columns"].append({"name": "note", "type": "string", "maxLength": 50})
        ledger._raw = ledger_raw

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # 1) Missing column rejected (exit 2) unless add_missing=True
            with self.assertRaises(DkuToolError) as ctx_missing:
                diff_plan(
                    client,
                    project_key="FIN_CORE",
                    op="patch-schema",
                    target="EXT_USERS_TABLE",
                    patch=parse_patch_inputs(set_items=["column=does_not_exist", "maxLength=200"]),
                )
            self.assertEqual(ctx_missing.exception.exit_code, 2)

            # 2) External dataset --set column=old_col --set maxLength=200 --set type=string
            p_ext = tmp_path / "ext_schema.json"
            plan_ext = diff_plan(
                client,
                project_key="FIN_CORE",
                op="patch-schema",
                target="EXT_USERS_TABLE",
                patch=parse_patch_inputs(set_items=["column=old_col", "maxLength=200", "type=string"]),
                out_path=p_ext,
            )
            self.assertEqual(plan_ext["tier"], "T2")
            self.assertTrue(plan_ext["diff"]["userModified"])
            self.assertIn("external database", plan_ext["diff"]["schema_warnings"][0].lower())
            self.assertTrue(len(plan_ext["blast_radius"]["downstream"]) >= 1)
            self.assertIn("downstream_propagate_hint", plan_ext["blast_radius"])

            res_ext = apply_plan(client, plan_path=p_ext)
            self.assertTrue(res_ext["applied"])
            self.assertTrue(res_ext["verification"]["userModified"])
            self.assertEqual(res_ext["verification"]["updated_columns"][0]["maxLength"], 200)

            # Stale plan rejected by snapshot hash lock (exit 3)
            with self.assertRaises(DkuToolError) as ctx_stale:
                apply_plan(client, plan_path=p_ext)
            self.assertEqual(ctx_stale.exception.exit_code, 3)

            # 3) Managed manual-DDL dataset warns about custom DDL in params & ALTER TABLE
            p_man = tmp_path / "man_schema.json"
            plan_man = diff_plan(
                client,
                project_key="FIN_CORE",
                op="patch-schema",
                target="CORE_LEDGER",
                patch={"columns": [{"name": "note", "maxLength": 500, "comment": "Expanded"}]},
                out_path=p_man,
            )
            self.assertIn("tableCreationMode='manual'", plan_man["diff"]["schema_warnings"][0])
            self.assertIn("ALTER TABLE", plan_man["diff"]["schema_warnings"][0])
            res_man = apply_plan(client, plan_path=p_man)
            self.assertEqual(res_man["verification"]["updated_columns"][0]["maxLength"], 500)
            self.assertEqual(res_man["verification"]["updated_columns"][0]["comment"], "Expanded")

            # 4) Managed auto-DDL dataset warns about ALTER TABLE on existing physical table & supports add_missing=True
            ledger._raw["params"]["tableCreationMode"] = "auto"
            p_auto = tmp_path / "auto_schema.json"
            plan_auto = diff_plan(
                client,
                project_key="FIN_CORE",
                op="patch-schema",
                target="CORE_LEDGER",
                patch={"column": "new_note", "type": "string", "maxLength": 120, "add_missing": True},
                out_path=p_auto,
            )
            self.assertIn("ALTER TABLE", plan_auto["diff"]["schema_warnings"][0])
            self.assertNotIn("tableCreationMode='manual'", plan_auto["diff"]["schema_warnings"][0])
            res_auto = apply_plan(client, plan_path=p_auto)
            self.assertEqual(res_auto["verification"]["updated_columns"][0]["name"], "new_note")
            self.assertEqual(res_auto["verification"]["updated_columns"][0]["maxLength"], 120)

    def test_dual_and_gate_contextual_checks_redshift_manual_ddl_and_float(self) -> None:
        rs_ds = FakeDataset(
            "RS_TX_AGG",
            raw={
                "name": "RS_TX_AGG",
                "type": "Redshift",
                "managed": True,
                "params": {
                    "mode": "table",
                    "connection": "rs_dw",
                    "tableCreationMode": "manual",
                    "customCreateStatement": "CREATE TABLE rs_tx_agg (id BIGINT, amount REAL)",
                },
                "flowOptions": {"virtualizable": False},
                "schema": {
                    "columns": [
                        {"name": "id", "type": "bigint"},
                        {"name": "amount", "type": "float"},
                        {"name": "rate", "type": "double"},
                    ]
                },
            },
        )
        plain_ds = FakeDataset(
            "PG_PLAIN",
            raw={
                "name": "PG_PLAIN",
                "type": "PostgreSQL",
                "managed": False,
                "params": {"mode": "table", "connection": "pg_ro", "table": "t", "schema": "public"},
                "flowOptions": {"virtualizable": False},
                "schema": {"columns": [{"name": "id", "type": "bigint"}]},
            },
        )
        rs_recipe = FakeRecipe(
            "compute_rs_tx_agg",
            "sql_query",
            payload="SELECT id, CAST(amount AS DECIMAL(18,2)) AS amount, rate FROM pg_plain",
            inputs={"main": {"items": [{"ref": "PG_PLAIN"}]}},
            outputs={"main": {"items": [{"ref": "RS_TX_AGG"}]}},
        )
        graph = FakeFlowGraph(
            {
                "dataset_PG_PLAIN": {
                    "type": "COMPUTABLE_DATASET",
                    "ref": "PG_PLAIN",
                    "predecessors": [],
                    "successors": ["recipe_compute_rs_tx_agg"],
                },
                "recipe_compute_rs_tx_agg": {
                    "type": "RUNNABLE_RECIPE",
                    "subType": "sql_query",
                    "ref": "compute_rs_tx_agg",
                    "predecessors": ["dataset_PG_PLAIN"],
                    "successors": ["dataset_RS_TX_AGG"],
                },
                "dataset_RS_TX_AGG": {
                    "type": "COMPUTABLE_DATASET",
                    "ref": "RS_TX_AGG",
                    "predecessors": ["recipe_compute_rs_tx_agg"],
                    "successors": [],
                },
            }
        )
        proj = FakeProject("RS_PROJ", datasets=[rs_ds, plain_ds], recipes=[rs_recipe], flow=FakeProjectFlow(graph, []))
        client = FakeDSSClient(node_type="DESIGN", projects=[proj])

        # 1) explain-sql-mode on Redshift + manual DDL + sql_query + float/double -> emits all 3 checks
        exp_rs = explain_sql_mode(client, project_key="RS_PROJ", dataset_name="RS_TX_AGG")
        ids_rs = [c["id"] for c in exp_rs["contextual_checks"]]
        self.assertEqual(ids_rs, ["redshift_ddl_probe", "three_way_alignment_required", "float_precision_warning"])
        float_chk = next(c for c in exp_rs["contextual_checks"] if c["id"] == "float_precision_warning")
        self.assertEqual(float_chk["columns"], ["amount", "rate"])

        # Non-Redshift / non-manual / no-float dataset -> []
        exp_plain = explain_sql_mode(client, project_key="RS_PROJ", dataset_name="PG_PLAIN")
        self.assertEqual(exp_plain["contextual_checks"], [])

        # project_digest and inspect_object never attach contextual_checks
        self.assertNotIn("contextual_checks", project_digest(client, project_key="RS_PROJ"))
        self.assertNotIn("contextual_checks", inspect_object(client, project_key="RS_PROJ", obj_type="dataset", name="RS_TX_AGG"))

        # 2) diff-plan strict AND gate: metadata & virtualizable & non-params settings emit []
        plan_meta = diff_plan(
            client,
            project_key="RS_PROJ",
            op="patch-metadata",
            target="RS_TX_AGG",
            patch={"description": "Aggregated Redshift table"},
        )
        self.assertEqual(plan_meta["contextual_checks"], [])

        plan_virt = diff_plan(
            client,
            project_key="RS_PROJ",
            op="set-virtualizable",
            target="RS_TX_AGG",
            patch={"virtualizable": True},
        )
        self.assertEqual(plan_virt["contextual_checks"], [])

        plan_non_params = diff_plan(
            client,
            project_key="RS_PROJ",
            op="patch-settings",
            target="RS_TX_AGG",
            patch={"updates": {"shortDesc": "Short note"}},
        )
        self.assertEqual(plan_non_params["contextual_checks"], [])

        # 3) diff-plan on patch-schema, params patch-settings, and set-sql-payload emits contextual_checks
        plan_schema = diff_plan(
            client,
            project_key="RS_PROJ",
            op="patch-schema",
            target="RS_TX_AGG",
            patch={"column": "amount", "type": "decimal"},
        )
        self.assertEqual(
            [c["id"] for c in plan_schema["contextual_checks"]],
            ["redshift_ddl_probe", "three_way_alignment_required", "float_precision_warning"],
        )

        plan_params = diff_plan(
            client,
            project_key="RS_PROJ",
            op="patch-settings",
            target="RS_TX_AGG",
            patch={"updates": {"params.customCreateStatement": "CREATE TABLE rs_tx_agg (id BIGINT, amount DECIMAL(18,2))"}},
        )
        self.assertEqual(
            [c["id"] for c in plan_params["contextual_checks"]],
            ["redshift_ddl_probe", "three_way_alignment_required", "float_precision_warning"],
        )

        plan_sql = diff_plan(
            client,
            project_key="RS_PROJ",
            op="set-sql-payload",
            target="compute_rs_tx_agg",
            patch={"payload": "SELECT id, amount, rate FROM pg_plain"},
        )
        self.assertEqual(
            [c["id"] for c in plan_sql["contextual_checks"]],
            ["redshift_ddl_probe", "three_way_alignment_required", "float_precision_warning"],
        )
        self.assertEqual(plan_sql["contextual_checks"][0]["dataset"], "RS_TX_AGG")

        # 4) Non-Redshift dataset with float column must NOT point to references/dialects/redshift.md
        sf_ds = FakeDataset(
            "SF_FLOAT",
            raw={
                "name": "SF_FLOAT",
                "type": "Snowflake",
                "managed": True,
                "params": {"mode": "table", "connection": "sf_dw", "tableCreationMode": "auto"},
                "schema": {"columns": [{"name": "amt", "type": "float"}]},
            },
        )
        sf_proj = FakeProject("SF_PROJ", datasets=[sf_ds], flow=FakeProjectFlow(FakeFlowGraph({}), []))
        sf_exp = explain_sql_mode(FakeDSSClient(node_type="DESIGN", projects=[sf_proj]), project_key="SF_PROJ", dataset_name="SF_FLOAT")
        self.assertEqual([c["id"] for c in sf_exp["contextual_checks"]], ["float_precision_warning"])
        self.assertEqual(sf_exp["contextual_checks"][0]["ref"], "references/sql-and-virtualization.md")
        self.assertNotIn("Redshift", sf_exp["contextual_checks"][0]["message"])

    def test_allowed_write_node_types_from_global_invariants_honored(self) -> None:
        client_staging = _build_fixture_client(node_type="STAGING_DESIGN")
        # Default global-invariants permits only DESIGN -> STAGING_DESIGN is blocked
        with self.assertRaises(DkuToolError) as ctx_def:
            diff_plan(
                client_staging,
                project_key="FIN_CORE",
                op="set-sql-payload",
                target="prep_orders",
                patch={"payload": "SELECT 1"},
            )
        self.assertEqual(ctx_def.exception.exit_code, 3)

        # Overriding allowed_write_node_types in $DKU_KB_ROOT/global-invariants.yaml takes effect
        with tempfile.TemporaryDirectory() as tmp:
            kb_root = Path(tmp)
            (kb_root / "global-invariants.yaml").write_text(
                'version: 1\nallowed_write_node_types: ["DESIGN", "STAGING_DESIGN"]\nglobal_rules: []\n',
                encoding="utf-8",
            )
            plan_path = kb_root / "staging_plan.json"
            plan = diff_plan(
                client_staging,
                project_key="FIN_CORE",
                op="set-sql-payload",
                target="prep_orders",
                patch={"payload": "SELECT 2"},
                out_path=plan_path,
                kb_root=kb_root,
            )
            self.assertEqual(plan["node_type"], "STAGING_DESIGN")
            res = apply_plan(client_staging, plan_path=plan_path, kb_root=kb_root)
            self.assertTrue(res["applied"])

    def test_pluggable_team_subtree_signal_for_parameterized_variables(self) -> None:
        param_ds = FakeDataset(
            "PARAM_ORDERS",
            raw={
                "name": "PARAM_ORDERS",
                "type": "Redshift",
                "managed": True,
                "params": {
                    "mode": "table",
                    "connection": "rs_dw",
                    "schema": "${env_schema}",
                    "table": "${tbl_prefix}_orders",
                    "tableCreationMode": "auto",
                },
                "flowOptions": {"virtualizable": False},
                "schema": {"columns": [{"name": "id", "type": "bigint"}]},
            },
        )
        plain_ds = FakeDataset(
            "STATIC_ORDERS",
            raw={
                "name": "STATIC_ORDERS",
                "type": "Redshift",
                "managed": True,
                "params": {
                    "mode": "table",
                    "connection": "rs_dw",
                    "schema": "dw",
                    "table": "static_orders",
                    "tableCreationMode": "auto",
                },
                "flowOptions": {"virtualizable": False},
                "schema": {"columns": [{"name": "id", "type": "bigint"}]},
            },
        )
        recipe = FakeRecipe(
            "build_param_orders",
            "sql_query",
            payload="SELECT id FROM ${src_schema}.raw_orders",
            inputs={"main": {"items": [{"ref": "STATIC_ORDERS"}]}},
            outputs={"main": {"items": [{"ref": "PARAM_ORDERS"}]}},
        )
        graph = FakeFlowGraph(
            {
                "dataset_STATIC_ORDERS": {
                    "type": "COMPUTABLE_DATASET",
                    "ref": "STATIC_ORDERS",
                    "predecessors": [],
                    "successors": ["recipe_build_param_orders"],
                },
                "recipe_build_param_orders": {
                    "type": "RUNNABLE_RECIPE",
                    "subType": "sql_query",
                    "ref": "build_param_orders",
                    "predecessors": ["dataset_STATIC_ORDERS"],
                    "successors": ["dataset_PARAM_ORDERS"],
                },
                "dataset_PARAM_ORDERS": {
                    "type": "COMPUTABLE_DATASET",
                    "ref": "PARAM_ORDERS",
                    "predecessors": ["recipe_build_param_orders"],
                    "successors": [],
                },
            }
        )
        proj = FakeProject(
            "PARAM_PROJ",
            datasets=[param_ds, plain_ds],
            recipes=[recipe],
            flow=FakeProjectFlow(graph, []),
            variables={"standard": {"env_schema": "dev_dw", "tbl_prefix": "v1"}, "local": {}},
        )
        client = FakeDSSClient(node_type="DESIGN", projects=[proj])

        with tempfile.TemporaryDirectory() as tmp:
            kb_root = Path(tmp)
            (kb_root / "trees").mkdir(parents=True)
            (kb_root / "trees" / "index.yaml").write_text(
                "\n".join(
                    [
                        "version: 1",
                        "subtrees:",
                        "  external_ci_variables:",
                        '    trigger_domains: ["orchestrator", "variable"]',
                        '    live_signals: ["parameterized_variables"]',
                        '    file: "trees/external-ci-variables.yaml"',
                    ]
                ),
                encoding="utf-8",
            )
            (kb_root / "trees" / "external-ci-variables.yaml").write_text("version: 1\ntree: {}\n", encoding="utf-8")

            # Parameterized dataset triggers signal and matched_team_trees across P0/explain/plan
            insp_param = inspect_object(client, project_key="PARAM_PROJ", obj_type="dataset", name="PARAM_ORDERS", kb_root=kb_root)
            self.assertEqual(insp_param["detected_signals"], ["parameterized_variables"])
            self.assertEqual([t["id"] for t in insp_param["matched_team_trees"]], ["external_ci_variables"])

            exp_param = explain_sql_mode(client, project_key="PARAM_PROJ", dataset_name="PARAM_ORDERS", kb_root=kb_root)
            self.assertEqual(exp_param["detected_signals"], ["parameterized_variables"])
            self.assertEqual([t["id"] for t in exp_param["matched_team_trees"]], ["external_ci_variables"])

            digest = project_digest(client, project_key="PARAM_PROJ", kb_root=kb_root)
            self.assertEqual(digest["detected_signals"], ["parameterized_variables"])
            self.assertEqual(digest["kb_status"]["team_trees_count"], 1)

            # Static dataset emits zero signals and zero matched team subtrees
            insp_static = inspect_object(client, project_key="PARAM_PROJ", obj_type="dataset", name="STATIC_ORDERS", kb_root=kb_root)
            self.assertEqual(insp_static["detected_signals"], [])
            self.assertEqual(insp_static["matched_team_trees"], [])

            exp_static = explain_sql_mode(client, project_key="PARAM_PROJ", dataset_name="STATIC_ORDERS", kb_root=kb_root)
            self.assertEqual(exp_static["detected_signals"], [])
            self.assertEqual(exp_static["matched_team_trees"], [])

            # update-variables diff-plan also surfaces team subtree signal
            plan_vars = diff_plan(
                client,
                project_key="PARAM_PROJ",
                op="update-variables",
                target="PARAM_PROJ",
                patch={"variables": {"standard": {"env_schema": "uat_dw"}}},
                kb_root=kb_root,
            )
            self.assertEqual(plan_vars["detected_signals"], ["parameterized_variables"])
            self.assertEqual([t["id"] for t in plan_vars["matched_team_trees"]], ["external_ci_variables"])


if __name__ == "__main__":
    unittest.main()
