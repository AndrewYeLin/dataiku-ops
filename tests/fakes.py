"""Clean fake DSSClient hierarchy matching verified dataikuapi quirks for unit tests."""

from __future__ import annotations

import copy
import json
from typing import Any


class FakeAPIError(Exception):
    """Simulated HTTP/Dataiku API error carrying an optional status_code."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class FakeInstanceInfo:
    def __init__(
        self,
        node_type: str = "DESIGN",
        node_id: str = "dss-dev",
        node_name: str = "DSS Dev",
        dss_version: str | None = "13.2.1",
    ) -> None:
        self.node_type = node_type
        self.node_id = node_id
        self.node_name = node_name
        self.raw: dict[str, Any] = {"nodeType": node_type, "nodeId": node_id, "nodeName": node_name}
        if dss_version is not None:
            self.raw["dssVersion"] = dss_version


class FakeSimpleRaw:
    def __init__(self, raw: dict[str, Any], on_save: Any = None) -> None:
        self._raw = copy.deepcopy(raw)
        self._on_save = on_save

    def get_raw(self) -> dict[str, Any]:
        return self._raw

    def save(self) -> None:
        if self._on_save:
            self._on_save(self._raw)


class FakeConnectionInfo(dict):
    """Mirrors real DSSConnectionInfo (a dict subclass with .get_type() and NO .get_raw()/.type)."""

    def __init__(self, raw: dict[str, Any]) -> None:
        super().__init__(raw)

    def get_type(self) -> str | None:
        return self.get("type")

    def get_params(self) -> dict[str, Any]:
        return dict(self.get("params") or {})

    def get_credential_mode(self) -> str | None:
        return self.get("credentialMode")


class FakeConnection:
    def __init__(
        self,
        name: str,
        *,
        info_raw: dict[str, Any] | None = None,
        settings_raw: dict[str, Any] | None = None,
        info_error: Exception | None = None,
        settings_error: Exception | None = None,
    ) -> None:
        self.name = name
        self._info_raw = info_raw or {"type": "PostgreSQL", "params": {}}
        self._settings_raw = settings_raw or {"name": name, "type": "PostgreSQL", "allowWrite": True}
        self._info_error = info_error
        self._settings_error = settings_error

    def get_info(self, contextual_project_key: str | None = None) -> FakeConnectionInfo:
        if self._info_error:
            raise self._info_error
        return FakeConnectionInfo(self._info_raw)

    def get_settings(self) -> FakeSimpleRaw:
        if self._settings_error:
            raise self._settings_error
        return FakeSimpleRaw(self._settings_raw, on_save=lambda r: self._settings_raw.update(r))


class FakeDatasetSettings:
    def __init__(self, dataset: "FakeDataset") -> None:
        self._dataset = dataset
        self._raw = copy.deepcopy(dataset._raw)

    @property
    def short_description(self) -> str | None:
        return self._raw.get("shortDesc")

    @short_description.setter
    def short_description(self, value: str) -> None:
        self._raw["shortDesc"] = value

    @property
    def description(self) -> str | None:
        return self._raw.get("description")

    @description.setter
    def description(self, value: str) -> None:
        self._raw["description"] = value

    @property
    def tags(self) -> list[str]:
        return self._raw.setdefault("tags", [])

    @tags.setter
    def tags(self, value: list[str]) -> None:
        self._raw["tags"] = list(value)

    @property
    def schema_columns(self) -> list[dict[str, Any]]:
        return self._raw.setdefault("schema", {}).setdefault("columns", [])

    def get_raw(self) -> dict[str, Any]:
        return self._raw

    def save(self) -> None:
        self._dataset._raw = copy.deepcopy(self._raw)
        self._dataset._metadata["tags"] = list(self._raw.get("tags", []))
        if "description" in self._raw:
            self._dataset._metadata["description"] = self._raw["description"]
        self._dataset.save_count += 1


class FakeDataset:
    def __init__(
        self,
        name: str,
        raw: dict[str, Any],
        *,
        metadata: dict[str, Any] | None = None,
        usages: list[dict[str, Any]] | None = None,
        zone: Any = None,
        detected_columns: list[dict[str, Any]] | None = None,
    ) -> None:
        self.name = name
        self.id = name
        self._raw = copy.deepcopy(raw)
        self._metadata = copy.deepcopy(
            metadata
            or {
                "label": name,
                "description": raw.get("description", ""),
                "tags": list(raw.get("tags", [])),
                "checklists": {"checklists": []},
                "custom": {"kv": {}},
            }
        )
        self._usages = usages or []
        self._zone = zone
        self._detected_columns = detected_columns or [{"name": "id", "type": "bigint"}]
        self.save_count = 0
        self.autodetect_calls = 0
        self.dq_rules_calls = 0
        self.build_calls: list[dict[str, Any]] = []
        self.deleted = False
        self.cleared = False

    def get_settings(self) -> FakeDatasetSettings:
        return FakeDatasetSettings(self)

    def get_metadata(self) -> dict[str, Any]:
        return copy.deepcopy(self._metadata)

    def set_metadata(self, meta: dict[str, Any]) -> None:
        self._metadata = copy.deepcopy(meta)
        self._raw["tags"] = list(meta.get("tags", []))
        if "description" in meta:
            self._raw["description"] = meta["description"]

    def get_schema(self) -> dict[str, Any]:
        return copy.deepcopy(self._raw.get("schema", {"columns": []}))

    def set_schema(self, schema: dict[str, Any]) -> None:
        self._raw["schema"] = copy.deepcopy(schema)

    def autodetect_settings(self, infer_storage_types: bool = False) -> FakeDatasetSettings:
        self.autodetect_calls += 1
        if self._raw.get("managed"):
            raise FakeAPIError("Cannot autodetect settings on a managed dataset", status_code=400)
        new_settings = FakeDatasetSettings(self)
        # Real DSS autodetect_settings only fills schema when schema_columns is empty!
        if not new_settings.schema_columns:
            new_settings._raw.setdefault("schema", {})["columns"] = copy.deepcopy(self._detected_columns)
        # Does NOT save automatically!
        return new_settings

    def get_info(self) -> FakeSimpleRaw:
        return FakeSimpleRaw({"lastBuildStartTime": 1700000000, "isLastBuildSuccessful": True})

    def get_usages(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._usages)

    def get_zone(self) -> Any:
        return self._zone

    def get_column_lineage(self, column: str, max_dataset_count: int | None = None) -> list[dict[str, Any]]:
        return [{"dataset": self.name, "column": column}]

    def build(self, job_type: str = "NON_RECURSIVE_FORCED_BUILD", partitions: Any = None, wait: bool = True) -> dict[str, Any]:
        call = {"job_type": job_type, "partitions": partitions, "wait": wait}
        self.build_calls.append(call)
        return {"state": "DONE", **call}

    def delete(self, drop_data: bool = False) -> None:
        self.deleted = True

    def clear(self, partitions: Any = None) -> None:
        self.cleared = True

    def get_object_discussions(self) -> Any:
        return FakeObjectDiscussions([])

    def get_data_quality_rules(self) -> Any:
        self.dq_rules_calls += 1

        class _FakeRuleSet:
            def list_rules(self, as_type: str = "dict") -> list[dict[str, Any]]:
                return [{"id": "rule_1", "name": "not_null_id"}]

        return _FakeRuleSet()


class FakeRequiredSchemaUpdates:
    def __init__(self, recipe: "FakeRecipe", required: bool = True) -> None:
        self._recipe = recipe
        self._required = required
        # Mirrors real dataikuapi: drop_and_recreate defaults to True!
        self.drop_and_recreate = True
        self.synchronize_metastore = True
        self.data = {"totalIncompatibilities": 1 if required else 0}

    def any_action_required(self) -> bool:
        return self._required

    def apply(self) -> None:
        self._recipe.schema_updates_applied.append(
            {"drop_and_recreate": self.drop_and_recreate, "synchronize_metastore": self.synchronize_metastore}
        )


class FakeRecipeSettings:
    """Deliberately omits .get_raw() to match real DSSRecipeSettings."""

    def __init__(self, recipe: "FakeRecipe") -> None:
        self._recipe = recipe
        self.data = copy.deepcopy(recipe._data)
        self.type = self.data["recipe"]["type"]

    @property
    def short_description(self) -> str | None:
        return self.data["recipe"].get("shortDesc")

    @short_description.setter
    def short_description(self, val: str) -> None:
        self.data["recipe"]["shortDesc"] = val

    @property
    def description(self) -> str | None:
        return self.data["recipe"].get("description")

    @description.setter
    def description(self, val: str) -> None:
        self.data["recipe"]["description"] = val

    @property
    def tags(self) -> list[str]:
        return self.data["recipe"].setdefault("tags", [])

    @property
    def obj_payload(self) -> Any:
        return json.loads(self.data.get("payload", "") or "{}")

    def get_recipe_raw_definition(self) -> dict[str, Any]:
        return self.data["recipe"]

    def get_recipe_inputs(self) -> dict[str, Any]:
        return self.data["recipe"].get("inputs", {})

    def get_recipe_outputs(self) -> dict[str, Any]:
        return self.data["recipe"].get("outputs", {})

    def get_payload(self) -> str:
        return str(self.data.get("payload", ""))

    def set_payload(self, payload: str) -> None:
        self.data["payload"] = payload

    def save(self) -> None:
        self._recipe._data = copy.deepcopy(self.data)
        self._recipe._metadata["tags"] = list(self.data["recipe"].get("tags", []))
        self._recipe.save_count += 1


class FakeCodeRecipeSettings(FakeRecipeSettings):
    def get_code(self) -> str:
        return self.get_payload()

    def set_code(self, code: str) -> None:
        self.set_payload(code)

    def get_code_env_settings(self) -> dict[str, Any]:
        return {"envMode": "INHERIT"}


class FakeRecipeStatus:
    def get_selected_engine_details(self) -> dict[str, Any]:
        return {"type": "SQL"}

    def get_status_messages(self) -> list[dict[str, Any]]:
        return []


class FakeRecipe:
    def __init__(
        self,
        name: str,
        recipe_type: str,
        *,
        payload: str = "",
        inputs: dict[str, Any] | None = None,
        outputs: dict[str, Any] | None = None,
        short_desc: str | None = None,
        description: str | None = None,
        tags: list[str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> None:
        self.name = name
        self._data: dict[str, Any] = {
            "recipe": {
                "name": name,
                "type": recipe_type,
                "inputs": inputs or {},
                "outputs": outputs or {},
                "params": params or {},
                "tags": list(tags or []),
            },
            "payload": payload,
        }
        if short_desc is not None:
            self._data["recipe"]["shortDesc"] = short_desc
        if description is not None:
            self._data["recipe"]["description"] = description
        # Real DSSRecipe.get_metadata() omits label, description, customFields!
        self._metadata: dict[str, Any] = {
            "tags": list(tags or []),
            "checklists": {"checklists": []},
            "custom": {"kv": {}},
        }
        self.save_count = 0
        self.schema_updates_applied: list[dict[str, Any]] = []
        self.run_calls: list[dict[str, Any]] = []
        self.deleted = False

    def get_settings(self) -> FakeRecipeSettings:
        rtype = self._data["recipe"]["type"]
        if rtype in ("sql_script", "python", "pyspark", "r", "shell", "spark_sql_query"):
            return FakeCodeRecipeSettings(self)
        return FakeRecipeSettings(self)

    def get_metadata(self) -> dict[str, Any]:
        return copy.deepcopy(self._metadata)

    def set_metadata(self, meta: dict[str, Any]) -> None:
        self._metadata = copy.deepcopy(meta)
        self._data["recipe"]["tags"] = list(meta.get("tags", []))

    def get_status(self) -> FakeRecipeStatus:
        return FakeRecipeStatus()

    def compute_schema_updates(self) -> FakeRequiredSchemaUpdates:
        return FakeRequiredSchemaUpdates(self, required=True)

    def run(self, job_type: str = "NON_RECURSIVE_FORCED_BUILD", partitions: Any = None, wait: bool = True) -> dict[str, Any]:
        call = {"job_type": job_type, "partitions": partitions, "wait": wait}
        self.run_calls.append(call)
        return {"state": "DONE", **call}

    def delete(self) -> None:
        self.deleted = True

    def get_object_discussions(self) -> Any:
        return FakeObjectDiscussions([])


class FakeFlowZone:
    def __init__(self, zid: str, name: str, *, color: str = "#2ab1ac", items: list[dict[str, Any]] | None = None) -> None:
        self.id = zid
        self.name = name
        self.color = color
        self.items = items or []
        self.shared: list[dict[str, Any]] = []

    def get_settings(self) -> FakeSimpleRaw:
        return FakeSimpleRaw({"id": self.id, "name": self.name, "color": self.color})


class FakeFlowGraph:
    def __init__(self, nodes: dict[str, dict[str, Any]]) -> None:
        self.nodes = nodes


class FakeFuture:
    def __init__(self, result: Any) -> None:
        self._result = result

    def wait_for_result(self) -> Any:
        return self._result


class FakeSchemaPropagationBuilder:
    def __init__(self, flow: "FakeProjectFlow", dataset_name: str) -> None:
        self._flow = flow
        self.dataset_name = dataset_name
        # Mirrors real DSSSchemaPropagationRunBuilder: autoRebuild defaults to True!
        self.auto_rebuild = True

    def set_auto_rebuild(self, auto_rebuild: bool) -> "FakeSchemaPropagationBuilder":
        self.auto_rebuild = auto_rebuild
        return self

    def start(self) -> FakeFuture:
        call = {"dataset": self.dataset_name, "auto_rebuild": self.auto_rebuild}
        self._flow.propagations.append(call)
        return FakeFuture(call)


class FakeProjectFlow:
    def __init__(self, graph: FakeFlowGraph, zones: list[FakeFlowZone]) -> None:
        self._graph = graph
        self._zones = zones
        self.propagations: list[dict[str, Any]] = []

    def get_graph(self) -> FakeFlowGraph:
        return self._graph

    def list_zones(self) -> list[FakeFlowZone]:
        return list(self._zones)

    def get_zone(self, zid: str) -> FakeFlowZone:
        for z in self._zones:
            if z.id == zid or z.name == zid:
                return z
        raise FakeAPIError(f"Zone not found: {zid}", status_code=404)

    def new_schema_propagation(self, dataset_name: str) -> FakeSchemaPropagationBuilder:
        return FakeSchemaPropagationBuilder(self, dataset_name)


class FakeWikiArticleData:
    def __init__(self, article: "FakeWikiArticle") -> None:
        self._article = article
        self._name = article._name
        self._body = article._body
        self._metadata = copy.deepcopy(article._metadata)

    def get_name(self) -> str:
        return self._name

    def set_name(self, name: str) -> None:
        self._name = name

    def get_body(self) -> str:
        return self._body

    def set_body(self, body: str) -> None:
        self._body = body

    def get_metadata(self) -> dict[str, Any]:
        return copy.deepcopy(self._metadata)

    def set_metadata(self, meta: dict[str, Any]) -> None:
        self._metadata = copy.deepcopy(meta)

    def save(self) -> None:
        self._article._name = self._name
        self._article._body = self._body
        self._article._metadata = copy.deepcopy(self._metadata)


class FakeWikiArticle:
    """Mirrors real DSSWikiArticle: exposes only .article_id (NO .id or .name attributes)."""

    def __init__(self, article_id: str, name: str, body: str = "", metadata: dict[str, Any] | None = None) -> None:
        self.article_id = article_id
        self._name = name
        self._body = body
        self._metadata = metadata or {}

    def get_data(self) -> FakeWikiArticleData:
        return FakeWikiArticleData(self)

    def get_object_discussions(self) -> Any:
        return FakeObjectDiscussions([])


class FakeWikiSettings:
    def __init__(self, wiki: "FakeWiki") -> None:
        self._wiki = wiki

    def get_taxonomy(self) -> list[dict[str, Any]]:
        return [
            {"id": a.article_id, "name": a._name, "children": []}
            for a in self._wiki._articles.values()
        ]


class FakeWiki:
    def __init__(self, articles: list[FakeWikiArticle] | None = None) -> None:
        self._articles: dict[str, FakeWikiArticle] = {}
        for a in articles or []:
            self._articles[a.article_id] = a

    def get_settings(self) -> FakeWikiSettings:
        return FakeWikiSettings(self)

    def list_articles(self) -> list[FakeWikiArticle]:
        return list(self._articles.values())

    def get_article(self, id_or_name: str) -> FakeWikiArticle:
        if id_or_name in self._articles:
            return self._articles[id_or_name]
        for a in self._articles.values():
            if a._name == id_or_name:
                return a
        raise FakeAPIError(f"Wiki article not found: {id_or_name}", status_code=404)

    def create_article(self, name: str, parent_id: str | None = None, content: str = "") -> FakeWikiArticle:
        art = FakeWikiArticle(name, name, content)
        self._articles[name] = art
        return art


class FakeScenarioRunDetails(dict):
    """Mirrors real DSSScenarioRunDetails (a dict subclass with NO .get_raw())."""

    def __init__(self, raw: dict[str, Any]) -> None:
        super().__init__(raw)
        self.steps: list[Any] = []
        self.first_error_details = None


class FakeScenarioRun:
    """Mirrors real DSSScenarioRun (exposes .get_info() and .get_details(), NO .get_raw() or .outcome)."""

    def __init__(self, run_id: str = "run_1", outcome: str = "SUCCESS") -> None:
        self.id = run_id
        self._outcome = outcome

    def get_info(self) -> dict[str, Any]:
        return {"runId": self.id, "result": {"outcome": self._outcome}}

    def get_details(self) -> FakeScenarioRunDetails:
        return FakeScenarioRunDetails({"scenarioRun": {"runId": self.id, "result": {"outcome": self._outcome}}})


class FakeScenario:
    def __init__(self, sc_id: str, name: str, active: bool = True) -> None:
        self.id = sc_id
        self.name = name
        self._settings_raw = {"id": sc_id, "name": name, "type": "step_based", "active": active, "params": {"steps": []}}
        self.run_count = 0

    def get_settings(self) -> FakeSimpleRaw:
        return FakeSimpleRaw(self._settings_raw, on_save=lambda r: self._settings_raw.update(r))

    def get_status(self) -> FakeSimpleRaw:
        return FakeSimpleRaw({"running": False, "nextRun": None})

    def get_last_runs(self) -> list[FakeScenarioRun]:
        return [FakeScenarioRun()]

    def run_and_wait(self) -> FakeScenarioRun:
        self.run_count += 1
        return FakeScenarioRun(run_id=f"run_{self.run_count}")

    def get_object_discussions(self) -> Any:
        return FakeObjectDiscussions([])


class FakeObjectDiscussions:
    def __init__(self, discussions: list[dict[str, Any]]) -> None:
        self._discussions = discussions

    def list_discussions(self) -> list[dict[str, Any]]:
        return list(self._discussions)


class FakeSQLQuery:
    def __init__(self, schema: list[dict[str, Any]], rows: list[list[Any]], verify_error: Exception | None = None) -> None:
        self._schema = schema
        self._rows = rows
        self._verify_error = verify_error
        self.verify_called = False

    def get_schema(self) -> list[dict[str, Any]]:
        return self._schema

    def iter_rows(self):
        for r in self._rows:
            yield r

    def verify(self) -> None:
        self.verify_called = True
        if self._verify_error:
            raise self._verify_error


class FakeProject:
    def __init__(
        self,
        project_key: str,
        *,
        name: str | None = None,
        metadata: dict[str, Any] | None = None,
        settings_raw: dict[str, Any] | None = None,
        variables: dict[str, Any] | None = None,
        datasets: list[FakeDataset] | None = None,
        recipes: list[FakeRecipe] | None = None,
        flow: FakeProjectFlow | None = None,
        wiki: FakeWiki | None = None,
        scenarios: list[FakeScenario] | None = None,
    ) -> None:
        self.project_key = project_key
        self.name = name or project_key
        self._metadata = metadata or {
            "label": self.name,
            "shortDesc": f"Project {project_key}",
            "description": "",
            "tags": [],
            "custom": {"kv": {}},
        }
        self._settings_raw = settings_raw or {"projectKey": project_key, "settings": {"sqlPipelines": True}}
        self._variables = variables or {"standard": {"ENV": "dev"}, "local": {"TARGET_DB": "DEV_DB"}}
        self._datasets = {d.name: d for d in (datasets or [])}
        self._recipes = {r.name: r for r in (recipes or [])}
        self._flow = flow or FakeProjectFlow(FakeFlowGraph({}), [])
        self._wiki = wiki or FakeWiki([])
        self._scenarios = {s.id: s for s in (scenarios or [])}

    def get_metadata(self) -> dict[str, Any]:
        return copy.deepcopy(self._metadata)

    def set_metadata(self, meta: dict[str, Any]) -> None:
        self._metadata = copy.deepcopy(meta)

    def get_settings(self) -> FakeSimpleRaw:
        return FakeSimpleRaw(self._settings_raw, on_save=lambda r: self._settings_raw.update(r))

    def get_variables(self) -> dict[str, Any]:
        return copy.deepcopy(self._variables)

    def set_variables(self, obj: dict[str, Any]) -> None:
        self._variables = copy.deepcopy(obj)

    def update_variables(self, variables: dict[str, Any], type: str = "standard") -> None:
        self._variables.setdefault(type, {}).update(variables)

    def get_tags(self) -> dict[str, Any]:
        return {"tags": {t: {"color": "#112233"} for t in self._metadata.get("tags", [])}}

    def get_permissions(self) -> dict[str, Any]:
        return {"owner": "analyst", "permissions": []}

    def list_datasets(self, as_type: str = "listitems") -> list[dict[str, Any]]:
        out = []
        for ds in self._datasets.values():
            if not ds.deleted:
                item = copy.deepcopy(ds._raw)
                item["name"] = ds.name
                out.append(item)
        return out

    def get_dataset(self, name: str) -> FakeDataset:
        if name not in self._datasets or self._datasets[name].deleted:
            raise FakeAPIError(f"Dataset not found: {name}", status_code=404)
        return self._datasets[name]

    def list_recipes(self, as_type: str = "listitems") -> list[dict[str, Any]]:
        out = []
        for r in self._recipes.values():
            if not r.deleted:
                rdef = r._data["recipe"]
                out.append({"name": r.name, "type": rdef["type"], "tags": list(rdef.get("tags", []))})
        return out

    def get_recipe(self, name: str) -> FakeRecipe:
        if name not in self._recipes or self._recipes[name].deleted:
            raise FakeAPIError(f"Recipe not found: {name}", status_code=404)
        return self._recipes[name]

    def get_flow(self) -> FakeProjectFlow:
        return self._flow

    def get_wiki(self) -> FakeWiki:
        return self._wiki

    def list_scenarios(self) -> list[dict[str, Any]]:
        return [
            {"id": s.id, "name": s.name, "type": "step_based", "active": s._settings_raw.get("active", True)}
            for s in self._scenarios.values()
        ]

    def get_scenario(self, sc_id: str) -> FakeScenario:
        if sc_id not in self._scenarios:
            raise FakeAPIError(f"Scenario not found: {sc_id}", status_code=404)
        return self._scenarios[sc_id]

    def get_object_discussions(self) -> Any:
        return FakeObjectDiscussions([])


class FakeDSSClient:
    def __init__(
        self,
        *,
        node_type: str = "DESIGN",
        dss_version: str | None = "13.2.1",
        projects: list[FakeProject] | None = None,
        connections: dict[str, FakeConnection] | None = None,
        auth_info: dict[str, Any] | None = None,
        sql_query_obj: FakeSQLQuery | None = None,
    ) -> None:
        self.node_type = node_type
        self.dss_version = dss_version
        self._projects = {p.project_key: p for p in (projects or [])}
        self._connections = connections or {}
        self._auth_info = auth_info or {
            "authSource": "PERSONAL_API_KEY",
            "authIdentifier": "jane.doe",
            "groups": ["data_engineers"],
            "userProfile": "DATA_SCIENTIST",
        }
        self._sql_query_obj = sql_query_obj
        self.sql_queries_seen: list[dict[str, Any]] = []

    def get_instance_info(self) -> FakeInstanceInfo:
        return FakeInstanceInfo(node_type=self.node_type, dss_version=self.dss_version)

    def get_auth_info(self, with_secrets: bool = False) -> dict[str, Any]:
        return copy.deepcopy(self._auth_info)

    def list_projects(self) -> list[dict[str, Any]]:
        return [
            {
                "projectKey": p.project_key,
                "name": p.name,
                "shortDesc": p._metadata.get("shortDesc", ""),
                "tags": list(p._metadata.get("tags", [])),
                "projectStatus": "Sandbox",
            }
            for p in self._projects.values()
        ]

    def get_project(self, project_key: str) -> FakeProject:
        if project_key not in self._projects:
            raise FakeAPIError(f"Project not found: {project_key}", status_code=404)
        return self._projects[project_key]

    def list_connections_names(self, connection_type: str = "all") -> list[str]:
        return list(self._connections.keys())

    def get_connection(self, name: str) -> FakeConnection:
        if name not in self._connections:
            raise FakeAPIError(f"Connection not found: {name}", status_code=404)
        return self._connections[name]

    def sql_query(self, query: str, **kwargs: Any) -> FakeSQLQuery:
        self.sql_queries_seen.append({"query": query, **kwargs})
        if self._sql_query_obj is None:
            return FakeSQLQuery([{"name": "c", "type": "int"}], [[1]])
        return self._sql_query_obj
