"""P1 hash-locked mutation planning (diff-plan), safe execution (apply-plan), and run-job."""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dku_tool.client import DkuToolError, get_node_type, safe_call
from dku_tool.invariants import (
    build_dataset_structural_context,
    evaluate_invariants,
    load_kb_context,
    match_team_trees,
)
from dku_tool.introspect import (
    build_contextual_checks,
    canonical_sha256,
    detect_live_signals,
    extract_raw_settings,
    lineage,
    serialize_scenario_run,
)

T1_OPS = frozenset({"patch-metadata", "patch-recipe-docs", "patch-wiki"})
T2_OPS = frozenset(
    {
        "set-sql-payload",
        "set-recipe-code",
        "autodetect-schema",
        "propagate-schema",
        "patch-schema",
        "set-virtualizable",
        "patch-settings",
        "update-variables",
    }
)
T3_OPS = frozenset({"delete-dataset", "delete-recipe", "clear-dataset"})
ALL_OPS = T1_OPS | T2_OPS | T3_OPS


def _parse_set_value(raw: str) -> Any:
    low = raw.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "none"):
        return None
    if raw.startswith("{") or raw.startswith("[") or raw.startswith('"'):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            pass
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        pass
    return raw


def parse_patch_inputs(
    *,
    patch_file: Path | None = None,
    set_items: list[str] | None = None,
) -> dict[str, Any]:
    """Load patch dict from --patch-file JSON and/or --set key=value overrides."""
    patch: dict[str, Any] = {}
    if patch_file is not None:
        if not patch_file.exists():
            raise DkuToolError(f"Patch file not found: {patch_file}", exit_code=2)
        try:
            loaded = json.loads(patch_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise DkuToolError(f"Invalid JSON in patch file {patch_file}: {exc}", exit_code=2) from exc
        if not isinstance(loaded, dict):
            raise DkuToolError("Patch file JSON must be an object.", exit_code=2)
        patch.update(loaded)

    for item in set_items or []:
        if "=" not in item:
            raise DkuToolError(f"Invalid --set expression '{item}'; expected KEY=VALUE.", exit_code=2)
        k, v = item.split("=", 1)
        patch[k.strip()] = _parse_set_value(v.strip())
    return patch


def _set_nested_path(root: dict[str, Any], dotted_key: str, value: Any) -> None:
    parts = [p for p in dotted_key.split(".") if p]
    if not parts:
        raise DkuToolError(f"Invalid empty settings path: {dotted_key!r}", exit_code=2)
    cur = root
    for part in parts[:-1]:
        nxt = cur.get(part)
        if nxt is None:
            nxt = {}
            cur[part] = nxt
        elif not isinstance(nxt, dict):
            raise DkuToolError(
                f"Cannot traverse non-dict key '{part}' in dotted path '{dotted_key}'.",
                exit_code=2,
            )
        cur = nxt
    cur[parts[-1]] = value


def _get_nested_path(root: dict[str, Any], dotted_key: str) -> Any:
    cur: Any = root
    for part in dotted_key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _resolve_target_kind_and_snapshot(
    client: Any,
    *,
    project: Any,
    project_key: str,
    op: str,
    target: str,
    patch: dict[str, Any],
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Fetch live object state for hashing and structural invariant context."""
    node_type = get_node_type(client)

    if op in ("patch-recipe-docs", "set-sql-payload", "set-recipe-code", "delete-recipe"):
        rec = project.get_recipe(target)
        settings = rec.get_settings()
        raw = extract_raw_settings(settings, "recipe")
        rdef = raw.get("recipe") if isinstance(raw.get("recipe"), dict) else raw
        ctx = {
            "project_key": project_key,
            "recipe_name": target,
            "recipe_type": getattr(settings, "type", None) or rdef.get("type"),
            "node_type": node_type,
        }
        return "recipe", raw, ctx

    if op in ("autodetect-schema", "set-virtualizable", "delete-dataset", "clear-dataset"):
        ds = project.get_dataset(target)
        settings = ds.get_settings()
        raw = extract_raw_settings(settings, "dataset")
        zone, _ = safe_call(ds.get_zone, "dataset.get_zone")
        zname = getattr(zone, "name", None) if zone is not None else None
        zid = getattr(zone, "id", None) if zone is not None else None
        ctx = build_dataset_structural_context(
            project_key=project_key,
            dataset_name=target,
            ds_raw=raw,
            zone_name=zname,
            zone_id=zid,
            node_type=node_type,
        )
        return "dataset", raw, ctx

    if op == "patch-schema":
        ds = project.get_dataset(target)
        settings = ds.get_settings()
        raw = extract_raw_settings(settings, "dataset")
        schema, _ = safe_call(ds.get_schema, "dataset.get_schema", default={"columns": getattr(settings, "schema_columns", [])})
        zone, _ = safe_call(ds.get_zone, "dataset.get_zone")
        snap = {"settings": raw, "schema": schema or {"columns": []}}
        ctx = build_dataset_structural_context(
            project_key=project_key,
            dataset_name=target,
            ds_raw=raw,
            zone_name=getattr(zone, "name", None) if zone is not None else None,
            zone_id=getattr(zone, "id", None) if zone is not None else None,
            node_type=node_type,
        )
        return "dataset", snap, ctx

    if op == "propagate-schema":
        scope = str(patch.get("scope", "")).lower()
        if scope == "recipe":
            rec = project.get_recipe(target)
            raw = extract_raw_settings(rec.get_settings(), "recipe")
            return "recipe", raw, {"project_key": project_key, "recipe_name": target, "node_type": node_type}
        ds = project.get_dataset(target)
        raw = extract_raw_settings(ds.get_settings(), "dataset")
        zone, _ = safe_call(ds.get_zone, "dataset.get_zone")
        ctx = build_dataset_structural_context(
            project_key=project_key,
            dataset_name=target,
            ds_raw=raw,
            zone_name=getattr(zone, "name", None) if zone is not None else None,
            zone_id=getattr(zone, "id", None) if zone is not None else None,
            node_type=node_type,
        )
        return "dataset", raw, ctx

    if op == "patch-metadata":
        target_type = str(patch.get("target_type", "")).lower()
        if not target_type:
            target_type = "project" if target == project_key else "dataset"
        if target_type == "project":
            meta = project.get_metadata()
            return "project", meta, {"project_key": project_key, "node_type": node_type}
        ds = project.get_dataset(target)
        meta = ds.get_metadata()
        raw = extract_raw_settings(ds.get_settings(), "dataset")
        zone, _ = safe_call(ds.get_zone, "dataset.get_zone")
        snap = {"metadata": meta, "shortDesc": raw.get("shortDesc")}
        ctx = build_dataset_structural_context(
            project_key=project_key,
            dataset_name=target,
            ds_raw=raw,
            zone_name=getattr(zone, "name", None) if zone is not None else None,
            zone_id=getattr(zone, "id", None) if zone is not None else None,
            node_type=node_type,
        )
        return "dataset", snap, ctx

    if op == "patch-wiki":
        wiki = project.get_wiki()
        try:
            art = wiki.get_article(target)
            data = art.get_data()
            snap = {
                "exists": True,
                "name": data.get_name() if hasattr(data, "get_name") else target,
                "body": data.get_body() if hasattr(data, "get_body") else "",
                "metadata": data.get_metadata() if hasattr(data, "get_metadata") else {},
            }
        except Exception:
            snap = {"exists": False, "name": target, "body": "", "metadata": {}}
        return "wiki", snap, {"project_key": project_key, "node_type": node_type}

    if op == "update-variables":
        variables = project.get_variables()
        return "variables", variables, {"project_key": project_key, "node_type": node_type}

    if op == "patch-settings":
        target_type = str(patch.get("target_type", "dataset")).lower()
        if target_type == "recipe":
            raw = extract_raw_settings(project.get_recipe(target).get_settings(), "recipe")
            return "recipe", raw, {"project_key": project_key, "recipe_name": target, "node_type": node_type}
        if target_type == "project":
            raw = extract_raw_settings(project.get_settings(), "project")
            return "project", raw, {"project_key": project_key, "node_type": node_type}
        ds = project.get_dataset(target)
        raw = extract_raw_settings(ds.get_settings(), "dataset")
        zone, _ = safe_call(ds.get_zone, "dataset.get_zone")
        ctx = build_dataset_structural_context(
            project_key=project_key,
            dataset_name=target,
            ds_raw=raw,
            zone_name=getattr(zone, "name", None) if zone is not None else None,
            zone_id=getattr(zone, "id", None) if zone is not None else None,
            node_type=node_type,
        )
        return "dataset", raw, ctx

    raise DkuToolError(f"Unsupported diff-plan op '{op}'. Supported: {sorted(ALL_OPS)}", exit_code=2)


def _invariant_operation_name(op: str, patch: dict[str, Any], allow_drop_and_recreate: bool) -> str:
    if op == "propagate-schema" and allow_drop_and_recreate:
        return "schema_propagation_drop_and_recreate"
    if op == "autodetect-schema":
        return "autodetect_schema"
    if op == "set-virtualizable":
        v = bool(patch.get("virtualizable"))
        return "set_virtualizable_true" if v else "set_virtualizable_false"
    return op


def _check_node_eligibility(
    op: str,
    node_type: str,
    patch: dict[str, Any],
    *,
    kb_bundle: dict[str, Any] | None = None,
) -> None:
    allowed_raw = ((kb_bundle or {}).get("global_invariants") or {}).get("allowed_write_node_types") or ["DESIGN"]
    allowed = [str(x).upper() for x in allowed_raw]
    norm_node = str(node_type).upper()

    if op == "update-variables" and str(patch.get("type", "local")).lower() == "local":
        local_allowed = list(dict.fromkeys([*allowed, "AUTOMATION"]))
        if norm_node not in local_allowed:
            raise DkuToolError(
                f"Local variable updates require node_type in {local_allowed}, got '{node_type}'.",
                exit_code=3,
            )
        return
    if norm_node not in allowed:
        raise DkuToolError(
            f"Operation '{op}' is only permitted on node_type in {allowed}, but connected instance is '{node_type}'.",
            exit_code=3,
        )


def _normalize_patch_schema_items(patch: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    add_missing = bool(patch.get("add_missing", False))
    raw_items: list[dict[str, Any]]
    if "columns" in patch:
        cols_val = patch.get("columns")
        if not isinstance(cols_val, list) or not cols_val:
            raise DkuToolError("patch-schema 'columns' must be a non-empty list of column specs.", exit_code=2)
        raw_items = [c for c in cols_val if isinstance(c, dict)]
        if len(raw_items) != len(cols_val):
            raise DkuToolError("Each entry in patch-schema 'columns' must be a JSON object.", exit_code=2)
    elif "column" in patch or "name" in patch:
        raw_items = [patch]
    else:
        raise DkuToolError(
            "patch-schema requires --set column=<NAME> (or --patch-file with 'column' or 'columns').",
            exit_code=2,
        )

    normalized: list[dict[str, Any]] = []
    allowed_fields = ("type", "maxLength", "comment", "meaning")
    for item in raw_items:
        col_name = str(item.get("name") or item.get("column") or "").strip()
        if not col_name:
            raise DkuToolError("patch-schema column spec is missing 'name'/'column'.", exit_code=2)
        updates: dict[str, Any] = {}
        for field in allowed_fields:
            if field in item:
                val = item[field]
                if field == "maxLength":
                    if isinstance(val, bool):
                        raise DkuToolError("patch-schema 'maxLength' must be an integer >= -1.", exit_code=2)
                    try:
                        int_val = int(val)
                    except (TypeError, ValueError) as exc:
                        raise DkuToolError(
                            f"patch-schema 'maxLength' must be an integer >= -1, got {val!r}.",
                            exit_code=2,
                        ) from exc
                    if int_val < -1:
                        raise DkuToolError(
                            f"patch-schema 'maxLength' must be >= -1, got {int_val}.",
                            exit_code=2,
                        )
                    val = int_val
                updates[field] = val
        if not updates:
            raise DkuToolError(
                f"patch-schema for column '{col_name}' must specify at least one of {allowed_fields}.",
                exit_code=2,
            )
        normalized.append({"name": col_name, "updates": updates})

    return normalized, add_missing


def _schema_ddl_warnings(ds_raw: dict[str, Any]) -> list[str]:
    managed = bool(ds_raw.get("managed", False))
    tcm = (ds_raw.get("params") or {}).get("tableCreationMode")
    if managed and tcm == "manual":
        return [
            "Dataset uses Manual Creation DDL (tableCreationMode='manual'). Updating Dataiku schema does NOT rewrite custom DDL in params or alter existing DB tables; also update custom DDL via patch-settings and run ALTER TABLE on DB if table already exists."
        ]
    if managed:
        return [
            "Updating Dataiku schema metadata (e.g. maxLength/type) does NOT automatically run ALTER TABLE on an existing physical SQL table; existing tables need DB ALTER TABLE or an explicit Tier-3 rebuild."
        ]
    return [
        "External dataset (managed=False): physical column length and type are managed in the external database outside DSS."
    ]


def _compute_diff_summary(
    op: str,
    target_type: str,
    snapshot: dict[str, Any],
    patch: dict[str, Any],
    allow_drop_and_recreate: bool,
) -> dict[str, Any]:
    if op == "set-virtualizable":
        if "virtualizable" not in patch:
            raise DkuToolError("set-virtualizable requires --set virtualizable=true|false or patch JSON.", exit_code=2)
        before = (snapshot.get("flowOptions") or {}).get("virtualizable")
        after = bool(patch["virtualizable"])
        return {"field": "flowOptions.virtualizable", "before": before, "after": after}

    if op == "set-sql-payload":
        new_sql = patch.get("payload") if "payload" in patch else patch.get("sql")
        if new_sql is None:
            raise DkuToolError("set-sql-payload requires 'payload' or 'sql' in patch.", exit_code=2)
        rdef = snapshot.get("recipe") if isinstance(snapshot.get("recipe"), dict) else snapshot
        if rdef.get("type") != "sql_query":
            raise DkuToolError(
                f"set-sql-payload is for 'sql_query' recipes only; target recipe type is '{rdef.get('type')}'. "
                "Use set-recipe-code for sql_script/python recipes.",
                exit_code=3,
            )
        return {"field": "payload", "before": snapshot.get("payload"), "after": str(new_sql)}

    if op == "set-recipe-code":
        new_code = patch.get("code") if "code" in patch else patch.get("sql")
        if new_code is None:
            raise DkuToolError("set-recipe-code requires 'code' or 'sql' in patch.", exit_code=2)
        rdef = snapshot.get("recipe") if isinstance(snapshot.get("recipe"), dict) else snapshot
        if rdef.get("type") == "sql_query":
            raise DkuToolError(
                "Target recipe is 'sql_query' (no .get_code()/.set_code()); use set-sql-payload instead.",
                exit_code=3,
            )
        return {"field": "code", "before": snapshot.get("payload"), "after": str(new_code)}

    if op == "patch-recipe-docs":
        rdef = snapshot.get("recipe") if isinstance(snapshot.get("recipe"), dict) else snapshot
        changes: dict[str, Any] = {}
        for key in ("shortDesc", "description", "tags", "custom_kv"):
            if key in patch:
                changes[key] = {"before": rdef.get(key), "after": patch[key]}
        return {"fields": changes}

    if op == "patch-metadata":
        meta = snapshot.get("metadata") if target_type == "dataset" and "metadata" in snapshot else snapshot
        changes = {}
        for key in ("shortDesc", "description", "label", "tags", "custom_kv"):
            if key in patch:
                before = (
                    snapshot.get("shortDesc")
                    if key == "shortDesc" and target_type == "dataset"
                    else ((meta.get("custom") or {}).get("kv") if key == "custom_kv" else meta.get(key))
                )
                changes[key] = {"before": before, "after": patch[key]}
        return {"fields": changes}

    if op == "patch-wiki":
        return {
            "exists": snapshot.get("exists", False),
            "before_len": len(snapshot.get("body") or ""),
            "after_len": len(str(patch.get("body", ""))),
        }

    if op == "autodetect-schema":
        cols = (snapshot.get("schema") or {}).get("columns") or []
        return {
            "managed": bool(snapshot.get("managed", False)),
            "existing_column_count": len(cols),
            "will_clear_non_empty_schema": len(cols) > 0,
            "infer_storage_types": bool(patch.get("infer_storage_types", False)),
        }

    if op == "propagate-schema":
        return {
            "drop_and_recreate": bool(allow_drop_and_recreate),
            "auto_rebuild": bool(patch.get("auto_rebuild", False)),
        }

    if op == "patch-schema":
        items, add_missing = _normalize_patch_schema_items(patch)
        schema_dict = snapshot.get("schema") or {}
        existing_cols = schema_dict.get("columns") or []
        col_map = {
            c.get("name"): c
            for c in existing_cols
            if isinstance(c, dict) and c.get("name")
        }
        col_diffs: list[dict[str, Any]] = []
        for entry in items:
            cname = entry["name"]
            updates = entry["updates"]
            if cname not in col_map:
                if not add_missing:
                    raise DkuToolError(
                        f"Column '{cname}' not found in dataset schema (pass add_missing=true to append).",
                        exit_code=2,
                    )
                col_diffs.append({"column": cname, "action": "add", "after": updates})
            else:
                existing = col_map[cname]
                field_changes = {
                    k: {"before": existing.get(k), "after": v}
                    for k, v in updates.items()
                }
                col_diffs.append({"column": cname, "action": "update", "changes": field_changes})
        return {
            "userModified": True,
            "columns": col_diffs,
            "schema_warnings": _schema_ddl_warnings(snapshot.get("settings") or {}),
        }

    if op == "update-variables":
        vtype = str(patch.get("type", "local"))
        if vtype not in ("standard", "local"):
            raise DkuToolError("update-variables 'type' must be 'standard' or 'local'.", exit_code=2)
        new_vars = patch.get("variables")
        if not isinstance(new_vars, dict):
            raise DkuToolError("update-variables requires a 'variables' dict in patch.", exit_code=2)
        existing = (snapshot.get(vtype) or {}) if isinstance(snapshot, dict) else {}
        return {
            "type": vtype,
            "updates": {k: {"before": existing.get(k), "after": v} for k, v in new_vars.items()},
        }

    if op == "patch-settings":
        updates = patch.get("updates") if isinstance(patch.get("updates"), dict) else {
            k: v for k, v in patch.items() if k != "target_type"
        }
        return {
            "updates": {k: {"before": _get_nested_path(snapshot, k), "after": v} for k, v in updates.items()}
        }

    if op in T3_OPS:
        return {"destructive_op": op, "drop_data": bool(patch.get("drop_data", False))}

    return {}


def diff_plan(
    client: Any,
    *,
    project_key: str,
    op: str,
    target: str,
    patch: dict[str, Any] | None = None,
    out_path: Path | None = None,
    allow_drop_and_recreate: bool = False,
    allow_destructive: bool = False,
    kb_root: Path | None = None,
) -> dict[str, Any]:
    """Create a snapshot-locked, invariant-checked mutation plan without writing to DSS."""
    if op not in ALL_OPS:
        raise DkuToolError(f"Unsupported diff-plan op '{op}'. Supported: {sorted(ALL_OPS)}", exit_code=2)

    patch_data = dict(patch or {})
    node_type = get_node_type(client)
    kb = load_kb_context(kb_root, project_key)
    _check_node_eligibility(op, node_type, patch_data, kb_bundle=kb)

    is_t3 = (op in T3_OPS) or (op == "propagate-schema" and allow_drop_and_recreate)
    if op in T3_OPS and not allow_destructive:
        raise DkuToolError(
            f"Operation '{op}' is Tier 3 destructive and requires --allow-destructive when generating diff-plan.",
            exit_code=3,
        )

    tier = "T3" if is_t3 else ("T1" if op in T1_OPS else "T2")
    project = client.get_project(project_key)

    target_type, snapshot, ctx = _resolve_target_kind_and_snapshot(
        client,
        project=project,
        project_key=project_key,
        op=op,
        target=target,
        patch=patch_data,
    )

    inv_op = _invariant_operation_name(op, patch_data, allow_drop_and_recreate)
    inv_result = evaluate_invariants(ctx, operation=inv_op, kb_bundle=kb, require_design_node=False)

    # Extra check: if propagate-schema, inspect output/downstream datasets for manual-DDL invariants!
    schema_preview: Any = None
    output_datasets_checked: list[dict[str, Any]] = []
    downstream_manual_ddl: list[str] = []
    if op == "propagate-schema" and target_type == "recipe":
        rec = project.get_recipe(target)
        updates, uw = safe_call(rec.compute_schema_updates, "recipe.compute_schema_updates")
        if not uw and updates is not None:
            schema_preview = {
                "any_action_required": bool(updates.any_action_required()) if hasattr(updates, "any_action_required") else None,
                "default_drop_and_recreate": getattr(updates, "drop_and_recreate", True),
                "enforced_drop_and_recreate": bool(allow_drop_and_recreate),
                "data": getattr(updates, "data", None),
            }
        # Evaluate output dataset invariants too
        outs = rec.get_settings().get_recipe_outputs() if hasattr(rec.get_settings(), "get_recipe_outputs") else {}
        for role_info in (outs or {}).values():
            for item in (role_info.get("items") or []) if isinstance(role_info, dict) else []:
                out_ref = item.get("ref")
                if out_ref:
                    out_raw, ow = safe_call(
                        lambda r=out_ref: extract_raw_settings(project.get_dataset(r).get_settings(), "dataset"),
                        f"dataset({out_ref}).get_settings",
                    )
                    if not ow and out_raw:
                        if out_raw.get("managed") and (out_raw.get("params") or {}).get("tableCreationMode") == "manual":
                            downstream_manual_ddl.append(out_ref)
                        out_ctx = build_dataset_structural_context(
                            project_key=project_key,
                            dataset_name=out_ref,
                            ds_raw=out_raw,
                            node_type=node_type,
                        )
                        out_inv = evaluate_invariants(out_ctx, operation=inv_op, kb_bundle=kb)
                        output_datasets_checked.append({"dataset": out_ref, "invariants": out_inv})
                        if not out_inv["allowed"]:
                            inv_result["allowed"] = False
                            inv_result["violations"].extend(out_inv["violations"])
    elif op == "propagate-schema" and target_type == "dataset":
        lin_all, lwarn = safe_call(
            lambda: lineage(client, project_key=project_key, obj_name=target, depth=10, include_usages=False),
            "lineage(propagate-schema)",
        )
        if not lwarn and lin_all is not None:
            for item in lin_all.get("downstream") or []:
                item_type = str(item.get("type", "")).upper()
                if "DATASET" not in item_type:
                    continue
                ds_ref = item.get("ref")
                if not ds_ref:
                    continue
                ds_raw, dsw = safe_call(
                    lambda r=ds_ref: extract_raw_settings(project.get_dataset(r).get_settings(), "dataset"),
                    f"dataset({ds_ref}).get_settings",
                )
                if not dsw and ds_raw:
                    if ds_raw.get("managed") and (ds_raw.get("params") or {}).get("tableCreationMode") == "manual":
                        downstream_manual_ddl.append(str(ds_ref))
                    ds_ctx = build_dataset_structural_context(
                        project_key=project_key,
                        dataset_name=str(ds_ref),
                        ds_raw=ds_raw,
                        node_type=node_type,
                    )
                    ds_inv = evaluate_invariants(ds_ctx, operation=inv_op, kb_bundle=kb)
                    output_datasets_checked.append({"dataset": ds_ref, "invariants": ds_inv})
                    if not ds_inv["allowed"]:
                        inv_result["allowed"] = False
                        inv_result["violations"].extend(ds_inv["violations"])

    if not inv_result["allowed"]:
        raise DkuToolError(
            "Invariant policy violation blocks this mutation: "
            + "; ".join(v["message"] for v in inv_result["violations"]),
            exit_code=3,
            details={"invariants": inv_result},
        )

    diff_summary = _compute_diff_summary(op, target_type, snapshot, patch_data, allow_drop_and_recreate)

    blast_radius: dict[str, Any] = {
        "schema_updates": schema_preview,
        "output_datasets_checked": output_datasets_checked,
        "downstream_manual_ddl_datasets": downstream_manual_ddl,
    }
    if target_type in ("dataset", "recipe"):
        lin, lwarn = safe_call(
            lambda: lineage(
                client,
                project_key=project_key,
                obj_name=target,
                depth=2,
                include_usages=(target_type == "dataset"),
            ),
            "lineage",
        )
        if not lwarn and lin is not None:
            blast_radius["downstream"] = lin.get("downstream", [])
            blast_radius["usages"] = lin.get("usages")
    if op == "patch-schema":
        blast_radius["schema_warnings"] = diff_summary.get("schema_warnings", [])
        if blast_radius.get("downstream"):
            blast_radius["downstream_propagate_hint"] = (
                "Downstream objects exist; consider running propagate-schema (drop_and_recreate=False) if downstream schemas must sync."
            )

    def _patch_touches_params(p: dict[str, Any]) -> bool:
        updates_map = p.get("updates") if isinstance(p.get("updates"), dict) else {
            k: v for k, v in p.items() if k != "target_type"
        }
        return any(str(k) == "params" or str(k).startswith("params.") for k in updates_map)

    contextual_checks: list[dict[str, Any]] = []
    if op in ("patch-schema", "set-sql-payload", "set-recipe-code", "propagate-schema") or (
        op == "patch-settings" and _patch_touches_params(patch_data)
    ):
        if target_type == "dataset":
            ds_raw = snapshot.get("settings") if op == "patch-schema" else snapshot
            ds_raw = ds_raw if isinstance(ds_raw, dict) else {}
            if op == "patch-schema":
                schema_cols = (snapshot.get("schema") or {}).get("columns") or []
            else:
                schema_cols = (ds_raw.get("schema") or {}).get("columns") or []
                if not schema_cols:
                    ds_sch, _ = safe_call(project.get_dataset(target).get_schema, "dataset.get_schema", default={})
                    schema_cols = (ds_sch or {}).get("columns") or []

            lin_d1, l1w = safe_call(
                lambda: lineage(client, project_key=project_key, obj_name=target, depth=1, include_usages=False),
                "lineage(depth=1)",
            )
            has_sql_recipe = False
            if not l1w and lin_d1 is not None:
                neighbors = list(lin_d1.get("upstream") or []) + list(lin_d1.get("downstream") or [])
                for item in neighbors:
                    if not isinstance(item, dict):
                        continue
                    sub_t = str(item.get("subType") or "").lower()
                    if sub_t in ("sql_query", "sql_script"):
                        has_sql_recipe = True
                        break
                    if "RECIPE" in str(item.get("type") or "").upper() and item.get("ref"):
                        rs, rsw = safe_call(
                            lambda rn=str(item["ref"]): project.get_recipe(rn).get_settings(),
                            f"recipe({item['ref']}).get_settings",
                        )
                        if not rsw and rs is not None and str(getattr(rs, "type", "")).lower() in ("sql_query", "sql_script"):
                            has_sql_recipe = True
                            break

            contextual_checks = build_contextual_checks(
                dataset_type=ds_raw.get("type"),
                ds_raw=ds_raw,
                schema_columns=schema_cols,
                has_sql_recipe=has_sql_recipe,
                include_alignment=True,
            )
        elif target_type == "recipe":
            rdef = snapshot.get("recipe") if isinstance(snapshot.get("recipe"), dict) else snapshot
            has_sql_recipe = str((rdef or {}).get("type") or "").lower() in ("sql_query", "sql_script")
            outs = (rdef or {}).get("outputs") or {}
            seen_keys: set[tuple[str, str]] = set()
            for role_info in outs.values() if isinstance(outs, dict) else []:
                for item in (role_info.get("items") or []) if isinstance(role_info, dict) else []:
                    out_ref = item.get("ref")
                    if not out_ref:
                        continue
                    out_ds = project.get_dataset(out_ref)
                    out_raw, ow = safe_call(
                        lambda d=out_ds: extract_raw_settings(d.get_settings(), "dataset"),
                        f"dataset({out_ref}).get_settings",
                    )
                    if ow or not isinstance(out_raw, dict):
                        continue
                    out_schema, _ = safe_call(out_ds.get_schema, f"dataset({out_ref}).get_schema", default={})
                    out_cols = (out_schema or {}).get("columns") or (out_raw.get("schema") or {}).get("columns") or []
                    for chk in build_contextual_checks(
                        dataset_type=out_raw.get("type"),
                        ds_raw=out_raw,
                        schema_columns=out_cols,
                        has_sql_recipe=has_sql_recipe,
                        include_alignment=True,
                    ):
                        dedup_key = (str(chk.get("id")), str(chk.get("message")))
                        if dedup_key not in seen_keys:
                            seen_keys.add(dedup_key)
                            contextual_checks.append({**chk, "dataset": out_ref})

    signal_sources: list[Any] = [patch_data]
    if target_type == "dataset":
        ds_snap = snapshot.get("settings") if op == "patch-schema" else snapshot
        if isinstance(ds_snap, dict):
            signal_sources.append(ds_snap.get("params"))
    elif target_type == "recipe" and isinstance(snapshot, dict):
        r_snap = snapshot.get("recipe") if isinstance(snapshot.get("recipe"), dict) else snapshot
        signal_sources.extend([snapshot.get("payload"), snapshot.get("code"), r_snap.get("params") if isinstance(r_snap, dict) else None])
    detected_signals = detect_live_signals(extra_values=signal_sources, op=op)
    matched_team_trees = match_team_trees(kb, signals=detected_signals)

    plan: dict[str, Any] = {
        "plan_version": 1,
        "tier": tier,
        "project_key": project_key,
        "op": op,
        "target": target,
        "target_type": target_type,
        "snapshot_hash": canonical_sha256(snapshot),
        "node_type": node_type,
        "patch": patch_data,
        "options": {
            "allow_drop_and_recreate": bool(allow_drop_and_recreate),
            "allow_destructive": bool(allow_destructive),
            "auto_rebuild": bool(patch_data.get("auto_rebuild", False)),
        },
        "blast_radius": blast_radius,
        "invariants": inv_result,
        "contextual_checks": contextual_checks,
        "detected_signals": detected_signals,
        "matched_team_trees": matched_team_trees,
        "diff": diff_summary,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(plan, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        plan["plan_file"] = str(out_path)

    return plan


def apply_plan(
    client: Any,
    *,
    plan_path: Path,
    confirm_destructive: str | None = None,
    kb_root: Path | None = None,
) -> dict[str, Any]:
    """Verify snapshot lock, re-check invariants, apply mutation in-place, and verify post-state."""
    if not plan_path.exists():
        raise DkuToolError(f"Plan file not found: {plan_path}", exit_code=2)
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise DkuToolError(f"Invalid plan JSON '{plan_path}': {exc}", exit_code=2) from exc

    if not isinstance(plan, dict) or "op" not in plan or "snapshot_hash" not in plan:
        raise DkuToolError(f"Malformed plan file '{plan_path}'.", exit_code=2)

    op = str(plan["op"])
    tier = str(plan.get("tier", "")).upper()
    project_key = str(plan["project_key"])
    target = str(plan["target"])
    patch = plan.get("patch") or {}
    options = plan.get("options") or {}
    allow_drop_and_recreate = bool(options.get("allow_drop_and_recreate", False))

    if tier == "T3":
        expected_token = f"{project_key}:{target}"
        if confirm_destructive != expected_token:
            raise DkuToolError(
                f"Tier 3 apply-plan requires --confirm-destructive {expected_token}",
                exit_code=3,
            )

    node_type = get_node_type(client)
    kb = load_kb_context(kb_root, project_key)
    _check_node_eligibility(op, node_type, patch, kb_bundle=kb)

    project = client.get_project(project_key)

    target_type, live_snapshot, ctx = _resolve_target_kind_and_snapshot(
        client,
        project=project,
        project_key=project_key,
        op=op,
        target=target,
        patch=patch,
    )
    live_hash = canonical_sha256(live_snapshot)
    if live_hash != plan["snapshot_hash"]:
        raise DkuToolError(
            f"Snapshot hash mismatch on {project_key}:{target}: expected {plan['snapshot_hash'][:12]}, "
            f"live is {live_hash[:12]}. Re-run diff-plan before applying.",
            exit_code=3,
        )

    inv_op = _invariant_operation_name(op, patch, allow_drop_and_recreate)
    inv_result = evaluate_invariants(ctx, operation=inv_op, kb_bundle=kb, require_design_node=False)
    if not inv_result["allowed"]:
        raise DkuToolError(
            "Invariant policy violation on live re-check: "
            + "; ".join(v["message"] for v in inv_result["violations"]),
            exit_code=3,
            details={"invariants": inv_result},
        )

    verification: dict[str, Any] = {}

    if op == "patch-metadata":
        meta_keys = ("description", "label", "tags", "custom_kv")
        has_meta = any(k in patch for k in meta_keys)
        if target_type == "project":
            if has_meta or "shortDesc" in patch:
                meta = project.get_metadata()
                if "shortDesc" in patch:
                    meta["shortDesc"] = patch["shortDesc"]
                if "description" in patch:
                    meta["description"] = patch["description"]
                if "label" in patch:
                    meta["label"] = patch["label"]
                if "tags" in patch:
                    meta["tags"] = list(patch["tags"])
                if "custom_kv" in patch:
                    meta.setdefault("custom", {}).setdefault("kv", {}).update(patch["custom_kv"])
                project.set_metadata(meta)
                verification["metadata"] = project.get_metadata()
        else:
            ds = project.get_dataset(target)
            if has_meta:
                meta = ds.get_metadata()
                if "description" in patch:
                    meta["description"] = patch["description"]
                if "label" in patch:
                    meta["label"] = patch["label"]
                if "tags" in patch:
                    meta["tags"] = list(patch["tags"])
                if "custom_kv" in patch:
                    meta.setdefault("custom", {}).setdefault("kv", {}).update(patch["custom_kv"])
                ds.set_metadata(meta)
            if "shortDesc" in patch:
                # Re-fetch fresh settings after set_metadata() to prevent stale PUT overwrite
                ds_settings = ds.get_settings()
                if hasattr(ds_settings, "short_description"):
                    ds_settings.short_description = patch["shortDesc"]
                else:
                    ds_settings.get_raw()["shortDesc"] = patch["shortDesc"]
                ds_settings.save()
            verification["metadata"] = ds.get_metadata()

    elif op == "patch-recipe-docs":
        rec = project.get_recipe(target)
        r_settings = rec.get_settings()
        touched_settings = False
        if "shortDesc" in patch:
            if hasattr(r_settings, "short_description"):
                r_settings.short_description = patch["shortDesc"]
            else:
                r_settings.get_recipe_raw_definition()["shortDesc"] = patch["shortDesc"]
            touched_settings = True
        if "description" in patch:
            if hasattr(r_settings, "description"):
                r_settings.description = patch["description"]
            else:
                r_settings.get_recipe_raw_definition()["description"] = patch["description"]
            touched_settings = True
        if touched_settings:
            r_settings.save()

        if "tags" in patch or "custom_kv" in patch:
            rmeta = rec.get_metadata()
            if "tags" in patch:
                rmeta["tags"] = list(patch["tags"])
            if "custom_kv" in patch:
                rmeta.setdefault("custom", {}).setdefault("kv", {}).update(patch["custom_kv"])
            rec.set_metadata(rmeta)

        fresh_set = rec.get_settings()
        fresh_raw = extract_raw_settings(fresh_set, "recipe")
        fresh_def = fresh_raw.get("recipe") if isinstance(fresh_raw.get("recipe"), dict) else fresh_raw
        verification = {
            "shortDesc": getattr(fresh_set, "short_description", None) or fresh_def.get("shortDesc"),
            "description": getattr(fresh_set, "description", None) or fresh_def.get("description"),
        }

    elif op == "patch-wiki":
        wiki = project.get_wiki()
        body = str(patch.get("body", ""))
        if live_snapshot.get("exists"):
            art = wiki.get_article(target)
            data = art.get_data()
            if hasattr(data, "set_body"):
                data.set_body(body)
            if "name" in patch and hasattr(data, "set_name"):
                data.set_name(str(patch["name"]))
            if "metadata" in patch and hasattr(data, "set_metadata"):
                data.set_metadata(patch["metadata"])
            data.save()
            verification = {"updated": True, "body_len": len(data.get_body())}
        else:
            art = wiki.create_article(target, parent_id=patch.get("parent_id"), content=body)
            verification = {"created": True, "article": getattr(art, "article_id", target)}

    elif op == "set-sql-payload":
        rec = project.get_recipe(target)
        r_settings = rec.get_settings()
        if getattr(r_settings, "type", None) != "sql_query":
            raise DkuToolError("Target recipe is not 'sql_query'.", exit_code=3)
        sql = str(patch.get("payload") if "payload" in patch else patch["sql"])
        r_settings.set_payload(sql)
        r_settings.save()
        fresh = rec.get_settings()
        status, _ = safe_call(
            lambda: rec.get_status().get_status_messages() if hasattr(rec.get_status(), "get_status_messages") else None,
            "recipe.get_status",
        )
        verification = {"payload_len": len(fresh.get_payload() or ""), "status_messages": status}

    elif op == "set-recipe-code":
        rec = project.get_recipe(target)
        r_settings = rec.get_settings()
        if not hasattr(r_settings, "set_code"):
            raise DkuToolError(
                f"Recipe settings '{type(r_settings).__name__}' does not implement set_code().",
                exit_code=3,
            )
        code = str(patch.get("code") if "code" in patch else patch["sql"])
        r_settings.set_code(code)
        r_settings.save()
        fresh = rec.get_settings()
        status, _ = safe_call(
            lambda: rec.get_status().get_status_messages() if hasattr(rec.get_status(), "get_status_messages") else None,
            "recipe.get_status",
        )
        verification = {"code_len": len(fresh.get_code() or ""), "status_messages": status}

    elif op == "autodetect-schema":
        ds = project.get_dataset(target)
        settings = ds.get_settings()
        if getattr(settings, "schema_columns", None):
            del settings.schema_columns[:]
            settings.save()
        detected = ds.autodetect_settings(infer_storage_types=bool(patch.get("infer_storage_types", False)))
        detected.save()
        fresh_schema, _ = safe_call(ds.get_schema, "dataset.get_schema", default={})
        verification = {"schema_columns_count": len((fresh_schema or {}).get("columns") or [])}

    elif op == "propagate-schema":
        if target_type == "recipe":
            rec = project.get_recipe(target)
            updates = rec.compute_schema_updates()
            updates.drop_and_recreate = bool(allow_drop_and_recreate)
            applied = False
            if updates.any_action_required():
                updates.apply()
                applied = True
            verification = {"applied": applied, "drop_and_recreate": bool(updates.drop_and_recreate)}
        else:
            builder = project.get_flow().new_schema_propagation(target)
            builder.set_auto_rebuild(bool(patch.get("auto_rebuild", False)))
            future = builder.start()
            res = future.wait_for_result()
            verification = {"propagation_result": res}

    elif op == "patch-schema":
        items, add_missing = _normalize_patch_schema_items(patch)
        ds = project.get_dataset(target)
        new_schema = copy.deepcopy(ds.get_schema() or {})
        cols = new_schema.setdefault("columns", [])
        col_idx = {
            c.get("name"): i
            for i, c in enumerate(cols)
            if isinstance(c, dict) and c.get("name")
        }
        target_names: list[str] = []
        for entry in items:
            cname = entry["name"]
            updates = entry["updates"]
            target_names.append(cname)
            if cname in col_idx:
                cols[col_idx[cname]].update(updates)
            elif add_missing:
                new_col = {"name": cname, "type": updates.get("type", "string")}
                new_col.update(updates)
                cols.append(new_col)
                col_idx[cname] = len(cols) - 1
            else:
                raise DkuToolError(
                    f"Column '{cname}' not found in live dataset schema.",
                    exit_code=2,
                )
        new_schema["userModified"] = True
        ds.set_schema(new_schema)
        fresh_schema = ds.get_schema() or {}
        fresh_cols = {
            c.get("name"): c
            for c in (fresh_schema.get("columns") or [])
            if isinstance(c, dict) and c.get("name")
        }
        verification = {
            "userModified": fresh_schema.get("userModified"),
            "updated_columns": [fresh_cols.get(n) for n in target_names],
            "schema_warnings": _schema_ddl_warnings(live_snapshot.get("settings") or {}),
        }

    elif op == "set-virtualizable":
        ds = project.get_dataset(target)
        settings = ds.get_settings()
        raw = settings.get_raw()
        raw.setdefault("flowOptions", {})["virtualizable"] = bool(patch["virtualizable"])
        settings.save()
        fresh = ds.get_settings().get_raw()
        verification = {"virtualizable": (fresh.get("flowOptions") or {}).get("virtualizable")}

    elif op == "patch-settings":
        updates = patch.get("updates") if isinstance(patch.get("updates"), dict) else {
            k: v for k, v in patch.items() if k != "target_type"
        }
        if target_type == "recipe":
            settings = project.get_recipe(target).get_settings()
            raw = extract_raw_settings(settings, "recipe")
        elif target_type == "project":
            settings = project.get_settings()
            raw = settings.get_raw()
        else:
            settings = project.get_dataset(target).get_settings()
            raw = settings.get_raw()
        for k, v in updates.items():
            _set_nested_path(raw, k, v)
        settings.save()
        verification = {"updated_keys": sorted(updates.keys())}

    elif op == "update-variables":
        vtype = str(patch.get("type", "local"))
        new_vars = patch.get("variables") or {}
        project.update_variables(new_vars, type=vtype)
        verification = {"type": vtype, "updated_keys": sorted(new_vars.keys())}

    elif op == "delete-dataset":
        ds = project.get_dataset(target)
        usages, _ = safe_call(ds.get_usages, "dataset.get_usages", default=[])
        drop_data = bool(patch.get("drop_data", False))
        ds.delete(drop_data=drop_data)
        verification = {"deleted": True, "drop_data": drop_data, "prior_usages_count": len(usages or [])}

    elif op == "delete-recipe":
        project.get_recipe(target).delete()
        verification = {"deleted": True}

    elif op == "clear-dataset":
        partitions = patch.get("partitions")
        project.get_dataset(target).clear(partitions=partitions)
        verification = {"cleared": True, "partitions": partitions}

    else:
        raise DkuToolError(f"Unsupported op '{op}' in apply-plan.", exit_code=2)

    return {
        "applied": True,
        "tier": tier,
        "op": op,
        "projectKey": project_key,
        "target": target,
        "target_type": target_type,
        "snapshot_hash": live_hash,
        "verification": verification,
    }


def _serialize_job_result(res: Any) -> Any:
    if hasattr(res, "get_status") and callable(res.get_status):
        status = res.get_status()
        log_tail = None
        if hasattr(res, "get_log") and callable(res.get_log):
            raw_log, _ = safe_call(res.get_log, "job.get_log", default="")
            if raw_log:
                log_tail = str(raw_log).splitlines()[-50:]
        return {
            "job_id": getattr(res, "id", None),
            "status": status,
            "log_tail": log_tail,
        }
    return res


def run_job(
    client: Any,
    *,
    project_key: str,
    target: str,
    kind: str,
    mode: str = "NON_RECURSIVE_FORCED_BUILD",
    execute: bool = False,
    partitions: str | None = None,
    kb_root: Path | None = None,
) -> dict[str, Any]:
    """Dry-run or execute a dataset build, recipe run, or scenario run with invariant checks."""
    node_type = get_node_type(client)
    if node_type not in ("DESIGN", "AUTOMATION"):
        raise DkuToolError(
            f"run-job is only permitted on DESIGN or AUTOMATION nodes, got '{node_type}'.",
            exit_code=3,
        )

    project = client.get_project(project_key)
    kb = load_kb_context(kb_root, project_key)
    norm_kind = kind.lower()
    norm_mode = mode.upper()

    ctx: dict[str, Any] = {"project_key": project_key, "node_type": node_type}
    if norm_kind == "dataset":
        ds = project.get_dataset(target)
        raw = extract_raw_settings(ds.get_settings(), "dataset")
        zone, _ = safe_call(ds.get_zone, "dataset.get_zone")
        ctx = build_dataset_structural_context(
            project_key=project_key,
            dataset_name=target,
            ds_raw=raw,
            zone_name=getattr(zone, "name", None) if zone is not None else None,
            zone_id=getattr(zone, "id", None) if zone is not None else None,
            node_type=node_type,
        )
    elif norm_kind == "recipe":
        rec = project.get_recipe(target)
        raw = extract_raw_settings(rec.get_settings(), "recipe")
        ctx = {"project_key": project_key, "recipe_name": target, "node_type": node_type}
    elif norm_kind == "scenario":
        sc = project.get_scenario(target)
        extract_raw_settings(sc.get_settings(), "scenario")
        ctx = {"project_key": project_key, "scenario_id": target, "node_type": node_type}
    else:
        raise DkuToolError(f"Unsupported run-job kind '{kind}'.", exit_code=2)

    inv = evaluate_invariants(ctx, job_type=(norm_mode if norm_kind != "scenario" else "SCENARIO"), kb_bundle=kb)
    if not inv["allowed"]:
        raise DkuToolError(
            "Invariant policy forbids this job run: "
            + "; ".join(v["message"] for v in inv["violations"]),
            exit_code=3,
            details={"invariants": inv},
        )

    if not execute:
        impact = None
        if norm_kind in ("dataset", "recipe"):
            impact, _ = safe_call(
                lambda: lineage(client, project_key=project_key, obj_name=target, depth=2),
                "lineage",
            )
        return {
            "dry_run": True,
            "executed": False,
            "projectKey": project_key,
            "node_type": node_type,
            "kind": norm_kind,
            "target": target,
            "mode": norm_mode if norm_kind != "scenario" else "SCENARIO_RUN",
            "partitions": partitions,
            "invariants": inv,
            "lineage_preview": impact,
        }

    if norm_kind == "dataset":
        res = project.get_dataset(target).build(job_type=norm_mode, partitions=partitions, wait=True)
        return {
            "dry_run": False,
            "executed": True,
            "projectKey": project_key,
            "kind": "dataset",
            "target": target,
            "mode": norm_mode,
            "result": _serialize_job_result(res),
        }

    if norm_kind == "recipe":
        res = project.get_recipe(target).run(job_type=norm_mode, partitions=partitions, wait=True)
        return {
            "dry_run": False,
            "executed": True,
            "projectKey": project_key,
            "kind": "recipe",
            "target": target,
            "mode": norm_mode,
            "result": _serialize_job_result(res),
        }

    sc_run = project.get_scenario(target).run_and_wait()
    run_info = serialize_scenario_run(sc_run)

    def _read_details() -> Any:
        if not hasattr(sc_run, "get_details"):
            return None
        det = sc_run.get_details()
        if isinstance(det, dict):
            return dict(det)
        if hasattr(det, "get_raw") and callable(det.get_raw):
            return det.get_raw()
        return det

    details, _ = safe_call(_read_details, "scenario_run.get_details")
    outcome = run_info.get("outcome")
    if outcome is None and isinstance(details, dict):
        outcome = ((details.get("scenarioRun") or {}).get("result") or {}).get("outcome")
    return {
        "dry_run": False,
        "executed": True,
        "projectKey": project_key,
        "kind": "scenario",
        "target": target,
        "outcome": outcome,
        "run_id": run_info.get("run_id"),
        "info": run_info.get("info"),
        "details": details,
    }
