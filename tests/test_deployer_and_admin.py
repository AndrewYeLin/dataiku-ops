"""Unit tests for P2 Deployer/Bundles (offline .zip + live APIs) and P3 Platform Admin."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import tests  # noqa: F401
from dku_tool.admin import (
    admin_code_envs,
    admin_connections,
    admin_globals,
    admin_logs,
    admin_plugins,
    admin_users,
    apply_admin_plan,
)
from dku_tool.client import DkuToolError
from dku_tool.deployer import (
    apply_deployer_plan,
    bundle_activate,
    bundle_diff,
    bundle_export,
    bundle_import,
    bundle_inspect,
    bundle_list,
    deployer_status,
    deployer_update,
)
from tests.fakes import FakeAPIError, FakeConnection, FakeDSSClient, FakeProject, FakeSimpleRaw


def _make_bundle_zip(
    path: Path,
    *,
    bundle_id: str = "v1",
    project_key: str = "FIN_CORE",
    use_project_config_prefix: bool = True,
    manual_ddl: bool = True,
    sql_payload: str = "SELECT * FROM orders",
    var_env: str = "prod",
    include_static_data: bool = True,
) -> Path:
    prefix = "project_config/" if use_project_config_prefix else ""
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "bundle_info.json",
            json.dumps({"bundleId": bundle_id, "projectKey": project_key, "releaseNotes": f"Release {bundle_id}"}),
        )
        zf.writestr(
            f"{prefix}params.json",
            json.dumps(
                {
                    "projectKey": project_key,
                    "name": "Finance Core",
                    "shortDesc": "Core finance",
                    "tags": ["finance"],
                    "settings": {"sqlPipelines": True},
                    "flowZones": [{"id": "default", "name": "Default"}],
                }
            ),
        )
        zf.writestr(
            f"{prefix}variables.json",
            json.dumps(
                {
                    "standard": {"TARGET_ENV": var_env, "API_SECRET": "do-not-leak"},
                    "local": {"REGION": "EMEA"},
                }
            ),
        )
        zf.writestr(
            f"{prefix}lib/external-libraries.json",
            json.dumps({"gitReferences": {}}),
        )
        zf.writestr(
            f"{prefix}datasets/CORE_LEDGER.json",
            json.dumps(
                {
                    "name": "CORE_LEDGER",
                    "type": "Greenplum",
                    "managed": True,
                    "params": {
                        "mode": "table",
                        "connection": "gp_mart",
                        "tableCreationMode": "manual" if manual_ddl else "auto",
                    },
                    "flowOptions": {"virtualizable": False},
                    "schema": {"columns": [{"name": "id", "type": "bigint"}]},
                    "tags": ["kb:adr-0001"],
                }
            ),
        )
        zf.writestr(
            f"{prefix}datasets/EXT_Q.json",
            json.dumps(
                {
                    "name": "EXT_Q",
                    "type": "PostgreSQL",
                    "managed": False,
                    "params": {"mode": "query", "connection": "pg_ro", "query": "SELECT 1"},
                    "flowOptions": {"virtualizable": False},
                    "schema": {"columns": []},
                }
            ),
        )
        zf.writestr(
            f"{prefix}recipes/prep_orders.json",
            json.dumps(
                {
                    "name": "prep_orders",
                    "type": "sql_query",
                    "inputs": {"main": {"items": [{"ref": "EXT_Q"}]}},
                    "outputs": {"main": {"items": [{"ref": "CORE_LEDGER"}]}},
                    "shortDesc": "Prep",
                }
            ),
        )
        zf.writestr(f"{prefix}recipes/prep_orders.sql", sql_payload)
        zf.writestr(f"{prefix}scenarios/nightly.json", json.dumps({"id": "nightly", "name": "Nightly", "type": "step_based", "active": True}))
        zf.writestr(f"{prefix}wiki/articles/home.md", "# Wiki Home")
        if include_static_data:
            zf.writestr("data/lookup_csv/part-000.csv", "a,b\n1,2\n")
    return path


class _FakeStream:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self.closed = False

    def __enter__(self) -> "_FakeStream":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.closed = True

    def iter_content(self, chunk_size: int = 65536):
        yield self._payload


class _FakeBundleProject(FakeProject):
    def __init__(self, project_key: str, stream_bytes: bytes = b"PK\x03\x04fakezip") -> None:
        super().__init__(project_key)
        self.exported: list[str] = []
        self.imported_bytes: list[bytes] = []
        self.preloaded: list[str] = []
        self.activated: list[str] = []
        self._stream = _FakeStream(stream_bytes)

    def list_exported_bundles(self) -> dict:
        return {"bundles": [{"bundleId": b} for b in self.exported]}

    def export_bundle(self, bundle_id: str, **kwargs) -> dict:
        self.exported.append(bundle_id)
        return {"bundleId": bundle_id, "exported": True}

    def get_exported_bundle_archive_stream(self, bundle_id: str) -> _FakeStream:
        return self._stream

    def list_imported_bundles(self) -> dict:
        return {"bundles": [{"bundleId": "v1"}, {"bundleId": "v2"}]}

    def import_bundle_from_stream(self, fp) -> dict:
        data = fp.read()
        self.imported_bytes.append(data)
        return {"bundleId": "v2"}

    def preload_bundle(self, bundle_id: str) -> dict:
        self.preloaded.append(bundle_id)
        return {"bundleId": bundle_id, "preloaded": True}

    def activate_bundle(self, bundle_id: str, scenarios_to_enable=None) -> dict:
        self.activated.append(bundle_id)
        return {"bundleId": bundle_id, "activated": True, "messages": []}


class _FakeDeployerDeploymentStatus:
    def __init__(self, health: str = "HEALTHY", urls: list[str] | None = None) -> None:
        self._health = health
        self._urls = urls

    def get_health(self) -> str:
        return self._health

    def get_health_messages(self) -> dict:
        return {"messages": []}

    def get_light(self) -> dict:
        return {"health": self._health}

    def get_service_urls(self):
        return self._urls


class _FakeDeployerDeploymentSettings:
    def __init__(self, raw: dict) -> None:
        self._raw = dict(raw)
        self.saved = False

    @property
    def bundle_id(self):
        return self._raw.get("bundleId")

    @bundle_id.setter
    def bundle_id(self, value: str) -> None:
        self._raw["bundleId"] = value

    def set_single_version(self, version: str) -> None:
        self._raw["version"] = version

    def get_raw(self) -> dict:
        return self._raw

    def save(self) -> None:
        self.saved = True


class _FakeDeployerDeployment:
    def __init__(self, dep_id: str, settings_raw: dict, urls: list[str] | None = None) -> None:
        self.id = dep_id
        self.settings = _FakeDeployerDeploymentSettings(settings_raw)
        self._urls = urls
        self.updates_started = 0

    def get_status(self) -> _FakeDeployerDeploymentStatus:
        return _FakeDeployerDeploymentStatus(urls=self._urls)

    def get_settings(self) -> _FakeDeployerDeploymentSettings:
        return self.settings

    def start_update(self):
        self.updates_started += 1
        return FakeSimpleRaw({"updated": True})


class _FakeDeployerProjectStatus:
    def __init__(self, bundles: list[dict]) -> None:
        self._bundles = bundles

    def get_bundles(self) -> list[dict]:
        return self._bundles


class _FakeDeployerProject:
    """Deliberately omits list_bundles() / get_bundle() to mirror real DSSProjectDeployerProject."""

    def __init__(self, pid: str, bundles: list[dict]) -> None:
        self.id = pid
        self._bundles = bundles

    def get_status(self) -> _FakeDeployerProjectStatus:
        return _FakeDeployerProjectStatus(self._bundles)


class _FakeProjectDeployer:
    def __init__(self) -> None:
        self.dep = _FakeDeployerDeployment(
            "fin-prod",
            {"id": "fin-prod", "publishedProjectKey": "FIN_CORE", "infraId": "prod-auto", "bundleId": "v1"},
        )
        self.proj = _FakeDeployerProject("FIN_CORE", [{"id": "v1"}, {"id": "v2"}])

    def list_deployments(self, as_objects: bool = True):
        return [self.dep]

    def get_deployment(self, dep_id: str):
        return self.dep

    def list_projects(self, as_objects: bool = True):
        return [self.proj]

    def get_project(self, pid: str):
        return self.proj

    def list_infras(self, as_objects: bool = False):
        return [{"id": "prod-auto", "stage": "PROD"}]


class _FakeAPIServiceStatus:
    def get_versions(self):
        return [{"id": "v1"}]


class _FakeAPIService:
    def __init__(self, sid: str) -> None:
        self.id = sid

    def get_status(self):
        return _FakeAPIServiceStatus()


class _FakeAPIDeployer:
    def __init__(self) -> None:
        self.dep = _FakeDeployerDeployment(
            "scoring-prod",
            {"id": "scoring-prod", "serviceId": "scoring", "infraId": "api-prod", "version": "v1"},
            urls=["https://api.example.com/scoring"],
        )

    def list_deployments(self, as_objects: bool = True):
        return [self.dep]

    def get_deployment(self, dep_id: str):
        return self.dep

    def list_services(self, as_objects: bool = True):
        return [_FakeAPIService("scoring")]

    def list_infras(self, as_objects: bool = False):
        return [{"id": "api-prod", "stage": "PROD"}]


class _FakeCodeEnvSettings:
    def __init__(self, is_automation: bool = False) -> None:
        self._is_automation = is_automation

    def get_raw(self):
        return {"envName": "py311", "envLang": "PYTHON", "versions": [{"id": "v1"}] if self._is_automation else None}

    def get_required_packages(self, as_list: bool = False):
        return ["pandas==2.2.0", "numpy"]


class _FakeAutomationCodeEnvSettings:
    def get_raw(self):
        return {"envName": "py311", "envLang": "PYTHON", "versions": [{"id": "v1"}]}

    def get_version(self, version_id=None):
        return _FakeCodeEnvSettings(is_automation=True)


class _FakeCodeEnv:
    def __init__(self, *, automation: bool = False, deny_update: bool = False) -> None:
        self._automation = automation
        self._deny_update = deny_update
        self.updated = False

    def get_settings(self):
        return _FakeAutomationCodeEnvSettings() if self._automation else _FakeCodeEnvSettings(False)

    def list_usages(self):
        return [{"projectKey": "FIN_CORE", "objectType": "RECIPE", "objectId": "py_prep"}]

    def update_packages(self, wait: bool = True):
        if self._deny_update:
            raise FakeAPIError("403 Forbidden: Requires Manage code envs", status_code=403)
        self.updated = True
        return {"messages": ["Updated py311"]}


class _FakePluginUsages:
    def __init__(self) -> None:
        self.missing_types = []
        self.usages = [{"projectKey": "FIN_CORE"}]

    def maybe_used(self) -> bool:
        return True


class _FakePlugin:
    def __init__(self, deny_update: bool = False) -> None:
        self._deny_update = deny_update
        self.updated_from_git = None

    def get_settings(self):
        return FakeSimpleRaw({"id": "my-plugin", "codeEnvName": "py311"})

    def list_usages(self):
        return _FakePluginUsages()

    def update_from_git(self, repository_url: str, checkout: str = "master"):
        if self._deny_update:
            raise FakeAPIError("403 Forbidden: Develop plugins required", status_code=403)
        self.updated_from_git = (repository_url, checkout)
        return {"updated": True}


class _FakeP2P3Client(FakeDSSClient):
    def __init__(
        self,
        *,
        node_type: str = "DESIGN",
        is_admin: bool = False,
        automation_code_env: bool = False,
        projects: list[FakeProject] | None = None,
    ) -> None:
        super().__init__(
            node_type=node_type,
            projects=projects,
            connections={
                "gp_mart": FakeConnection(
                    "gp_mart",
                    info_error=None if is_admin else FakeAPIError("403 Forbidden: detailsReadability", 403),
                    settings_error=None if is_admin else FakeAPIError("403 Forbidden: Admin required", 403),
                )
            },
        )
        self._is_admin = is_admin
        self._pd = _FakeProjectDeployer()
        self._ad = _FakeAPIDeployer()
        self._ce = _FakeCodeEnv(automation=automation_code_env, deny_update=not is_admin)
        self._plugin = _FakePlugin(deny_update=not is_admin)

    def get_projectdeployer(self):
        return self._pd

    def get_apideployer(self):
        return self._ad

    # P3 Admin vs Personal API key methods
    def get_own_user(self):
        class _Own:
            def get_settings(self_inner):
                return FakeSimpleRaw({"login": "jane.doe", "userProperties": {"team": "fin"}})

        return _Own()

    def list_users(self, as_objects: bool = False, include_settings: bool = False):
        if not self._is_admin:
            raise FakeAPIError("403 Forbidden: Admin privileges required", status_code=403)
        return [{"login": "jane.doe", "enabled": True}]

    def list_users_info(self):
        return [{"login": "jane.doe", "displayName": "Jane Doe"}]

    def list_groups(self):
        if not self._is_admin:
            raise FakeAPIError("403 Forbidden: Admin privileges required", status_code=403)
        return [{"name": "data_engineers"}]

    def list_groups_info(self):
        return [{"name": "data_engineers", "sourceType": "LOCAL"}]

    def list_code_envs(self, as_objects: bool = False):
        if not self._is_admin:
            raise FakeAPIError("403 Forbidden: Admin privileges required", status_code=403)
        return [{"envLang": "PYTHON", "envName": "py311"}]

    def get_code_env(self, lang: str, name: str):
        return self._ce

    def list_plugins(self):
        if not self._is_admin:
            raise FakeAPIError("403 Forbidden: Admin privileges required", status_code=403)
        return [{"id": "my-plugin", "version": "1.0.0"}]

    def get_plugin(self, plugin_id: str):
        return self._plugin

    def list_connections(self, as_type: str = "dictitems"):
        if not self._is_admin:
            raise FakeAPIError("403 Forbidden: Admin privileges required", status_code=403)
        return {"gp_mart": {"type": "Greenplum"}}

    def get_global_variables(self):
        if not self._is_admin:
            raise FakeAPIError("403 Forbidden: Admin privileges required", status_code=403)
        return {"ORG_ENV": "prod"}

    def get_general_settings(self):
        if not self._is_admin:
            raise FakeAPIError("403 Forbidden: Admin privileges required", status_code=403)
        return FakeSimpleRaw({"maxRunningJobs": 8})

    def get_licensing_status(self):
        if not self._is_admin:
            raise FakeAPIError("403 Forbidden: Admin privileges required", status_code=403)
        return {"edition": "Enterprise"}

    def list_logs(self):
        if not self._is_admin:
            raise FakeAPIError("403 Forbidden: Admin privileges required", status_code=403)
        return ["backend.log"]

    def get_log(self, name: str):
        if not self._is_admin:
            raise FakeAPIError("403 Forbidden: Admin privileges required", status_code=403)
        return "line1\nline2\nline3"


class TestOfflineBundlesAndLiveDeployer(unittest.TestCase):
    def test_offline_bundle_inspect_and_diff_both_layouts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            z1 = _make_bundle_zip(tmp_path / "b1.zip", bundle_id="v1", use_project_config_prefix=True, manual_ddl=True)
            z2 = _make_bundle_zip(
                tmp_path / "b2.zip",
                bundle_id="v2",
                use_project_config_prefix=False,
                manual_ddl=False,
                sql_payload="SELECT 42",
                var_env="staging",
                include_static_data=False,
            )

            info1 = bundle_inspect(z1)
            self.assertEqual(info1["bundleId"], "v1")
            self.assertEqual(info1["projectKey"], "FIN_CORE")
            self.assertEqual(info1["config_prefix"], "project_config/")
            self.assertEqual(info1["variables"]["standard"]["API_SECRET"], "<redacted>")
            self.assertEqual(info1["sql_mode_summary"]["manual_ddl_datasets"], ["CORE_LEDGER"])
            self.assertEqual(info1["sql_mode_summary"]["external_query_datasets"], ["EXT_Q"])
            self.assertEqual(info1["bundled_static_artifacts_count"], 1)

            info2 = bundle_inspect(z2)
            self.assertEqual(info2["config_prefix"], "<root>")
            self.assertEqual(info2["sql_mode_summary"]["manual_ddl_datasets"], [])

            diff = bundle_diff(z1, z2)
            self.assertEqual(diff["old_bundleId"], "v1")
            self.assertEqual(diff["new_bundleId"], "v2")
            self.assertEqual(diff["datasets_diff"]["changed"][0]["name"], "CORE_LEDGER")
            self.assertEqual(diff["recipes_diff"]["changed"][0]["name"], "prep_orders")
            self.assertIn("TARGET_ENV", diff["variables_diff"]["standard"]["changed"])

    def test_live_bundle_export_import_activate_and_deployer_status_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            archive = _make_bundle_zip(tmp_path / "upload.zip", bundle_id="v2")

            proj_design = _FakeBundleProject("FIN_CORE")
            client_design = _FakeP2P3Client(node_type="DESIGN", projects=[proj_design])
            out_dl = tmp_path / "downloaded.zip"

            exp = bundle_export(client_design, project_key="FIN_CORE", bundle_id="v2", out_zip=out_dl, execute=True)
            self.assertTrue(exp["executed"])
            self.assertTrue(out_dl.exists())
            self.assertTrue(proj_design._stream.closed)

            bl = bundle_list(client_design, project_key="FIN_CORE", source="exported")
            self.assertEqual(bl["exported"]["bundles"][0]["bundleId"], "v2")

            # Automation import & activate
            proj_auto = _FakeBundleProject("FIN_CORE")
            client_auto = _FakeP2P3Client(node_type="AUTOMATION", projects=[proj_auto])

            # bundle-import with bundle-id alone (no --bundle-zip and no --preload) must reject silent no-op
            with self.assertRaises(DkuToolError) as ctx_imp:
                bundle_import(client_auto, project_key="FIN_CORE", bundle_id="v2", execute=True)
            self.assertEqual(ctx_imp.exception.exit_code, 2)

            imp_dry = bundle_import(client_auto, project_key="FIN_CORE", archive=archive, preload=True, execute=False)
            self.assertTrue(imp_dry["dry_run"])
            self.assertEqual(imp_dry["offline_inspection"]["bundleId"], "v2")

            imp_exec = bundle_import(client_auto, project_key="FIN_CORE", archive=archive, preload=True, execute=True)
            self.assertTrue(imp_exec["executed"])
            self.assertEqual(proj_auto.preloaded, ["v2"])

            act_plan = tmp_path / "activate.json"
            bundle_activate(client_auto, project_key="FIN_CORE", bundle_id="v2", execute=False, plan_out=act_plan)
            with self.assertRaises(DkuToolError):
                bundle_activate(client_auto, project_key="FIN_CORE", bundle_id="v2", execute=True, confirm="BAD")
            act_res = apply_deployer_plan(client_auto, plan_path=act_plan, confirm="FIN_CORE:v2")
            self.assertTrue(act_res["executed"])
            self.assertEqual(proj_auto.activated, ["v2"])

            # Deployer status uses get_status().get_bundles() (NOT list_bundles)
            client_dep = _FakeP2P3Client(node_type="DEPLOYER")
            status = deployer_status(client_dep, kind="all")
            self.assertEqual(status["project_deployer"]["projects"][0]["bundles"][0]["id"], "v1")
            self.assertEqual(status["api_deployer"]["services"][0]["versions"][0]["id"], "v1")
            self.assertIn("service_urls", status["api_deployer"]["deployments"][0])

            # deployer_update blocks AUTOMATION, warns on DESIGN, succeeds on DEPLOYER with post_update_health
            with self.assertRaises(DkuToolError) as ctx_auto_dep:
                deployer_update(client_auto, deployment_id="fin-prod", bundle_id="v2", execute=False)
            self.assertEqual(ctx_auto_dep.exception.exit_code, 3)

            upd_design = deployer_update(client_design, deployment_id="fin-prod", bundle_id="v2", execute=False)
            self.assertTrue(any(w["status"] == "node_type_warning" for w in upd_design["warnings"]))

            upd_plan = tmp_path / "dep_upd.json"
            deployer_update(client_dep, deployment_id="fin-prod", bundle_id="v2", kind="project", execute=False, plan_out=upd_plan)
            upd_res = apply_deployer_plan(client_dep, plan_path=upd_plan, confirm="fin-prod")
            self.assertTrue(upd_res["executed"])
            self.assertEqual(upd_res["post_update_health"], "HEALTHY")
            self.assertEqual(client_dep._pd.dep.settings.bundle_id, "v2")
            self.assertEqual(client_dep._pd.dep.updates_started, 1)


class TestAdminGraceful403AndGates(unittest.TestCase):
    def test_personal_api_key_graceful_403_degradation(self) -> None:
        client = _FakeP2P3Client(is_admin=False, automation_code_env=True)

        u_own = admin_users(client, own=True)
        self.assertEqual(u_own["own_user_settings"]["login"], "jane.doe")

        u_list = admin_users(client)
        self.assertEqual(u_list["source"], "list_users_info_non_admin_fallback")
        self.assertEqual(u_list["warnings"][0]["status"], "restricted_403")

        g_list = admin_users(client, list_groups=True)
        self.assertEqual(g_list["source"], "list_groups_info_non_admin_fallback")

        ce_list = admin_code_envs(client)
        self.assertEqual(ce_list["status"], "restricted_403")

        # Automation versioned code env inspection works via get_version()
        ce_insp = admin_code_envs(client, lang="PYTHON", name="py311", action="inspect", include_usages=True)
        self.assertEqual(ce_insp["code_env"]["env_mode"], "automation_versioned")
        self.assertIn("pandas==2.2.0", ce_insp["code_env"]["required_packages"])

        conns = admin_connections(client)
        self.assertEqual(conns["accessible_connection_names"], ["gp_mart"])
        self.assertEqual(conns["warnings"][0]["status"], "restricted_403")

        globs = admin_globals(client, section="all")
        self.assertEqual(len(globs["warnings"]), 3)

        logs = admin_logs(client, name="backend.log")
        self.assertEqual(logs["status"], "restricted_403")

        # Mutating 403 raises exit code 4
        with self.assertRaises(DkuToolError) as ctx:
            admin_code_envs(client, lang="PYTHON", name="py311", action="update-packages", execute=True, confirm="py311")
        self.assertEqual(ctx.exception.exit_code, 4)

    def test_admin_mutations_with_confirm_and_plan(self) -> None:
        client = _FakeP2P3Client(is_admin=True)
        with tempfile.TemporaryDirectory() as tmp:
            p_env = Path(tmp) / "ce.json"
            dry = admin_code_envs(
                client, lang="PYTHON", name="py311", action="update-packages", execute=False, plan_out=p_env
            )
            self.assertTrue(dry["dry_run"])
            res = apply_admin_plan(client, plan_path=p_env, confirm="py311")
            self.assertTrue(res["executed"])
            self.assertTrue(client._ce.updated)

            p_plug = Path(tmp) / "plug.json"
            admin_plugins(
                client,
                plugin_id="my-plugin",
                action="update-from-git",
                git_url="https://git.example.com/plugin.git",
                branch="v2",
                execute=False,
                plan_out=p_plug,
            )
            res_p = apply_admin_plan(client, plan_path=p_plug, confirm="my-plugin")
            self.assertTrue(res_p["executed"])
            self.assertEqual(client._plugin.updated_from_git, ("https://git.example.com/plugin.git", "v2"))

        logs = admin_logs(client, name="backend.log", tail=2)
        self.assertEqual(logs["lines"], ["line2", "line3"])


if __name__ == "__main__":
    unittest.main()
