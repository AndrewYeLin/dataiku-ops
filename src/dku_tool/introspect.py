"""P0/P1 read-only introspection, 4-layer SQL diagnosis, lineage, SQL check, and KB audit."""

from __future__ import annotations

import hashlib
import json
import re
from collections import deque
from pathlib import Path
from typing import Any

from dku_tool.client import DkuToolError, get_node_type, get_version_info, safe_call
from dku_tool.config import ProfileConfig
from dku_tool.invariants import (
    build_dataset_structural_context,
    evaluate_invariants,
    find_matching_adrs,
    load_kb_context,
    match_team_trees,
)


def canonical_sha256(payload: Any) -> str:
    """Compute a deterministic SHA-256 hex digest for JSON-compatible payloads."""
    encoded = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def extract_raw_settings(settings: Any, obj_type: str | None = None) -> dict[str, Any]:
    """Normalize raw JSON extraction: recipes use .data/.get_recipe_raw_definition(), others .get_raw()."""
    if obj_type != "recipe" and hasattr(settings, "get_raw") and callable(settings.get_raw):
        raw = settings.get_raw()
        if isinstance(raw, dict):
            return raw

    if hasattr(settings, "data") and isinstance(settings.data, dict):
        return settings.data

    if hasattr(settings, "get_recipe_raw_definition") and callable(settings.get_recipe_raw_definition):
        return {"recipe": settings.get_recipe_raw_definition()}

    if hasattr(settings, "get_raw") and callable(settings.get_raw):
        raw = settings.get_raw()
        if isinstance(raw, dict):
            return raw

    raise DkuToolError(
        f"Unable to extract raw settings payload from {type(settings).__name__}.",
        exit_code=1,
    )


def _zone_lookup_maps(project: Any) -> tuple[list[dict[str, Any]], dict[tuple[str, str], dict[str, str]]]:
    """Return (zone_summaries, {(item_type, item_id): {'id': ..., 'name': ...}}) best-effort."""
    zones_raw, warn = safe_call(lambda: project.get_flow().list_zones(), "flow.list_zones", default=[])
    if warn or not zones_raw:
        return [], {}

    summaries: list[dict[str, Any]] = []
    item_to_zone: dict[tuple[str, str], dict[str, str]] = {}
    for z in zones_raw:
        zid = getattr(z, "id", None) or (z.get("id") if isinstance(z, dict) else None)
        zname = getattr(z, "name", None) or (z.get("name") if isinstance(z, dict) else None) or zid
        zcolor = getattr(z, "color", None) or (z.get("color") if isinstance(z, dict) else None)
        items = getattr(z, "items", None)
        if items is None and isinstance(z, dict):
            items = z.get("items", [])
        items = items or []
        summaries.append(
            {
                "id": zid,
                "name": zname,
                "color": zcolor,
                "item_count": len(items),
            }
        )
        for item in items:
            if isinstance(item, dict):
                itype = str(item.get("objectType", "")).upper()
                iid = str(item.get("objectId", ""))
                if itype and iid:
                    item_to_zone[(itype, iid)] = {"id": str(zid or ""), "name": str(zname or "")}
    return summaries, item_to_zone


def _resolve_dataset_zone(
    project: Any, ds: Any, dataset_name: str, item_to_zone: dict[tuple[str, str], dict[str, str]] | None = None
) -> dict[str, str] | None:
    if hasattr(ds, "get_zone"):
        z, warn = safe_call(ds.get_zone, "dataset.get_zone")
        if not warn and z is not None:
            return {
                "id": str(getattr(z, "id", None) or (z.get("id") if isinstance(z, dict) else "")),
                "name": str(getattr(z, "name", None) or (z.get("name") if isinstance(z, dict) else "")),
            }
    if item_to_zone is not None:
        return item_to_zone.get(("DATASET", dataset_name))
    _, lookup = _zone_lookup_maps(project)
    return lookup.get(("DATASET", dataset_name))


def _fetch_discussions(obj: Any) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    def _read() -> list[dict[str, Any]]:
        od = obj.get_object_discussions()
        discs = od.list_discussions()
        out: list[dict[str, Any]] = []
        for d in discs:
            if isinstance(d, dict):
                out.append(d)
                continue
            replies_raw = d.get_replies() if hasattr(d, "get_replies") else []
            replies = [
                r.get_raw() if hasattr(r, "get_raw") else (r if isinstance(r, dict) else str(r))
                for r in (replies_raw or [])
            ]
            out.append(
                {
                    "id": getattr(d, "id", None),
                    "topic": getattr(d, "topic", None),
                    "replies": replies,
                    "raw": d.get_raw() if hasattr(d, "get_raw") else None,
                }
            )
        return out

    res, warn = safe_call(_read, "get_object_discussions", default=[])
    return res or [], warn


def _list_items_compat(fn: Any, as_type: str = "listitems") -> Any:
    """Invoke DSS list_* helper with as_type when supported, falling back cleanly on legacy SDKs."""
    try:
        return fn(as_type=as_type)
    except TypeError:
        return fn()


def discover(
    client: Any,
    *,
    query: str | None = None,
    dataset: str | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    """List accessible projects and optionally search across dataset names."""
    node_type = get_node_type(client)
    ver = get_version_info(client)
    projects = client.list_projects() or []
    q_low = query.lower().strip() if query else None
    ds_low = dataset.lower().strip() if dataset else None

    matches: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    for proj in projects:
        if not isinstance(proj, dict):
            continue
        pkey = str(proj.get("projectKey", ""))
        pname = str(proj.get("name", ""))
        short_desc = str(proj.get("shortDesc") or "")
        tags = proj.get("tags") or []

        if q_low:
            haystack = " ".join([pkey, pname, short_desc, " ".join(str(t) for t in tags)]).lower()
            if q_low not in haystack:
                continue

        matched_datasets: list[str] = []
        if ds_low:
            p_handle = client.get_project(pkey)
            ds_items, ds_warn = safe_call(
                lambda ph=p_handle: _list_items_compat(ph.list_datasets),
                f"project({pkey}).list_datasets",
                default=[],
            )
            if ds_warn:
                warnings.append(ds_warn)
                continue
            for item in ds_items or []:
                dname = item.get("name") if isinstance(item, dict) else getattr(item, "name", None)
                if dname and ds_low in str(dname).lower():
                    matched_datasets.append(str(dname))
            if not matched_datasets:
                continue

        entry: dict[str, Any] = {
            "projectKey": pkey,
            "name": pname,
            "shortDesc": short_desc,
            "tags": tags,
            "projectStatus": proj.get("projectStatus"),
        }
        if ds_low:
            entry["matched_datasets"] = matched_datasets
        matches.append(entry)
        if len(matches) >= max(1, limit):
            break

    return {
        "node_type": node_type,
        "dss_version": ver["dss_version"],
        "dataikuapi_version": ver["dataikuapi_version"],
        "query": query,
        "dataset_filter": dataset,
        "total_accessible_projects": len(projects),
        "returned_count": len(matches),
        "projects": matches,
        "warnings": warnings,
    }


def auth_check(client: Any, profile: ProfileConfig) -> dict[str, Any]:
    """Inspect active node_type, DSS/SDK versions, auth identity, groups, and connection visibility."""
    inst = client.get_instance_info()
    node_type = get_node_type(client)
    ver = get_version_info(client, instance_info=inst)
    auth_info, auth_warn = safe_call(lambda: client.get_auth_info(with_secrets=False), "get_auth_info", default={})
    conn_names, conn_warn = safe_call(
        lambda: client.list_connections_names("all"),
        "list_connections_names",
        default=[],
    )
    warnings = [w for w in (auth_warn, conn_warn) if w]
    compat_warning = (ver.get("version_compatibility") or {}).get("warning")
    if compat_warning:
        warnings.append(
            {
                "status": "version_mismatch",
                "message": compat_warning,
                "recommendation": ver["version_compatibility"].get("recommendation"),
            }
        )

    auth_source = (auth_info or {}).get("authSource", "UNKNOWN")
    is_personal_key = "PERSONAL" in str(auth_source).upper()

    instance_payload: dict[str, Any] = {
        "node_id": getattr(inst, "node_id", None),
        "node_name": getattr(inst, "node_name", None),
        "node_type": node_type,
        "dss_version": ver["dss_version"],
        "dataikuapi_version": ver["dataikuapi_version"],
        "version_compatibility": ver["version_compatibility"],
        "feature_hints": ver["feature_hints"],
    }
    if ver.get("version_delta"):
        instance_payload["version_delta"] = ver["version_delta"]

    return {
        "profile": profile.to_public_dict(),
        "instance": instance_payload,
        "auth": {
            "authSource": auth_source,
            "authIdentifier": (auth_info or {}).get("authIdentifier"),
            "groups": (auth_info or {}).get("groups", []),
            "userProfile": (auth_info or {}).get("userProfile"),
            "is_personal_api_key": is_personal_key,
        },
        "accessible_connections_count": len(conn_names or []),
        "accessible_connections_sample": list((conn_names or [])[:20]),
        "warnings": warnings,
    }


def _normalize_connection_info(info: Any) -> tuple[str | None, dict[str, Any]]:
    """Extract (conn_type, raw_dict) safely from DSSConnectionInfo (a dict subclass)."""
    if info is None:
        return None, {}
    raw_info: dict[str, Any]
    if isinstance(info, dict):
        raw_info = dict(info)
    elif hasattr(info, "get_raw") and callable(info.get_raw):
        raw_info = info.get_raw()
    else:
        raw_info = {k: v for k, v in vars(info).items() if not k.startswith("_") and k != "client"}

    conn_type: str | None = None
    if hasattr(info, "get_type") and callable(info.get_type):
        conn_type = info.get_type()
    else:
        conn_type = getattr(info, "type", None) or raw_info.get("type")
    return conn_type, raw_info


def _flatten_wiki_taxonomy(nodes: Any, out: list[dict[str, Any]]) -> None:
    if not isinstance(nodes, list):
        return
    for node in nodes:
        if not isinstance(node, dict):
            continue
        children = node.get("children") or []
        out.append(
            {
                "id": node.get("id"),
                "name": node.get("name"),
                "children_count": len(children) if isinstance(children, list) else 0,
            }
        )
        _flatten_wiki_taxonomy(children, out)


def serialize_scenario_run(run: Any) -> dict[str, Any]:
    """Safely extract ID and outcome from DSSScenarioRun (uses .get_info(), not .get_raw()/.outcome)."""
    if hasattr(run, "get_info") and callable(run.get_info):
        info = run.get_info()
    elif hasattr(run, "get_raw") and callable(run.get_raw):
        info = run.get_raw()
    elif isinstance(run, dict):
        info = dict(run)
    else:
        info = {}

    info_dict = info if isinstance(info, dict) else {}
    outcome = (
        (info_dict.get("result") or {}).get("outcome")
        if isinstance(info_dict.get("result"), dict)
        else None
    ) or info_dict.get("outcome") or getattr(run, "outcome", None)
    run_id = info_dict.get("runId") or getattr(run, "id", None)
    return {
        "run_id": run_id,
        "outcome": outcome,
        "info": info_dict,
    }


def _probe_connections(client: Any, project_key: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    conn_names, list_warn = safe_call(
        lambda: client.list_connections_names("all"),
        "list_connections_names",
        default=[],
    )
    if list_warn:
        return [], [list_warn]

    probed: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    for cname in conn_names or []:
        conn = client.get_connection(cname)
        info, info_warn = safe_call(
            lambda c=conn: c.get_info(contextual_project_key=project_key),
            f"connection({cname}).get_info",
        )
        if info_warn:
            probed.append(
                {
                    "name": cname,
                    "capability_probe": info_warn["status"],
                }
            )
            warnings.append(info_warn)
        else:
            conn_type, _ = _normalize_connection_info(info)
            probed.append(
                {
                    "name": cname,
                    "type": conn_type,
                    "capability_probe": "ok",
                }
            )
    return probed, warnings


def project_digest(
    client: Any,
    *,
    project_key: str,
    zone: str | None = None,
    kb_root: Path | None = None,
) -> dict[str, Any]:
    """Compile a compact live project overview plus Tier-1 DSSWiki/KB pointers."""
    node_type = get_node_type(client)
    ver = get_version_info(client)
    project = client.get_project(project_key)

    metadata, meta_warn = safe_call(project.get_metadata, "project.get_metadata", default={})
    variables, var_warn = safe_call(project.get_variables, "project.get_variables", default={})
    proj_settings, settings_warn = safe_call(
        lambda: project.get_settings().get_raw(),
        "project.get_settings",
        default={},
    )
    zones, item_to_zone = _zone_lookup_maps(project)
    connections, conn_warnings = _probe_connections(client, project_key)

    zone_filter_id: str | None = None
    zone_filter_name: str | None = None
    if zone:
        for z in zones:
            if zone in (z.get("id"), z.get("name")):
                zone_filter_id = z.get("id")
                zone_filter_name = z.get("name")
                break

    ds_items, ds_warn = safe_call(lambda: _list_items_compat(project.list_datasets), "project.list_datasets", default=[])
    datasets_summary: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = [w for w in (meta_warn, var_warn, settings_warn, ds_warn) if w]
    warnings.extend(conn_warnings)
    has_parameterized_ds = False

    for item in ds_items or []:
        dname = str(item.get("name") if isinstance(item, dict) else getattr(item, "name", ""))
        if not dname:
            continue
        zinfo = item_to_zone.get(("DATASET", dname))
        if zone and (not zinfo or zinfo.get("id") != zone_filter_id and zinfo.get("name") != zone_filter_name and zinfo.get("name") != zone):
            continue

        ds_obj = project.get_dataset(dname)
        raw, rwarn = safe_call(lambda d=ds_obj: extract_raw_settings(d.get_settings(), "dataset"), f"dataset({dname}).get_settings")
        if rwarn:
            warnings.append(rwarn)
            raw = item if isinstance(item, dict) else {}
        raw = raw or {}
        params = raw.get("params") or {}
        flow_opts = raw.get("flowOptions") or {}
        if _contains_dss_var_template(params):
            has_parameterized_ds = True
        datasets_summary.append(
            {
                "name": dname,
                "type": raw.get("type") or (item.get("type") if isinstance(item, dict) else None),
                "managed": bool(raw.get("managed", item.get("managed", False) if isinstance(item, dict) else False)),
                "mode": params.get("mode"),
                "tableCreationMode": params.get("tableCreationMode"),
                "virtualizable": flow_opts.get("virtualizable"),
                "connection": params.get("connection"),
                "zone": zinfo,
                "tags": raw.get("tags") or (item.get("tags") if isinstance(item, dict) else []),
                "shortDesc": raw.get("shortDesc") or (item.get("shortDesc") if isinstance(item, dict) else None),
            }
        )

    rc_items, rc_warn = safe_call(lambda: _list_items_compat(project.list_recipes), "project.list_recipes", default=[])
    if rc_warn:
        warnings.append(rc_warn)
    recipes_summary: list[dict[str, Any]] = []
    recipe_type_counts: dict[str, int] = {}
    for item in rc_items or []:
        rname = str(item.get("name") if isinstance(item, dict) else getattr(item, "name", ""))
        rtype = str(item.get("type") if isinstance(item, dict) else getattr(item, "type", "unknown"))
        zinfo = item_to_zone.get(("RECIPE", rname))
        if zone and (not zinfo or zinfo.get("id") != zone_filter_id and zinfo.get("name") != zone_filter_name and zinfo.get("name") != zone):
            continue
        recipe_type_counts[rtype] = recipe_type_counts.get(rtype, 0) + 1
        recipes_summary.append(
            {
                "name": rname,
                "type": rtype,
                "zone": zinfo,
                "tags": item.get("tags", []) if isinstance(item, dict) else [],
            }
        )

    scenarios_raw, sc_warn = safe_call(project.list_scenarios, "project.list_scenarios", default=[])
    if sc_warn:
        warnings.append(sc_warn)
    scenarios_summary = [
        {
            "id": s.get("id") if isinstance(s, dict) else getattr(s, "id", None),
            "name": s.get("name") if isinstance(s, dict) else getattr(s, "name", None),
            "type": s.get("type") if isinstance(s, dict) else getattr(s, "type", None),
            "active": s.get("active") if isinstance(s, dict) else getattr(s, "active", None),
        }
        for s in (scenarios_raw or [])
    ]

    wiki_index: list[dict[str, Any]] = []
    def _list_wiki() -> list[dict[str, Any]]:
        wiki = project.get_wiki()
        # DSSWikiArticle only exposes .article_id; wiki.get_settings().get_taxonomy() returns both id and name
        if hasattr(wiki, "get_settings"):
            wset = wiki.get_settings()
            if hasattr(wset, "get_taxonomy"):
                taxonomy = wset.get_taxonomy()
                if taxonomy:
                    flattened: list[dict[str, Any]] = []
                    _flatten_wiki_taxonomy(taxonomy, flattened)
                    if flattened:
                        return flattened

        arts = wiki.list_articles() or []
        res: list[dict[str, Any]] = []
        for a in arts:
            if isinstance(a, dict):
                res.append({"id": a.get("id") or a.get("article_id"), "name": a.get("name")})
            else:
                aid = getattr(a, "article_id", None) or getattr(a, "id", None)
                aname = getattr(a, "name", None)
                if aname is None and len(arts) <= 25 and hasattr(a, "get_data"):
                    adata, _ = safe_call(lambda art=a: art.get_data().get_name(), f"wiki.article({aid}).get_name")
                    aname = adata
                res.append({"id": aid, "name": aname})
        return res

    wiki_res, wiki_warn = safe_call(_list_wiki, "wiki.list_articles", default=[])
    if wiki_warn:
        warnings.append(wiki_warn)
    else:
        wiki_index = wiki_res or []

    kb = load_kb_context(kb_root, project_key)
    meta_dict = metadata or {}
    std_vars = (variables or {}).get("standard") or {}
    loc_vars = (variables or {}).get("local") or {}
    proj_signals = ["parameterized_variables"] if has_parameterized_ds else []
    matched_trees = match_team_trees(kb, signals=proj_signals)

    digest_out: dict[str, Any] = {
        "projectKey": project_key,
        "node_type": node_type,
        "dss_version": ver["dss_version"],
        "dataikuapi_version": ver["dataikuapi_version"],
        "zone_filter": zone,
        "metadata": {
            "label": meta_dict.get("label"),
            "shortDesc": meta_dict.get("shortDesc"),
            "description": meta_dict.get("description"),
            "tags": meta_dict.get("tags", []),
            "custom_kv": (meta_dict.get("custom") or {}).get("kv", {}),
        },
        "variables_keys": {
            "standard": sorted(std_vars.keys()),
            "local": sorted(loc_vars.keys()),
        },
        "settings_summary": {
            "pipeline_keys": {
                k: v
                for k, v in ((proj_settings or {}).get("settings") or {}).items()
                if "pipeline" in k.lower() or "virtual" in k.lower()
            }
        },
        "zones": zones,
        "connections": connections,
        "datasets": datasets_summary,
        "recipes": recipes_summary,
        "recipe_type_counts": recipe_type_counts,
        "scenarios": scenarios_summary,
        "wiki_articles": wiki_index,
        "kb_status": {
            "kb_root": kb["kb_root"],
            "project_kb_present": kb["project_kb_present"],
            "global_invariants_source": kb["global_invariants_source"],
            "project_invariants_source": kb["project_invariants_source"],
            "adrs_count": len(kb["adrs"]),
            "team_trees_index_path": kb.get("team_trees_index_path"),
            "team_trees_count": len(kb.get("team_trees_index") or {}),
            "tier1_fallback": "DSSWiki + native shortDesc/description/tags" if not kb["project_kb_present"] else "Git KB + DSS native",
        },
        "detected_signals": proj_signals,
        "matched_team_trees": matched_trees,
        "warnings": warnings,
    }
    if ver.get("version_delta"):
        digest_out["version_delta"] = ver["version_delta"]
    return digest_out


def inspect_object(
    client: Any,
    *,
    project_key: str,
    obj_type: str,
    name: str,
    with_discussions: bool = False,
    kb_root: Path | None = None,
) -> dict[str, Any]:
    """Inspect a dataset, recipe, scenario, wiki article, zone, or project with normalized API handling."""
    node_type = get_node_type(client)
    ver = get_version_info(client)
    project = client.get_project(project_key)
    kb = load_kb_context(kb_root, project_key)
    kind = obj_type.lower()
    warnings: list[dict[str, Any]] = []

    if kind == "dataset":
        ds = project.get_dataset(name)
        settings = ds.get_settings()
        raw = extract_raw_settings(settings, "dataset")
        metadata, mwarn = safe_call(ds.get_metadata, "dataset.get_metadata", default={})
        schema, swarn = safe_call(ds.get_schema, "dataset.get_schema", default={"columns": getattr(settings, "schema_columns", [])})
        usages, uwarn = safe_call(ds.get_usages, "dataset.get_usages", default=[])
        def _read_ds_info() -> dict[str, Any]:
            di = ds.get_info()
            if isinstance(di, dict):
                return dict(di)
            if hasattr(di, "get_raw") and callable(di.get_raw):
                return di.get_raw()
            return {k: v for k, v in vars(di).items() if not k.startswith("_") and k != "client"}

        info, iwarn = safe_call(_read_ds_info, "dataset.get_info", default={})
        zone = _resolve_dataset_zone(project, ds, name)
        dq_supported = (ver.get("feature_hints") or {}).get("data_quality_rules_supported")
        dq_rules = None
        if dq_supported is False:
            warnings.append(
                {
                    "status": "skipped_unsupported_version",
                    "feature": "data_quality_rules",
                    "dss_version": ver["dss_version"],
                    "message": (
                        f"Skipped get_data_quality_rules(): Data Quality Rules require DSS >= 12.6.0 "
                        f"(node reports {ver['dss_version']})."
                    ),
                }
            )
        elif hasattr(ds, "get_data_quality_rules"):
            dq_rules, dq_warn = safe_call(
                lambda: ds.get_data_quality_rules().list_rules(as_type="dict"),
                "dataset.get_data_quality_rules",
                default=[],
            )
            if dq_warn:
                warnings.append(dq_warn)
        for w in (mwarn, swarn, uwarn, iwarn):
            if w:
                warnings.append(w)

        discussions: list[dict[str, Any]] = []
        if with_discussions:
            discussions, dwarn = _fetch_discussions(ds)
            if dwarn:
                warnings.append(dwarn)

        ctx = build_dataset_structural_context(
            project_key=project_key,
            dataset_name=name,
            ds_raw=raw,
            zone_name=(zone or {}).get("name"),
            zone_id=(zone or {}).get("id"),
            node_type=node_type,
        )
        inv = evaluate_invariants(ctx, kb_bundle=kb)
        tags = (metadata or {}).get("tags") or raw.get("tags") or []
        adrs = find_matching_adrs(kb, dataset_name=name, zone_name=(zone or {}).get("name"), tags=tags)
        signals = detect_live_signals(params=raw.get("params"))
        matched_trees = match_team_trees(kb, signals=signals)

        return {
            "projectKey": project_key,
            "node_type": node_type,
            "type": "dataset",
            "name": name,
            "snapshot_hash": canonical_sha256(raw),
            "zone": zone,
            "settings_raw": raw,
            "schema": schema,
            "metadata": metadata,
            "info": info,
            "usages": usages,
            "data_quality_rules": dq_rules,
            "invariants": inv,
            "matching_adrs": adrs,
            "detected_signals": signals,
            "matched_team_trees": matched_trees,
            "discussions": discussions if with_discussions else None,
            "warnings": warnings,
        }

    if kind == "recipe":
        rec = project.get_recipe(name)
        settings = rec.get_settings()
        raw = extract_raw_settings(settings, "recipe")
        recipe_def = raw.get("recipe") if isinstance(raw.get("recipe"), dict) else raw
        rtype = getattr(settings, "type", None) or recipe_def.get("type")

        # Recipe docs MUST come from settings (recipe.get_metadata() omits description/label/customFields)
        short_desc = getattr(settings, "short_description", None)
        if short_desc is None:
            short_desc = recipe_def.get("shortDesc")
        description = getattr(settings, "description", None)
        if description is None:
            description = recipe_def.get("description")

        payload_mode = "raw"
        payload_content: Any = None
        if rtype == "sql_query":
            payload_mode = "sql_payload"
            payload_content = settings.get_payload() if hasattr(settings, "get_payload") else raw.get("payload")
        elif hasattr(settings, "get_code"):
            payload_mode = "code"
            payload_content = settings.get_code()
        else:
            if hasattr(settings, "obj_payload"):
                try:
                    payload_content = settings.obj_payload
                    payload_mode = "json_payload"
                except Exception:
                    payload_content = settings.get_payload() if hasattr(settings, "get_payload") else raw.get("payload")
            elif hasattr(settings, "get_payload"):
                payload_content = settings.get_payload()

        code_env = None
        if hasattr(settings, "get_code_env_settings"):
            code_env, cwarn = safe_call(settings.get_code_env_settings, "recipe.get_code_env_settings")
            if cwarn:
                warnings.append(cwarn)

        metadata, mwarn = safe_call(rec.get_metadata, "recipe.get_metadata", default={})
        if mwarn:
            warnings.append(mwarn)

        status_details: dict[str, Any] = {}
        def _read_status() -> dict[str, Any]:
            st = rec.get_status()
            return {
                "selected_engine": st.get_selected_engine_details() if hasattr(st, "get_selected_engine_details") else None,
                "status_messages": st.get_status_messages() if hasattr(st, "get_status_messages") else None,
            }

        status_res, st_warn = safe_call(_read_status, "recipe.get_status", default={})
        if st_warn:
            warnings.append(st_warn)
        else:
            status_details = status_res or {}

        discussions = []
        if with_discussions:
            discussions, dwarn = _fetch_discussions(rec)
            if dwarn:
                warnings.append(dwarn)

        tags = (metadata or {}).get("tags") or recipe_def.get("tags") or []
        adrs = find_matching_adrs(kb, recipe_name=name, tags=tags)
        signals = detect_live_signals(params=recipe_def.get("params"), payload=payload_content)
        matched_trees = match_team_trees(kb, signals=signals)

        return {
            "projectKey": project_key,
            "node_type": node_type,
            "type": "recipe",
            "name": name,
            "recipe_type": rtype,
            "snapshot_hash": canonical_sha256(raw),
            "docs": {
                "shortDesc": short_desc,
                "description": description,
                "source": "recipe.get_settings()",
            },
            "payload_mode": payload_mode,
            "payload": payload_content,
            "code_env": code_env,
            "inputs": settings.get_recipe_inputs() if hasattr(settings, "get_recipe_inputs") else recipe_def.get("inputs"),
            "outputs": settings.get_recipe_outputs() if hasattr(settings, "get_recipe_outputs") else recipe_def.get("outputs"),
            "metadata": metadata,
            "status": status_details,
            "settings_raw": raw,
            "matching_adrs": adrs,
            "detected_signals": signals,
            "matched_team_trees": matched_trees,
            "discussions": discussions if with_discussions else None,
            "warnings": warnings,
        }

    if kind == "scenario":
        sc = project.get_scenario(name)
        settings = sc.get_settings()
        raw = extract_raw_settings(settings, "scenario")
        status, st_warn = safe_call(lambda: sc.get_status().get_raw(), "scenario.get_status", default={})
        runs, rwarn = safe_call(
            lambda: [serialize_scenario_run(r) for r in (sc.get_last_runs() or [])[:5]],
            "scenario.get_last_runs",
            default=[],
        )
        for w in (st_warn, rwarn):
            if w:
                warnings.append(w)
        discussions = []
        if with_discussions:
            discussions, dwarn = _fetch_discussions(sc)
            if dwarn:
                warnings.append(dwarn)
        return {
            "projectKey": project_key,
            "node_type": node_type,
            "type": "scenario",
            "name": name,
            "snapshot_hash": canonical_sha256(raw),
            "settings_raw": raw,
            "status": status,
            "last_runs": runs,
            "discussions": discussions if with_discussions else None,
            "warnings": warnings,
        }

    if kind == "wiki":
        wiki = project.get_wiki()
        art = wiki.get_article(name)
        data = art.get_data()
        body = data.get_body() if hasattr(data, "get_body") else ""
        meta = data.get_metadata() if hasattr(data, "get_metadata") else {}
        art_name = data.get_name() if hasattr(data, "get_name") else name
        discussions = []
        if with_discussions:
            discussions, dwarn = _fetch_discussions(art)
            if dwarn:
                warnings.append(dwarn)
        return {
            "projectKey": project_key,
            "node_type": node_type,
            "type": "wiki",
            "name": art_name,
            "snapshot_hash": canonical_sha256({"name": art_name, "body": body, "metadata": meta}),
            "body": body,
            "metadata": meta,
            "discussions": discussions if with_discussions else None,
            "warnings": warnings,
        }

    if kind == "zone":
        flow = project.get_flow()
        zones = flow.list_zones() or []
        target_zone = None
        for z in zones:
            if name in (getattr(z, "id", None), getattr(z, "name", None)):
                target_zone = z
                break
        if target_zone is None:
            target_zone = flow.get_zone(name)
        zsettings, zwarn = safe_call(lambda: target_zone.get_settings().get_raw(), "zone.get_settings", default={})
        if zwarn:
            warnings.append(zwarn)
        return {
            "projectKey": project_key,
            "node_type": node_type,
            "type": "zone",
            "id": getattr(target_zone, "id", None),
            "name": getattr(target_zone, "name", None),
            "color": getattr(target_zone, "color", None),
            "items": getattr(target_zone, "items", []),
            "shared": getattr(target_zone, "shared", []),
            "settings_raw": zsettings,
            "warnings": warnings,
        }

    if kind == "project":
        metadata = project.get_metadata()
        settings = project.get_settings()
        raw = extract_raw_settings(settings, "project")
        variables, vwarn = safe_call(project.get_variables, "project.get_variables", default={})
        tags, twarn = safe_call(project.get_tags, "project.get_tags", default={})
        perms, pwarn = safe_call(project.get_permissions, "project.get_permissions", default={})
        for w in (vwarn, twarn, pwarn):
            if w:
                warnings.append(w)
        discussions = []
        if with_discussions:
            discussions, dwarn = _fetch_discussions(project)
            if dwarn:
                warnings.append(dwarn)
        return {
            "projectKey": project_key,
            "node_type": node_type,
            "type": "project",
            "name": project_key,
            "snapshot_hash": canonical_sha256(raw),
            "metadata": metadata,
            "variables": variables,
            "tags": tags,
            "permissions": perms,
            "settings_raw": raw,
            "discussions": discussions if with_discussions else None,
            "warnings": warnings,
        }

    raise DkuToolError(f"Unsupported object type '{obj_type}'.", exit_code=2)


def raw_get(client: Any, *, project_key: str, obj_type: str, name: str) -> dict[str, Any]:
    """Level-1 Fallback safe read-only raw JSON inspector."""
    kind = obj_type.lower()
    if kind == "connection":
        conn = client.get_connection(name)
        settings, swarn = safe_call(lambda: conn.get_settings().get_raw(), "connection.get_settings", is_admin_endpoint=True)
        if not swarn and settings is not None:
            return {"type": "connection", "name": name, "source": "get_settings", "raw": settings}
        info, iwarn = safe_call(lambda: conn.get_info(contextual_project_key=project_key), "connection.get_info")
        if iwarn:
            return {"type": "connection", "name": name, "error": iwarn, "admin_error": swarn}
        conn_type, raw_info = _normalize_connection_info(info)
        return {
            "type": "connection",
            "connection_type": conn_type,
            "name": name,
            "source": "get_info",
            "raw": raw_info,
            "warnings": [swarn] if swarn else [],
        }

    project = client.get_project(project_key)
    if kind == "dataset":
        raw = extract_raw_settings(project.get_dataset(name).get_settings(), "dataset")
    elif kind == "recipe":
        raw = extract_raw_settings(project.get_recipe(name).get_settings(), "recipe")
    elif kind == "project":
        raw = extract_raw_settings(project.get_settings(), "project")
    elif kind == "scenario":
        raw = extract_raw_settings(project.get_scenario(name).get_settings(), "scenario")
    elif kind == "zone":
        raw = extract_raw_settings(project.get_flow().get_zone(name).get_settings(), "zone")
    else:
        raise DkuToolError(f"Unsupported raw-get type '{obj_type}'.", exit_code=2)

    return {
        "projectKey": project_key,
        "type": kind,
        "name": name,
        "snapshot_hash": canonical_sha256(raw),
        "raw": raw,
    }


def _graph_nodes(graph: Any) -> dict[str, dict[str, Any]]:
    """Extract normalized {node_id: node_dict} from DSSProjectFlowGraph."""
    nodes = getattr(graph, "nodes", None)
    if isinstance(nodes, dict):
        return nodes
    data = getattr(graph, "data", None)
    if isinstance(data, dict) and isinstance(data.get("nodes"), dict):
        return data["nodes"]
    if hasattr(graph, "get_raw") and callable(graph.get_raw):
        raw = graph.get_raw()
        if isinstance(raw, dict) and isinstance(raw.get("nodes"), dict):
            return raw["nodes"]
    return {}


def _find_node_id(nodes: dict[str, dict[str, Any]], obj_name: str) -> str | None:
    if obj_name in nodes:
        return obj_name
    for nid, nodedata in nodes.items():
        if not isinstance(nodedata, dict):
            continue
        if nodedata.get("ref") == obj_name or nodedata.get("name") == obj_name:
            return nid
    return None


def lineage(
    client: Any,
    *,
    project_key: str,
    obj_name: str,
    depth: int = 2,
    column: str | None = None,
    include_usages: bool = False,
) -> dict[str, Any]:
    """Traverse upstream and downstream flow graph, usages, and optional column lineage."""
    project = client.get_project(project_key)
    flow = project.get_flow()
    graph = flow.get_graph()
    nodes = _graph_nodes(graph)
    warnings: list[dict[str, Any]] = []

    root_id = _find_node_id(nodes, obj_name)

    def _bfs(direction: str) -> list[dict[str, Any]]:
        if not root_id or root_id not in nodes:
            return []
        visited = {root_id}
        queue: deque[tuple[str, int]] = deque([(root_id, 0)])
        collected: list[dict[str, Any]] = []
        while queue:
            cur_id, d = queue.popleft()
            if d >= depth:
                continue
            cur_node = nodes.get(cur_id, {})
            neighbors = cur_node.get(direction) or []
            for nb_id in neighbors:
                if nb_id in visited:
                    continue
                visited.add(nb_id)
                nb = nodes.get(nb_id, {})
                collected.append(
                    {
                        "id": nb_id,
                        "hop": d + 1,
                        "type": nb.get("type"),
                        "subType": nb.get("subType"),
                        "ref": nb.get("ref") or nb_id,
                    }
                )
                queue.append((nb_id, d + 1))
        return collected

    upstream = _bfs("predecessors")
    downstream = _bfs("successors")

    # Fallback using DSSProjectFlowGraph helper methods if nodes dict lacked predecessors/successors
    if root_id and not upstream and hasattr(graph, "get_source_computables"):
        srcs, sw = safe_call(lambda: graph.get_source_computables(as_type="dict"), "graph.get_source_computables", default=[])
        if sw:
            warnings.append(sw)
        elif srcs and not nodes:
            upstream = [{"ref": str(s)} for s in srcs]

    usages_res: Any = None
    if include_usages:
        usages_res, uw = safe_call(lambda: project.get_dataset(obj_name).get_usages(), "dataset.get_usages", default=[])
        if uw:
            warnings.append(uw)

    col_lineage: Any = None
    if column:
        col_lineage, cw = safe_call(
            lambda: project.get_dataset(obj_name).get_column_lineage(column),
            "dataset.get_column_lineage",
            default=[],
        )
        if cw:
            warnings.append(cw)

    return {
        "projectKey": project_key,
        "object": obj_name,
        "node_id": root_id,
        "depth": depth,
        "upstream": upstream,
        "downstream": downstream,
        "usages": usages_res,
        "column_lineage": col_lineage,
        "warnings": warnings,
    }


_DSS_VAR_TEMPLATE_RE = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_.\-]*\}")


def _contains_dss_var_template(value: Any, *, _depth: int = 0) -> bool:
    if value is None or _depth > 8:
        return False
    if isinstance(value, str):
        return bool(_DSS_VAR_TEMPLATE_RE.search(value))
    if isinstance(value, dict):
        return any(_contains_dss_var_template(v, _depth=_depth + 1) for v in value.values())
    if isinstance(value, (list, tuple, set)):
        return any(_contains_dss_var_template(v, _depth=_depth + 1) for v in value)
    return False


def detect_live_signals(
    *,
    params: Any = None,
    payload: Any = None,
    extra_values: Any = None,
    op: str | None = None,
) -> list[str]:
    """Emit compact generic runtime pattern signals to trigger pluggable team subtrees."""
    signals: list[str] = []
    if (
        op == "update-variables"
        or _contains_dss_var_template(params)
        or _contains_dss_var_template(payload)
        or _contains_dss_var_template(extra_values)
    ):
        signals.append("parameterized_variables")
    return signals


def build_contextual_checks(
    *,
    dataset_type: str | None,
    ds_raw: dict[str, Any],
    schema_columns: list[dict[str, Any]] | None,
    has_sql_recipe: bool,
    include_alignment: bool = True,
) -> list[dict[str, Any]]:
    """Build dual-AND-gated dialect, manual-DDL alignment, and float-precision checks."""
    checks: list[dict[str, Any]] = []
    params = (ds_raw.get("params") or {}) if isinstance(ds_raw, dict) else {}
    managed = bool(ds_raw.get("managed", False)) if isinstance(ds_raw, dict) else False
    tcm = params.get("tableCreationMode")

    is_redshift = bool(dataset_type and "redshift" in str(dataset_type).lower())
    if is_redshift:
        conn = params.get("connection") or "<conn>"
        checks.append(
            {
                "id": "redshift_ddl_probe",
                "ref": "references/dialects/redshift.md",
                "message": (
                    f"Redshift dataset detected: inspect physical DDL via "
                    f'`dku-tool sql-check --connection {conn} --query "SHOW TABLE ..."` (or `SHOW VIEW ...`).'
                ),
            }
        )

    if include_alignment and managed and tcm == "manual" and has_sql_recipe:
        checks.append(
            {
                "id": "three_way_alignment_required",
                "ref": "references/checks/manual-ddl-alignment.md",
                "message": (
                    "Manual DDL + SQL recipe detected: verify matching column ORDER and DATA TYPES across "
                    "(1) manual creation SQL, (2) SQL recipe SELECT output, and (3) live physical table DDL."
                ),
            }
        )

    float_cols = [
        str(c.get("name"))
        for c in (schema_columns or [])
        if isinstance(c, dict)
        and str(c.get("type", "")).lower() in ("float", "double")
        and c.get("name")
    ][:10]
    if float_cols:
        checks.append(
            {
                "id": "float_precision_warning",
                "ref": "references/dialects/redshift.md" if is_redshift else "references/sql-and-virtualization.md",
                "columns": float_cols,
                "message": (
                    (
                        "Dataset schema uses binary float/double (Redshift REAL/FLOAT8). "
                        if is_redshift
                        else "Dataset schema uses IEEE 754 binary float/double. "
                    )
                    + "Verify DECIMAL(p, s) in manual DDL + explicit SQL CAST if exact numeric precision is required."
                ),
            }
        )

    return checks


def explain_sql_mode(
    client: Any,
    *,
    project_key: str,
    dataset_name: str,
    kb_root: Path | None = None,
) -> dict[str, Any]:
    """Perform 4-layer diagnosis explaining manual creation SQL vs virtualization + rationale."""
    node_type = get_node_type(client)
    project = client.get_project(project_key)
    kb = load_kb_context(kb_root, project_key)
    warnings: list[dict[str, Any]] = []

    ds = project.get_dataset(dataset_name)
    settings = ds.get_settings()
    raw = extract_raw_settings(settings, "dataset")
    metadata, mwarn = safe_call(ds.get_metadata, "dataset.get_metadata", default={})
    if mwarn:
        warnings.append(mwarn)
    zone = _resolve_dataset_zone(project, ds, dataset_name)

    params = raw.get("params") or {}
    flow_opts = raw.get("flowOptions") or {}
    managed = bool(raw.get("managed", False))
    mode = params.get("mode")
    table_creation_mode = params.get("tableCreationMode")

    # Inspect connection/version-dependent DDL and query keys without guessing a fixed name
    ddl_like_keys = {
        k: v
        for k, v in params.items()
        if any(tok in k.lower() for tok in ("creation", "ddl", "createstatement", "query", "sql"))
    }

    # Layer 1 & 2 classification
    layer1_manual_ddl = {
        "active": bool(managed and table_creation_mode == "manual"),
        "managed": managed,
        "params_mode": mode,
        "tableCreationMode": table_creation_mode,
        "detected_sql_ddl_keys": ddl_like_keys,
        "guardrail": (
            "Manual DDL enabled: never use drop_and_recreate=True or autodetect_settings()."
            if managed and table_creation_mode == "manual"
            else None
        ),
    }

    layer2_external_query = {
        "active": bool((not managed) and mode == "query"),
        "managed": managed,
        "params_mode": mode,
        "can_feed_sql_recipe": not ((not managed) and mode == "query"),
        "guardrail": (
            "External SQL Query dataset (mode='query'): read-only virtual query; CANNOT be used as input to SQL recipes."
            if (not managed) and mode == "query"
            else None
        ),
    }

    # Layer 3: Pipeline virtualization
    proj_settings, psw = safe_call(lambda: project.get_settings().get_raw(), "project.get_settings", default={})
    if psw:
        warnings.append(psw)
    proj_settings_inner = (proj_settings or {}).get("settings") or {}
    pipeline_flags = {
        k: v
        for k, v in proj_settings_inner.items()
        if "pipeline" in k.lower() or "virtual" in k.lower()
    }
    layer3_pipeline_virtualization = {
        "virtualizable": flow_opts.get("virtualizable"),
        "rebuildBehavior": flow_opts.get("rebuildBehavior"),
        "crossProjectBuildBehavior": flow_opts.get("crossProjectBuildBehavior"),
        "project_pipeline_settings": pipeline_flags,
    }

    # Layer 4: Upstream and downstream recipes from flow graph
    upstream_recipes: list[dict[str, Any]] = []
    downstream_recipes: list[dict[str, Any]] = []
    upstream_recipe_payloads: list[Any] = []
    graph, gwarn = safe_call(lambda: project.get_flow().get_graph(), "flow.get_graph")
    if gwarn:
        warnings.append(gwarn)
    elif graph is not None:
        nodes = _graph_nodes(graph)
        ds_nid = _find_node_id(nodes, dataset_name)
        if ds_nid and ds_nid in nodes:
            node = nodes[ds_nid]
            for pred_id in node.get("predecessors") or []:
                pnode = nodes.get(pred_id, {})
                ptype = str(pnode.get("type", "")).upper()
                if "RECIPE" in ptype:
                    rname = str(pnode.get("ref") or pred_id)
                    rinfo: dict[str, Any] = {
                        "name": rname,
                        "graph_type": ptype,
                        "subType": pnode.get("subType"),
                    }
                    if ptype == "RUNNABLE_IMPLICIT_RECIPE":
                        rinfo["implicit"] = True
                        upstream_recipes.append(rinfo)
                        continue
                    r_settings, rsw = safe_call(
                        lambda rn=rname: project.get_recipe(rn).get_settings(),
                        f"recipe({rname}).get_settings",
                    )
                    if rsw:
                        warnings.append(rsw)
                    elif r_settings is not None:
                        r_raw = extract_raw_settings(r_settings, "recipe")
                        r_def = r_raw.get("recipe") if isinstance(r_raw.get("recipe"), dict) else r_raw
                        if hasattr(r_settings, "get_payload"):
                            upstream_recipe_payloads.append(r_settings.get_payload())
                        elif hasattr(r_settings, "get_code"):
                            upstream_recipe_payloads.append(r_settings.get_code())
                        else:
                            upstream_recipe_payloads.append(r_def.get("payload"))
                        rinfo.update(
                            {
                                "type": getattr(r_settings, "type", None) or r_def.get("type"),
                                "shortDesc": getattr(r_settings, "short_description", None) or r_def.get("shortDesc"),
                                "description": getattr(r_settings, "description", None) or r_def.get("description"),
                                "params_pipelining": {
                                    k: v
                                    for k, v in (r_def.get("params") or {}).items()
                                    if "pipeline" in k.lower() or "virtual" in k.lower()
                                },
                            }
                        )
                    upstream_recipes.append(rinfo)

            for succ_id in node.get("successors") or []:
                snode = nodes.get(succ_id, {})
                if "RECIPE" in str(snode.get("type", "")).upper():
                    downstream_recipes.append(
                        {
                            "name": str(snode.get("ref") or succ_id),
                            "subType": snode.get("subType"),
                        }
                    )

    ctx = build_dataset_structural_context(
        project_key=project_key,
        dataset_name=dataset_name,
        ds_raw=raw,
        zone_name=(zone or {}).get("name"),
        zone_id=(zone or {}).get("id"),
        node_type=node_type,
    )
    inv = evaluate_invariants(ctx, kb_bundle=kb)
    tags = (metadata or {}).get("tags") or raw.get("tags") or []
    adrs = find_matching_adrs(kb, dataset_name=dataset_name, zone_name=(zone or {}).get("name"), tags=tags)

    ds_schema, _ = safe_call(ds.get_schema, "dataset.get_schema", default={})
    schema_cols = (
        (ds_schema or {}).get("columns")
        or getattr(settings, "schema_columns", None)
        or (raw.get("schema") or {}).get("columns")
        or []
    )

    def _is_sql_recipe_entry(r_entry: dict[str, Any]) -> bool:
        rtype = str(r_entry.get("type") or r_entry.get("subType") or "").lower()
        if rtype in ("sql_query", "sql_script"):
            return True
        if not rtype and r_entry.get("name"):
            rs, rsw = safe_call(
                lambda rn=str(r_entry["name"]): project.get_recipe(rn).get_settings(),
                f"recipe({r_entry['name']}).get_settings",
            )
            if not rsw and rs is not None:
                return str(getattr(rs, "type", "")).lower() in ("sql_query", "sql_script")
        return False

    has_sql_recipe = any(_is_sql_recipe_entry(r) for r in (upstream_recipes + downstream_recipes))
    contextual_checks = build_contextual_checks(
        dataset_type=raw.get("type"),
        ds_raw=raw,
        schema_columns=schema_cols,
        has_sql_recipe=has_sql_recipe,
        include_alignment=True,
    )
    signals = detect_live_signals(params=params, payload=upstream_recipe_payloads)
    matched_trees = match_team_trees(kb, signals=signals)

    return {
        "projectKey": project_key,
        "dataset": dataset_name,
        "dataset_type": raw.get("type"),
        "connection": params.get("connection"),
        "zone": zone,
        "layers": {
            "layer1_managed_manual_ddl": layer1_manual_ddl,
            "layer2_external_sql_query": layer2_external_query,
            "layer3_pipeline_virtualization": layer3_pipeline_virtualization,
            "layer4_upstream_recipes": upstream_recipes,
            "downstream_recipes": downstream_recipes,
        },
        "rationale": {
            "shortDesc": raw.get("shortDesc") or (metadata or {}).get("shortDesc"),
            "description": (metadata or {}).get("description") or raw.get("description"),
            "tags": tags,
            "custom_kv": ((metadata or {}).get("custom") or {}).get("kv", {}),
            "matching_adrs": adrs,
        },
        "invariants": inv,
        "contextual_checks": contextual_checks,
        "detected_signals": signals,
        "matched_team_trees": matched_trees,
        "warnings": warnings,
    }


_FORBIDDEN_SQL_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|MERGE|GRANT|REVOKE|REPLACE|COPY|CALL|EXEC)\b",
    re.IGNORECASE,
)


def _validate_readonly_sql(sql: str) -> str:
    # Strip string literals & comments before checking statement count / forbidden keywords
    no_comments = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    no_comments = re.sub(r"--[^\r\n]*", " ", no_comments)
    stripped = no_comments.strip()
    if not stripped:
        raise DkuToolError("SQL query is empty.", exit_code=2)

    # Allow single optional trailing semicolon, reject multi-statement batches
    no_strings = re.sub(r"'([^']|'')*'", "''", stripped)
    no_strings_trim = no_strings.rstrip(";").strip()
    if ";" in no_strings_trim:
        raise DkuToolError(
            "sql-check allows a single read-only SELECT/WITH/EXPLAIN statement only.",
            exit_code=3,
        )

    first_word = re.match(r"^\s*([A-Za-z_]+)", no_strings_trim)
    if not first_word or first_word.group(1).upper() not in ("SELECT", "WITH", "EXPLAIN", "SHOW"):
        raise DkuToolError(
            "sql-check enforces read-only queries starting with SELECT, WITH, EXPLAIN, or SHOW.",
            exit_code=3,
        )

    forbidden = _FORBIDDEN_SQL_RE.search(no_strings_trim)
    if forbidden:
        raise DkuToolError(
            f"Forbidden non-read-only SQL keyword '{forbidden.group(1)}' detected in sql-check.",
            exit_code=3,
        )
    return sql


def sql_check(
    client: Any,
    *,
    connection: str | None = None,
    dataset_full_name: str | None = None,
    query: str | None = None,
    query_file: Path | None = None,
    project_key: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Execute a bounded read-only ad-hoc SQL check and enforce DSSSQLQuery.verify()."""
    if not connection and not dataset_full_name:
        raise DkuToolError("sql-check requires --connection or --dataset.", exit_code=2)

    if query_file is not None:
        if not query_file.exists():
            raise DkuToolError(f"SQL query file not found: {query_file}", exit_code=2)
        sql_text = query_file.read_text(encoding="utf-8")
    elif query is not None:
        sql_text = query
    else:
        raise DkuToolError("sql-check requires --query or --query-file.", exit_code=2)

    _validate_readonly_sql(sql_text)

    q = client.sql_query(
        sql_text,
        connection=connection,
        dataset_full_name=dataset_full_name,
        project_key=project_key,
    )
    rows: list[Any] = []
    schema: Any = None
    verified = False
    try:
        schema = q.get_schema()
        max_rows = max(0, limit)
        for idx, row in enumerate(q.iter_rows()):
            if idx >= max_rows:
                break
            rows.append(row)
        q.verify()
        verified = True
    finally:
        if hasattr(q, "close") and callable(q.close):
            try:
                q.close()
            except Exception:
                pass

    return {
        "connection": connection,
        "dataset_full_name": dataset_full_name,
        "projectKey": project_key,
        "limit": limit,
        "row_count": len(rows),
        "schema": schema,
        "rows": rows,
        "verified": verified,
    }


def audit_kb(
    client: Any,
    *,
    project_key: str,
    kb_root: Path | None = None,
) -> dict[str, Any]:
    """Audit live DSS anomalies lacking rationale and stale Git KB ADRs/invariants."""
    project = client.get_project(project_key)
    kb = load_kb_context(kb_root, project_key)
    warnings: list[dict[str, Any]] = []

    zones, item_to_zone = _zone_lookup_maps(project)
    zone_names = {z.get("name") for z in zones if z.get("name")} | {z.get("id") for z in zones if z.get("id")}

    graph, gwarn = safe_call(lambda: project.get_flow().get_graph(), "flow.get_graph")
    if gwarn:
        warnings.append(gwarn)
    nodes = _graph_nodes(graph) if graph is not None else {}

    ds_items = _list_items_compat(project.list_datasets) or []
    rc_items = _list_items_compat(project.list_recipes) or []

    live_dataset_names: set[str] = set()
    live_recipe_names: set[str] = set()
    undocumented_anomalies: list[dict[str, Any]] = []
    live_adr_tags: dict[str, list[str]] = {}

    for item in ds_items:
        dname = str(item.get("name") if isinstance(item, dict) else getattr(item, "name", ""))
        if not dname:
            continue
        live_dataset_names.add(dname)
        ds_obj = project.get_dataset(dname)
        raw, rwarn = safe_call(lambda d=ds_obj: extract_raw_settings(d.get_settings(), "dataset"), f"dataset({dname}).get_settings")
        if rwarn:
            warnings.append(rwarn)
            continue
        raw = raw or {}
        meta, _ = safe_call(ds_obj.get_metadata, f"dataset({dname}).get_metadata", default={})
        params = raw.get("params") or {}
        flow_opts = raw.get("flowOptions") or {}
        managed = bool(raw.get("managed", False))
        tcm = params.get("tableCreationMode")
        mode = params.get("mode")
        virt = flow_opts.get("virtualizable")

        desc = ((meta or {}).get("description") or raw.get("description") or "").strip()
        short_desc = (raw.get("shortDesc") or (meta or {}).get("shortDesc") or "").strip()
        tags = list((meta or {}).get("tags") or raw.get("tags") or [])
        for t in tags:
            if str(t).startswith("kb:adr-"):
                live_adr_tags.setdefault(str(t), []).append(f"dataset:{dname}")

        has_rationale = bool(desc or short_desc or any(str(t).startswith("kb:") for t in tags))

        if managed and tcm == "manual" and not has_rationale:
            undocumented_anomalies.append(
                {
                    "object_type": "dataset",
                    "name": dname,
                    "anomaly": "manual_ddl_missing_rationale",
                    "detail": "tableCreationMode='manual' lacks DSS description/shortDesc or kb:* pointer tag.",
                }
            )
        if (not managed) and mode == "query" and not has_rationale:
            undocumented_anomalies.append(
                {
                    "object_type": "dataset",
                    "name": dname,
                    "anomaly": "external_sql_query_missing_rationale",
                    "detail": "External SQL Query dataset (mode='query') lacks DSS description/shortDesc or kb:* pointer tag.",
                }
            )

        nid = _find_node_id(nodes, dname)
        is_intermediate = bool(nid and nodes.get(nid, {}).get("predecessors") and nodes.get(nid, {}).get("successors"))
        if is_intermediate and virt is False and not has_rationale:
            undocumented_anomalies.append(
                {
                    "object_type": "dataset",
                    "name": dname,
                    "anomaly": "non_virtualized_intermediate_missing_rationale",
                    "detail": "Intermediate dataset has flowOptions.virtualizable=False without explanation.",
                }
            )

    for item in rc_items:
        rname = str(item.get("name") if isinstance(item, dict) else getattr(item, "name", ""))
        rtype = str(item.get("type") if isinstance(item, dict) else getattr(item, "type", ""))
        if not rname:
            continue
        live_recipe_names.add(rname)
        if rtype == "sql_script":
            rec = project.get_recipe(rname)
            r_set, rwarn = safe_call(rec.get_settings, f"recipe({rname}).get_settings")
            if rwarn or r_set is None:
                if rwarn:
                    warnings.append(rwarn)
                continue
            r_raw = extract_raw_settings(r_set, "recipe")
            r_def = r_raw.get("recipe") if isinstance(r_raw.get("recipe"), dict) else r_raw
            r_desc = (getattr(r_set, "description", None) or r_def.get("description") or "").strip()
            r_short = (getattr(r_set, "short_description", None) or r_def.get("shortDesc") or "").strip()
            r_meta, _ = safe_call(rec.get_metadata, f"recipe({rname}).get_metadata", default={})
            r_tags = list((r_meta or {}).get("tags") or r_def.get("tags") or [])
            for t in r_tags:
                if str(t).startswith("kb:adr-"):
                    live_adr_tags.setdefault(str(t), []).append(f"recipe:{rname}")
            if not (r_desc or r_short or any(str(t).startswith("kb:") for t in r_tags)):
                undocumented_anomalies.append(
                    {
                        "object_type": "recipe",
                        "name": rname,
                        "anomaly": "sql_script_missing_rationale",
                        "detail": "sql_script recipe lacks description/shortDesc explaining why sql_query was not used.",
                    }
                )

    # Check stale Git ADRs and project invariant rules
    stale_kb_refs: list[dict[str, Any]] = []
    known_adr_tags: set[str] = set()
    for adr in kb["adrs"]:
        if adr.get("dss_pointer_tag"):
            known_adr_tags.add(str(adr["dss_pointer_tag"]))
        scope = adr.get("scope") or {}
        for d in scope.get("datasets") or []:
            if d not in live_dataset_names:
                stale_kb_refs.append({"source": adr["file"], "kind": "adr_dataset", "missing_object": d})
        for r in scope.get("recipes") or []:
            if r not in live_recipe_names:
                stale_kb_refs.append({"source": adr["file"], "kind": "adr_recipe", "missing_object": r})
        for z in scope.get("zones") or []:
            if z not in zone_names:
                stale_kb_refs.append({"source": adr["file"], "kind": "adr_zone", "missing_object": z})

    rule_hygiene_warnings: list[dict[str, Any]] = []
    proj_inv = kb.get("project_invariants") or {}
    for rule in proj_inv.get("rules") or []:
        if not isinstance(rule, dict):
            continue
        match = rule.get("match") or {}
        if "zone_name" in match and match["zone_name"] not in zone_names:
            stale_kb_refs.append(
                {
                    "source": kb.get("project_invariants_source"),
                    "kind": "invariant_zone",
                    "rule_id": rule.get("id"),
                    "missing_object": match["zone_name"],
                }
            )
        if "dataset_name" in match and match["dataset_name"] not in live_dataset_names:
            stale_kb_refs.append(
                {
                    "source": kb.get("project_invariants_source"),
                    "kind": "invariant_dataset",
                    "rule_id": rule.get("id"),
                    "missing_object": match["dataset_name"],
                }
            )
        if any(k in match for k in ("require_tags_any", "tags", "require_tags")):
            rule_hygiene_warnings.append(
                {
                    "rule_id": rule.get("id"),
                    "message": "Rule matches mutable UI tags instead of structural live properties.",
                }
            )

    orphaned_dss_tags: list[dict[str, Any]] = []
    if kb["kb_root"]:
        for tag, owners in live_adr_tags.items():
            if tag not in known_adr_tags:
                orphaned_dss_tags.append({"tag": tag, "objects": owners})

    return {
        "projectKey": project_key,
        "kb_status": {
            "kb_root": kb["kb_root"],
            "project_kb_present": kb["project_kb_present"],
            "adrs_checked": len(kb["adrs"]),
        },
        "undocumented_anomalies": undocumented_anomalies,
        "stale_kb_references": stale_kb_refs,
        "orphaned_dss_adr_tags": orphaned_dss_tags,
        "rule_hygiene_warnings": rule_hygiene_warnings,
        "clean": not (undocumented_anomalies or stale_kb_refs or orphaned_dss_tags or rule_hygiene_warnings),
        "warnings": warnings,
    }
