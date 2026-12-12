"""P2 Project/API Deployer and live/offline Dataiku bundle (.zip) operations."""

from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dku_tool.client import DkuToolError, get_node_type, safe_call
from dku_tool.introspect import canonical_sha256


def _extract_bundle_secret_safe_vars(raw_vars: Any) -> dict[str, Any]:
    if not isinstance(raw_vars, dict):
        return {}
    out: dict[str, Any] = {}
    for scope in ("standard", "local"):
        sec = raw_vars.get(scope)
        if isinstance(sec, dict):
            cleaned: dict[str, Any] = {}
            for k, v in sec.items():
                kl = str(k).lower()
                if any(tok in kl for tok in ("secret", "password", "token", "api_key", "apikey")):
                    cleaned[str(k)] = "<redacted>"
                else:
                    cleaned[str(k)] = v
            out[scope] = cleaned
    return out


def _read_zip_json(zf: zipfile.ZipFile, member: str) -> Any:
    with zf.open(member) as fp:
        return json.loads(fp.read().decode("utf-8"))


def _read_zip_bytes_sha256(zf: zipfile.ZipFile, member: str) -> str:
    h = hashlib.sha256()
    with zf.open(member) as fp:
        while True:
            chunk = fp.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def bundle_inspect(archive: Path) -> dict[str, Any]:
    """Inspect an exported Dataiku bundle .zip dynamically without hardcoding a fixed manifest path."""
    if not archive.exists():
        raise DkuToolError(f"Bundle archive not found: {archive}", exit_code=2)
    if not zipfile.is_zipfile(archive):
        raise DkuToolError(f"File is not a valid .zip bundle archive: {archive}", exit_code=2)

    with zipfile.ZipFile(archive, "r") as zf:
        infos = [info for info in zf.infolist() if not info.is_dir()]
        names = [info.filename for info in infos]
        total_uncompressed = sum(info.file_size for info in infos)

        # Dynamically locate root manifest JSON files and project_config/ prefix
        top_level_jsons = [n for n in names if "/" not in n and n.lower().endswith(".json")]
        manifests: dict[str, Any] = {}
        manifest_meta: dict[str, Any] = {}
        for tj in sorted(top_level_jsons):
            try:
                parsed = _read_zip_json(zf, tj)
                manifests[tj] = parsed
                if isinstance(parsed, dict):
                    for key in ("bundleId", "projectKey", "exportManifest", "contentSummary", "releaseNotes", "includedDatasets"):
                        if key in parsed and key not in manifest_meta:
                            manifest_meta[key] = parsed[key]
            except Exception:
                manifests[tj] = "<unparseable>"

        has_project_config = any(n.startswith("project_config/") for n in names)
        cfg_prefix = "project_config/" if has_project_config else ""

        params_data: dict[str, Any] = {}
        params_path = f"{cfg_prefix}params.json"
        if params_path in names:
            try:
                loaded = _read_zip_json(zf, params_path)
                if isinstance(loaded, dict):
                    params_data = loaded
            except Exception:
                pass

        variables_data: dict[str, Any] = {}
        vars_path = f"{cfg_prefix}variables.json"
        if vars_path in names:
            try:
                variables_data = _extract_bundle_secret_safe_vars(_read_zip_json(zf, vars_path))
            except Exception:
                pass

        ext_libs: Any = None
        ext_lib_path = f"{cfg_prefix}lib/external-libraries.json"
        if ext_lib_path in names:
            try:
                ext_libs = _read_zip_json(zf, ext_lib_path)
            except Exception:
                pass

        datasets: list[dict[str, Any]] = []
        recipes: dict[str, dict[str, Any]] = {}
        scenarios: list[dict[str, Any]] = []
        wiki_files: list[str] = []
        lib_files: list[str] = []
        zone_files: list[str] = []
        static_artifacts: list[str] = []

        ds_prefix = f"{cfg_prefix}datasets/"
        rc_prefix = f"{cfg_prefix}recipes/"
        sc_prefix = f"{cfg_prefix}scenarios/"
        wiki_prefix = f"{cfg_prefix}wiki/"
        lib_prefix = f"{cfg_prefix}lib/"

        for name in sorted(names):
            if name in top_level_jsons:
                continue
            if has_project_config and not name.startswith("project_config/"):
                static_artifacts.append(name)
                continue

            if name.startswith(ds_prefix) and name.lower().endswith(".json"):
                ds_name = name[len(ds_prefix) : -5]
                if "/" in ds_name:
                    continue
                try:
                    ds_raw = _read_zip_json(zf, name)
                except Exception:
                    ds_raw = {}
                params = (ds_raw.get("params") or {}) if isinstance(ds_raw, dict) else {}
                flow_opts = (ds_raw.get("flowOptions") or {}) if isinstance(ds_raw, dict) else {}
                cols = ((ds_raw.get("schema") or {}).get("columns") or []) if isinstance(ds_raw, dict) else []
                datasets.append(
                    {
                        "name": ds_raw.get("name", ds_name) if isinstance(ds_raw, dict) else ds_name,
                        "type": ds_raw.get("type") if isinstance(ds_raw, dict) else None,
                        "managed": bool(ds_raw.get("managed", False)) if isinstance(ds_raw, dict) else False,
                        "mode": params.get("mode"),
                        "tableCreationMode": params.get("tableCreationMode"),
                        "virtualizable": flow_opts.get("virtualizable"),
                        "connection": params.get("connection"),
                        "schema_column_count": len(cols),
                        "shortDesc": ds_raw.get("shortDesc") if isinstance(ds_raw, dict) else None,
                        "tags": ds_raw.get("tags", []) if isinstance(ds_raw, dict) else [],
                        "sha256": _read_zip_bytes_sha256(zf, name),
                    }
                )
            elif name.startswith(rc_prefix):
                rel = name[len(rc_prefix) :]
                if "/" in rel:
                    continue
                stem, _, ext = rel.rpartition(".")
                if not stem:
                    continue
                rec_entry = recipes.setdefault(
                    stem,
                    {"name": stem, "files": [], "hashes": {}},
                )
                rec_entry["files"].append(rel)
                rec_entry["hashes"][rel] = _read_zip_bytes_sha256(zf, name)
                if ext.lower() == "json":
                    try:
                        r_raw = _read_zip_json(zf, name)
                        if isinstance(r_raw, dict):
                            rec_entry["type"] = r_raw.get("type")
                            rec_entry["shortDesc"] = r_raw.get("shortDesc")
                            rec_entry["description"] = r_raw.get("description")
                            rec_entry["tags"] = r_raw.get("tags", [])
                            rec_entry["inputs"] = list((r_raw.get("inputs") or {}).keys())
                            rec_entry["outputs"] = list((r_raw.get("outputs") or {}).keys())
                    except Exception:
                        pass
            elif name.startswith(sc_prefix) and name.lower().endswith(".json"):
                sc_name = name[len(sc_prefix) : -5]
                try:
                    sc_raw = _read_zip_json(zf, name)
                except Exception:
                    sc_raw = {}
                scenarios.append(
                    {
                        "id": sc_raw.get("id", sc_name) if isinstance(sc_raw, dict) else sc_name,
                        "name": sc_raw.get("name", sc_name) if isinstance(sc_raw, dict) else sc_name,
                        "type": sc_raw.get("type") if isinstance(sc_raw, dict) else None,
                        "active": sc_raw.get("active") if isinstance(sc_raw, dict) else None,
                        "sha256": _read_zip_bytes_sha256(zf, name),
                    }
                )
            elif name.startswith(wiki_prefix):
                wiki_files.append(name[len(wiki_prefix) :])
            elif name.startswith(lib_prefix):
                lib_files.append(name[len(lib_prefix) :])
            elif "zone" in name.lower():
                zone_files.append(name)

        project_key = manifest_meta.get("projectKey") or params_data.get("projectKey")
        bundle_id = manifest_meta.get("bundleId")
        sql_mode_summary = {
            "manual_ddl_datasets": [d["name"] for d in datasets if d["managed"] and d["tableCreationMode"] == "manual"],
            "external_query_datasets": [d["name"] for d in datasets if (not d["managed"]) and d["mode"] == "query"],
            "virtualizable_datasets": [d["name"] for d in datasets if d["virtualizable"] is True],
        }

        return {
            "offline": True,
            "archive": str(archive),
            "file_size_bytes": archive.stat().st_size,
            "uncompressed_bytes": total_uncompressed,
            "entry_count": len(names),
            "config_prefix": cfg_prefix or "<root>",
            "projectKey": project_key,
            "bundleId": bundle_id,
            "manifest_files": sorted(manifests.keys()),
            "manifests": manifests,
            "project_params": {
                "name": params_data.get("name"),
                "shortDesc": params_data.get("shortDesc"),
                "tags": params_data.get("tags", []),
                "flowZones_count": len(params_data.get("flowZones", [])) if isinstance(params_data.get("flowZones"), list) else None,
                "settings_pipeline_keys": {
                    k: v
                    for k, v in (params_data.get("settings") or {}).items()
                    if "pipeline" in k.lower() or "virtual" in k.lower()
                },
            },
            "variables": variables_data,
            "sql_mode_summary": sql_mode_summary,
            "datasets": datasets,
            "recipes": [recipes[k] for k in sorted(recipes.keys())],
            "scenarios": scenarios,
            "wiki_files": wiki_files,
            "lib_files": lib_files,
            "external_libraries": ext_libs,
            "zone_files": zone_files,
            "bundled_static_artifacts": static_artifacts[:100],
            "bundled_static_artifacts_count": len(static_artifacts),
        }


def bundle_diff(old_archive: Path, new_archive: Path) -> dict[str, Any]:
    """Compare two offline Dataiku bundle .zip files semantically and by file checksum."""
    old_info = bundle_inspect(old_archive)
    new_info = bundle_inspect(new_archive)

    def _entry_hashes(path: Path) -> dict[str, str]:
        with zipfile.ZipFile(path, "r") as zf:
            return {
                info.filename: _read_zip_bytes_sha256(zf, info.filename)
                for info in zf.infolist()
                if not info.is_dir()
            }

    old_files = _entry_hashes(old_archive)
    new_files = _entry_hashes(new_archive)

    added_files = sorted(set(new_files) - set(old_files))
    removed_files = sorted(set(old_files) - set(new_files))
    modified_files = sorted(f for f in (set(old_files) & set(new_files)) if old_files[f] != new_files[f])

    def _diff_named(old_list: list[dict[str, Any]], new_list: list[dict[str, Any]], key: str = "name") -> dict[str, Any]:
        old_map = {str(item[key]): item for item in old_list}
        new_map = {str(item[key]): item for item in new_list}
        added = sorted(set(new_map) - set(old_map))
        removed = sorted(set(old_map) - set(new_map))
        changed: list[dict[str, Any]] = []
        for k in sorted(set(old_map) & set(new_map)):
            if canonical_sha256(old_map[k]) != canonical_sha256(new_map[k]):
                changed.append({"name": k, "old": old_map[k], "new": new_map[k]})
        return {"added": added, "removed": removed, "changed": changed}

    vars_diff: dict[str, Any] = {}
    for scope in ("standard", "local"):
        ov = (old_info.get("variables") or {}).get(scope, {})
        nv = (new_info.get("variables") or {}).get(scope, {})
        vars_diff[scope] = {
            "added": sorted(set(nv) - set(ov)),
            "removed": sorted(set(ov) - set(nv)),
            "changed": sorted(k for k in (set(ov) & set(nv)) if ov[k] != nv[k]),
        }

    return {
        "offline": True,
        "old_archive": str(old_archive),
        "new_archive": str(new_archive),
        "old_bundleId": old_info.get("bundleId"),
        "new_bundleId": new_info.get("bundleId"),
        "projectKey": new_info.get("projectKey") or old_info.get("projectKey"),
        "file_changes": {
            "added_count": len(added_files),
            "removed_count": len(removed_files),
            "modified_count": len(modified_files),
            "added": added_files[:100],
            "removed": removed_files[:100],
            "modified": modified_files[:100],
        },
        "datasets_diff": _diff_named(old_info["datasets"], new_info["datasets"]),
        "recipes_diff": _diff_named(old_info["recipes"], new_info["recipes"]),
        "scenarios_diff": _diff_named(old_info["scenarios"], new_info["scenarios"], key="id"),
        "variables_diff": vars_diff,
    }


def bundle_list(client: Any, *, project_key: str, source: str = "all") -> dict[str, Any]:
    """List exported and/or imported bundles on a live DSS project."""
    node_type = get_node_type(client)
    project = client.get_project(project_key)
    exported: Any = None
    imported: Any = None
    warnings: list[dict[str, Any]] = []

    if source in ("exported", "all"):
        exported, ew = safe_call(project.list_exported_bundles, "project.list_exported_bundles")
        if ew:
            warnings.append(ew)
    if source in ("imported", "all"):
        imported, iw = safe_call(project.list_imported_bundles, "project.list_imported_bundles")
        if iw:
            warnings.append(iw)

    return {
        "projectKey": project_key,
        "node_type": node_type,
        "source": source,
        "exported": exported,
        "imported": imported,
        "warnings": warnings,
    }


def _write_plan_file(plan_out: Path, plan: dict[str, Any]) -> None:
    plan_out.parent.mkdir(parents=True, exist_ok=True)
    plan_out.write_text(json.dumps(plan, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


def bundle_export(
    client: Any,
    *,
    project_key: str,
    bundle_id: str,
    out_zip: Path | None = None,
    execute: bool = False,
    plan_out: Path | None = None,
) -> dict[str, Any]:
    """Dry-run, plan, or execute bundle export (and optional archive download) on a DESIGN node."""
    node_type = get_node_type(client)
    if node_type != "DESIGN":
        raise DkuToolError(
            f"bundle-export requires a DESIGN node, but connected instance is '{node_type}'.",
            exit_code=3,
        )

    project = client.get_project(project_key)
    existing, warn = safe_call(project.list_exported_bundles, "project.list_exported_bundles", default={})
    snap_hash = canonical_sha256(existing or {})
    existing_ids = [b.get("bundleId") for b in ((existing or {}).get("bundles") or []) if isinstance(b, dict)]

    if plan_out is not None:
        plan = {
            "plan_version": 1,
            "tier": "T2",
            "project_key": project_key,
            "op": "bundle-export",
            "target": bundle_id,
            "snapshot_hash": snap_hash,
            "node_type": node_type,
            "patch": {"bundle_id": bundle_id, "out_zip": str(out_zip) if out_zip else None},
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        _write_plan_file(plan_out, plan)

    if not execute:
        return {
            "dry_run": True,
            "executed": False,
            "tier": "T2",
            "projectKey": project_key,
            "node_type": node_type,
            "bundleId": bundle_id,
            "already_exists": bundle_id in existing_ids,
            "out_zip": str(out_zip) if out_zip else None,
            "plan_file": str(plan_out) if plan_out else None,
            "warnings": [warn] if warn else [],
        }

    export_res = project.export_bundle(bundle_id)
    downloaded_to: str | None = None
    if out_zip is not None:
        out_zip.parent.mkdir(parents=True, exist_ok=True)
        if hasattr(project, "download_exported_bundle_archive_to_file"):
            project.download_exported_bundle_archive_to_file(bundle_id, str(out_zip))
        else:
            with project.get_exported_bundle_archive_stream(bundle_id) as stream:
                with open(out_zip, "wb") as fp:
                    if hasattr(stream, "iter_content"):
                        for chunk in stream.iter_content(chunk_size=65536):
                            if chunk:
                                fp.write(chunk)
                    else:
                        fp.write(stream.read())
        downloaded_to = str(out_zip)

    return {
        "dry_run": False,
        "executed": True,
        "projectKey": project_key,
        "bundleId": bundle_id,
        "export_result": export_res,
        "downloaded_to": downloaded_to,
    }


def bundle_import(
    client: Any,
    *,
    project_key: str,
    archive: Path | None = None,
    bundle_id: str | None = None,
    preload: bool = False,
    execute: bool = False,
    plan_out: Path | None = None,
) -> dict[str, Any]:
    """Dry-run, plan, or execute bundle import/preload onto an AUTOMATION node."""
    node_type = get_node_type(client)
    if node_type != "AUTOMATION":
        raise DkuToolError(
            f"bundle-import targets an AUTOMATION node, but connected instance is '{node_type}'.",
            exit_code=3,
        )
    if archive is None and not (bundle_id and preload):
        raise DkuToolError(
            "bundle-import requires --bundle-zip/--archive <path> (or --bundle-id <id> together with --preload).",
            exit_code=2,
        )

    offline_summary: dict[str, Any] | None = None
    if archive is not None:
        offline_summary = bundle_inspect(archive)

    project = client.get_project(project_key)
    existing, warn = safe_call(project.list_imported_bundles, "project.list_imported_bundles", default={})
    snap_hash = canonical_sha256(existing or {})

    if plan_out is not None:
        plan = {
            "plan_version": 1,
            "tier": "T2",
            "project_key": project_key,
            "op": "bundle-import",
            "target": bundle_id or (archive.name if archive else project_key),
            "snapshot_hash": snap_hash,
            "node_type": node_type,
            "patch": {
                "archive": str(archive) if archive else None,
                "bundle_id": bundle_id,
                "preload": preload,
            },
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        _write_plan_file(plan_out, plan)

    if not execute:
        return {
            "dry_run": True,
            "executed": False,
            "tier": "T2",
            "projectKey": project_key,
            "node_type": node_type,
            "archive": str(archive) if archive else None,
            "bundleId": bundle_id or (offline_summary or {}).get("bundleId"),
            "preload": preload,
            "offline_inspection": offline_summary,
            "plan_file": str(plan_out) if plan_out else None,
            "warnings": [warn] if warn else [],
        }

    import_res: Any = None
    resolved_id = bundle_id or (offline_summary or {}).get("bundleId")
    if archive is not None:
        with open(archive, "rb") as fp:
            import_res = project.import_bundle_from_stream(fp)
        if isinstance(import_res, dict) and import_res.get("bundleId"):
            resolved_id = str(import_res["bundleId"])

    preload_res: Any = None
    if preload and resolved_id:
        preload_res = project.preload_bundle(resolved_id)

    return {
        "dry_run": False,
        "executed": True,
        "projectKey": project_key,
        "bundleId": resolved_id,
        "import_result": import_res,
        "preload_result": preload_res,
    }


def bundle_activate(
    client: Any,
    *,
    project_key: str,
    bundle_id: str,
    execute: bool = False,
    confirm: str | None = None,
    plan_out: Path | None = None,
) -> dict[str, Any]:
    """Dry-run, plan, or execute Tier-3 bundle activation on an AUTOMATION node."""
    node_type = get_node_type(client)
    if node_type != "AUTOMATION":
        raise DkuToolError(
            f"bundle-activate requires an AUTOMATION node, but connected instance is '{node_type}'.",
            exit_code=3,
        )

    project = client.get_project(project_key)
    imported, warn = safe_call(project.list_imported_bundles, "project.list_imported_bundles", default={})
    snap_hash = canonical_sha256(imported or {})
    imported_ids = [b.get("bundleId") for b in ((imported or {}).get("bundles") or []) if isinstance(b, dict)]

    if plan_out is not None:
        plan = {
            "plan_version": 1,
            "tier": "T3",
            "project_key": project_key,
            "op": "bundle-activate",
            "target": bundle_id,
            "snapshot_hash": snap_hash,
            "node_type": node_type,
            "patch": {"bundle_id": bundle_id},
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        _write_plan_file(plan_out, plan)

    if not execute:
        return {
            "dry_run": True,
            "executed": False,
            "tier": "T3",
            "projectKey": project_key,
            "node_type": node_type,
            "bundleId": bundle_id,
            "is_imported": bundle_id in imported_ids,
            "imported_bundles": imported_ids,
            "plan_file": str(plan_out) if plan_out else None,
            "warnings": [warn] if warn else [],
        }

    expected_confirm = f"{project_key}:{bundle_id}"
    if confirm != expected_confirm:
        raise DkuToolError(
            f"bundle-activate --execute requires --confirm {expected_confirm}",
            exit_code=3,
        )

    res = project.activate_bundle(bundle_id)
    return {
        "dry_run": False,
        "executed": True,
        "tier": "T3",
        "projectKey": project_key,
        "bundleId": bundle_id,
        "activation_result": res,
    }


def _inspect_deployer_deployment(dep: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    warnings: list[dict[str, Any]] = []
    dep_id = getattr(dep, "id", None)
    status_obj, st_warn = safe_call(dep.get_status, f"deployment({dep_id}).get_status")
    if st_warn:
        warnings.append(st_warn)
    health = None
    health_msgs = None
    light = None
    service_urls = None
    if status_obj is not None:
        health, hw = safe_call(status_obj.get_health, f"deployment({dep_id}).get_health")
        health_msgs, hmw = safe_call(status_obj.get_health_messages, f"deployment({dep_id}).get_health_messages")
        light, lw = safe_call(status_obj.get_light, f"deployment({dep_id}).get_light")
        if hasattr(status_obj, "get_service_urls"):
            service_urls, suw = safe_call(status_obj.get_service_urls, f"deployment({dep_id}).get_service_urls")
            if suw:
                warnings.append(suw)
        for w in (hw, hmw, lw):
            if w:
                warnings.append(w)

    settings_raw, sw = safe_call(lambda: dep.get_settings().get_raw(), f"deployment({dep_id}).get_settings")
    if sw:
        warnings.append(sw)

    out_item: dict[str, Any] = {
        "id": dep_id,
        "health": health,
        "health_messages": health_msgs,
        "light_status": light,
        "settings": settings_raw,
    }
    if service_urls is not None:
        out_item["service_urls"] = service_urls
    return out_item, warnings


def deployer_status(
    client: Any,
    *,
    kind: str = "all",
    project_key: str | None = None,
    deployment_id: str | None = None,
    infra_id: str | None = None,
) -> dict[str, Any]:
    """Inspect Project Deployer and/or API Deployer deployments, published bundles, and infras."""
    node_type = get_node_type(client)
    warnings: list[dict[str, Any]] = []
    out: dict[str, Any] = {"node_type": node_type, "kind": kind}

    if kind in ("project", "all"):
        pd = client.get_projectdeployer()
        proj_section: dict[str, Any] = {"deployments": [], "projects": [], "infras": []}

        if deployment_id:
            dep_obj, dw = safe_call(lambda: pd.get_deployment(deployment_id), f"projectdeployer.get_deployment({deployment_id})")
            if dw:
                warnings.append(dw)
            elif dep_obj is not None:
                dinfo, dw_list = _inspect_deployer_deployment(dep_obj)
                proj_section["deployments"].append(dinfo)
                warnings.extend(dw_list)
        else:
            deps, dw = safe_call(lambda: pd.list_deployments(as_objects=True), "projectdeployer.list_deployments", default=[])
            if dw:
                warnings.append(dw)
            for dep in deps or []:
                dinfo, dw_list = _inspect_deployer_deployment(dep)
                settings = dinfo.get("settings") or {}
                if project_key and settings.get("publishedProjectKey") != project_key:
                    continue
                if infra_id and settings.get("infraId") != infra_id:
                    continue
                proj_section["deployments"].append(dinfo)
                warnings.extend(dw_list)

        # Published projects: remember DSSProjectDeployerProject uses get_status().get_bundles(), NOT list_bundles()!
        if project_key:
            p_obj, pw = safe_call(lambda: pd.get_project(project_key), f"projectdeployer.get_project({project_key})")
            if pw:
                warnings.append(pw)
            elif p_obj is not None:
                bundles, bw = safe_call(lambda: p_obj.get_status().get_bundles(), f"deployer_project({project_key}).get_status().get_bundles", default=[])
                if bw:
                    warnings.append(bw)
                proj_section["projects"].append({"id": getattr(p_obj, "id", project_key), "bundles": bundles})
        else:
            p_list, pw = safe_call(lambda: pd.list_projects(as_objects=True), "projectdeployer.list_projects", default=[])
            if pw:
                warnings.append(pw)
            for p_obj in p_list or []:
                pid = getattr(p_obj, "id", None)
                bundles, bw = safe_call(lambda: p_obj.get_status().get_bundles(), f"deployer_project({pid}).get_status().get_bundles", default=[])
                if bw:
                    warnings.append(bw)
                proj_section["projects"].append({"id": pid, "bundles": bundles})

        infras, iw = safe_call(lambda: pd.list_infras(as_objects=False), "projectdeployer.list_infras", default=[])
        if iw:
            warnings.append(iw)
        else:
            proj_section["infras"] = [
                inf for inf in (infras or [])
                if not infra_id or (isinstance(inf, dict) and inf.get("id") == infra_id)
            ]
        out["project_deployer"] = proj_section

    if kind in ("api", "all"):
        ad = client.get_apideployer()
        api_section: dict[str, Any] = {"deployments": [], "services": [], "infras": []}
        if deployment_id:
            dep_obj, dw = safe_call(lambda: ad.get_deployment(deployment_id), f"apideployer.get_deployment({deployment_id})")
            if dw:
                warnings.append(dw)
            elif dep_obj is not None:
                dinfo, dw_list = _inspect_deployer_deployment(dep_obj)
                api_section["deployments"].append(dinfo)
                warnings.extend(dw_list)
        else:
            deps, dw = safe_call(lambda: ad.list_deployments(as_objects=True), "apideployer.list_deployments", default=[])
            if dw:
                warnings.append(dw)
            for dep in deps or []:
                dinfo, dw_list = _inspect_deployer_deployment(dep)
                settings = dinfo.get("settings") or {}
                if infra_id and settings.get("infraId") != infra_id:
                    continue
                api_section["deployments"].append(dinfo)
                warnings.extend(dw_list)

        svcs, sw = safe_call(lambda: ad.list_services(as_objects=True), "apideployer.list_services", default=[])
        if sw:
            warnings.append(sw)
        for svc in svcs or []:
            sid = getattr(svc, "id", None)
            versions, vw = safe_call(lambda s=svc: s.get_status().get_versions(), f"api_service({sid}).get_versions", default=[])
            if vw:
                warnings.append(vw)
            api_section["services"].append({"id": sid, "versions": versions})

        infras, iw = safe_call(lambda: ad.list_infras(as_objects=False), "apideployer.list_infras", default=[])
        if iw:
            warnings.append(iw)
        else:
            api_section["infras"] = infras or []
        out["api_deployer"] = api_section

    out["warnings"] = warnings
    return out


def deployer_update(
    client: Any,
    *,
    deployment_id: str,
    bundle_id: str | None = None,
    kind: str = "project",
    execute: bool = False,
    confirm: str | None = None,
    plan_out: Path | None = None,
) -> dict[str, Any]:
    """Dry-run, plan, or execute a Tier-3 Project or API Deployer deployment update."""
    node_type = get_node_type(client)
    if node_type == "AUTOMATION":
        raise DkuToolError(
            "deployer-update cannot run against an AUTOMATION node; target a DEPLOYER or integrated DESIGN node.",
            exit_code=3,
        )

    node_warnings: list[dict[str, Any]] = []
    if node_type != "DEPLOYER":
        node_warnings.append(
            {
                "status": "node_type_warning",
                "node_type": node_type,
                "message": f"Connected node_type is '{node_type}' rather than dedicated 'DEPLOYER'; proceeding with integrated deployer.",
            }
        )

    deployer = client.get_projectdeployer() if kind == "project" else client.get_apideployer()
    dep = deployer.get_deployment(deployment_id)
    settings = dep.get_settings()
    settings_raw = settings.get_raw() if hasattr(settings, "get_raw") else {}
    snap_hash = canonical_sha256(settings_raw)

    if plan_out is not None:
        plan = {
            "plan_version": 1,
            "tier": "T3",
            "project_key": settings_raw.get("publishedProjectKey") or deployment_id,
            "op": "deployer-update",
            "target": deployment_id,
            "snapshot_hash": snap_hash,
            "node_type": node_type,
            "patch": {"kind": kind, "bundle_id": bundle_id},
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        _write_plan_file(plan_out, plan)

    if not execute:
        dinfo, warnings = _inspect_deployer_deployment(dep)
        return {
            "dry_run": True,
            "executed": False,
            "tier": "T3",
            "node_type": node_type,
            "kind": kind,
            "deployment": deployment_id,
            "target_bundle_id": bundle_id,
            "current_state": dinfo,
            "plan_file": str(plan_out) if plan_out else None,
            "warnings": node_warnings + warnings,
        }

    if confirm != deployment_id:
        raise DkuToolError(
            f"deployer-update --execute requires --confirm {deployment_id}",
            exit_code=3,
        )

    if bundle_id is not None:
        if kind == "project":
            settings.bundle_id = bundle_id
        elif hasattr(settings, "set_single_version"):
            settings.set_single_version(bundle_id)
        else:
            settings_raw["version"] = bundle_id
        settings.save()

    future = dep.start_update()
    res = future.wait_for_result() if hasattr(future, "wait_for_result") else future

    post_info, post_warnings = _inspect_deployer_deployment(dep)
    return {
        "dry_run": False,
        "executed": True,
        "tier": "T3",
        "node_type": node_type,
        "kind": kind,
        "deployment": deployment_id,
        "bundle_id": bundle_id,
        "update_result": res,
        "post_update_health": post_info.get("health"),
        "post_update_health_messages": post_info.get("health_messages"),
        "warnings": node_warnings + post_warnings,
    }


def apply_deployer_plan(client: Any, *, plan_path: Path, confirm: str | None = None) -> dict[str, Any]:
    """Apply a P2 deployer/bundle plan generated via --plan-out with snapshot lock verification."""
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    op = str(plan["op"])
    patch = plan.get("patch") or {}
    project_key = str(plan["project_key"])
    target = str(plan["target"])
    expected_hash = plan.get("snapshot_hash")

    if op == "bundle-export":
        if expected_hash:
            existing, _ = safe_call(client.get_project(project_key).list_exported_bundles, "list_exported_bundles", default={})
            if canonical_sha256(existing or {}) != expected_hash:
                raise DkuToolError("Snapshot hash mismatch for bundle-export plan; regenerate plan.", exit_code=3)
        out_zip = Path(patch["out_zip"]) if patch.get("out_zip") else None
        return bundle_export(client, project_key=project_key, bundle_id=target, out_zip=out_zip, execute=True)
    if op == "bundle-import":
        if expected_hash:
            existing, _ = safe_call(client.get_project(project_key).list_imported_bundles, "list_imported_bundles", default={})
            if canonical_sha256(existing or {}) != expected_hash:
                raise DkuToolError("Snapshot hash mismatch for bundle-import plan; regenerate plan.", exit_code=3)
        archive = Path(patch["archive"]) if patch.get("archive") else None
        return bundle_import(
            client,
            project_key=project_key,
            archive=archive,
            bundle_id=patch.get("bundle_id"),
            preload=bool(patch.get("preload", False)),
            execute=True,
        )
    if op == "bundle-activate":
        if expected_hash:
            existing, _ = safe_call(client.get_project(project_key).list_imported_bundles, "list_imported_bundles", default={})
            if canonical_sha256(existing or {}) != expected_hash:
                raise DkuToolError("Snapshot hash mismatch for bundle-activate plan; regenerate plan.", exit_code=3)
        return bundle_activate(client, project_key=project_key, bundle_id=target, execute=True, confirm=confirm)
    if op == "deployer-update":
        kind = str(patch.get("kind", "project"))
        if expected_hash:
            deployer = client.get_projectdeployer() if kind == "project" else client.get_apideployer()
            s_raw = deployer.get_deployment(target).get_settings().get_raw()
            if canonical_sha256(s_raw) != expected_hash:
                raise DkuToolError("Snapshot hash mismatch for deployer-update plan; regenerate plan.", exit_code=3)
        return deployer_update(
            client,
            deployment_id=target,
            bundle_id=patch.get("bundle_id"),
            kind=kind,
            execute=True,
            confirm=confirm,
        )
    raise DkuToolError(f"Unsupported deployer plan op '{op}'.", exit_code=2)
