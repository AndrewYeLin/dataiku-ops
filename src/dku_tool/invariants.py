"""KB and structural invariant loading + evaluation across heterogeneous projects."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from dku_tool.config import load_yaml_file, parse_yaml

DEFAULT_GLOBAL_INVARIANTS: dict[str, Any] = {
    "version": 1,
    "allowed_write_node_types": ["DESIGN"],
    "global_rules": [
        {
            "id": "global_protect_manual_ddl",
            "match": {
                "dataset_managed": True,
                "dataset_params_tableCreationMode": "manual",
            },
            "forbid_operations": [
                "schema_propagation_drop_and_recreate",
                "autodetect_schema",
            ],
            "message": (
                "Dataset uses Manual Creation DDL (tableCreationMode='manual'). "
                "Never run drop_and_recreate=True or autodetect_settings(); update custom DDL and schema carefully."
            ),
        },
        {
            "id": "global_external_query_cannot_feed_sql_recipe",
            "match": {
                "dataset_managed": False,
                "dataset_params_mode": "query",
            },
            "forbid_operations": ["wire_as_sql_recipe_input"],
            "message": (
                "External SQL Query datasets (mode='query') are unsupported as SQL recipe inputs in Dataiku. "
                "Convert to mode='table' or materialize upstream."
            ),
        },
        {
            "id": "global_protect_managed_from_autodetect",
            "match": {"dataset_managed": True},
            "forbid_operations": ["autodetect_schema"],
            "message": "autodetect_settings() works only on external datasets and fails on managed datasets.",
        },
    ],
}


def extract_frontmatter(markdown_text: str) -> tuple[dict[str, Any], str]:
    """Extract YAML frontmatter from a Markdown ADR file if present."""
    lines = markdown_text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, markdown_text
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() in ("---", "..."):
            end_idx = idx
            break
    if end_idx is None:
        return {}, markdown_text
    fm_text = "\n".join(lines[1:end_idx])
    body = "\n".join(lines[end_idx + 1 :]).lstrip("\r\n")
    parsed = parse_yaml(fm_text)
    return (parsed if isinstance(parsed, dict) else {}), body


def _find_bundled_global_invariants() -> Path | None:
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "skills" / "dataiku-ops" / "resources" / "kb-templates" / "global-invariants.yaml"
        if candidate.exists():
            return candidate
    return None


def _load_adrs(adr_dir: Path) -> list[dict[str, Any]]:
    if not adr_dir.is_dir():
        return []
    adrs: list[dict[str, Any]] = []
    for md_path in sorted(adr_dir.glob("*.md")):
        text = md_path.read_text(encoding="utf-8")
        fm, body = extract_frontmatter(text)
        title = md_path.stem
        for line in body.splitlines():
            stripped = line.strip()
            if stripped.startswith("# "):
                title = stripped[2:].strip()
                break
        adrs.append(
            {
                "id": md_path.stem,
                "file": str(md_path),
                "title": title,
                "status": fm.get("status", "unknown"),
                "dss_pointer_tag": fm.get("dss_pointer_tag"),
                "scope": fm.get("scope") if isinstance(fm.get("scope"), dict) else {},
                "frontmatter": fm,
                "summary": body[:400].strip(),
            }
        )
    return adrs


def _load_team_trees_index(kb_root: Path | None) -> tuple[str | None, dict[str, dict[str, Any]]]:
    if kb_root is None:
        return None, {}
    index_path = kb_root / "trees" / "index.yaml"
    if not index_path.exists():
        return None, {}
    parsed = load_yaml_file(index_path)
    if not isinstance(parsed, dict):
        return str(index_path), {}
    subtrees = parsed.get("subtrees")
    if not isinstance(subtrees, dict):
        return str(index_path), {}

    normalized: dict[str, dict[str, Any]] = {}
    for sid, entry in subtrees.items():
        if not isinstance(entry, dict):
            continue
        raw_file = str(entry.get("file") or "").strip()
        resolved_path = ""
        exists = False
        if raw_file:
            candidate = Path(raw_file)
            if not candidate.is_absolute():
                candidate = kb_root / candidate
            resolved_path = str(candidate)
            exists = candidate.exists()
        normalized[str(sid)] = {
            "trigger_domains": [str(x) for x in (entry.get("trigger_domains") or []) if x is not None],
            "live_signals": [str(x) for x in (entry.get("live_signals") or []) if x is not None],
            "file": raw_file,
            "resolved_file": resolved_path,
            "exists": exists,
            "description": entry.get("description"),
        }
    return str(index_path), normalized


def match_team_trees(kb_bundle: dict[str, Any], *, signals: list[str] | None = None) -> list[dict[str, Any]]:
    """Return pluggable team subtree pointers matching emitted live signals (zero reads when unmatched)."""
    active_signals = {str(s) for s in (signals or []) if s}
    if not active_signals:
        return []
    index = kb_bundle.get("team_trees_index") or {}
    if not isinstance(index, dict):
        return []
    matched: list[dict[str, Any]] = []
    for sid, entry in index.items():
        if not isinstance(entry, dict):
            continue
        declared = [str(s) for s in (entry.get("live_signals") or []) if s]
        hits = [s for s in declared if s in active_signals]
        if hits:
            matched.append(
                {
                    "id": str(sid),
                    "file": entry.get("file"),
                    "resolved_file": entry.get("resolved_file"),
                    "exists": bool(entry.get("exists", False)),
                    "matched_signals": hits,
                    "description": entry.get("description"),
                }
            )
    return matched


def load_kb_context(kb_root: Path | None, project_key: str | None = None) -> dict[str, Any]:
    """Load global invariants plus optional per-project invariants, ADRs, and CONTEXT.md status."""
    global_invariants = DEFAULT_GLOBAL_INVARIANTS
    global_source = "builtin_default"

    if kb_root is not None:
        kb_global_path = kb_root / "global-invariants.yaml"
        if kb_global_path.exists():
            loaded = load_yaml_file(kb_global_path)
            if isinstance(loaded, dict):
                global_invariants = loaded
                global_source = str(kb_global_path)
        else:
            bundled = _find_bundled_global_invariants()
            if bundled is not None:
                loaded = load_yaml_file(bundled)
                if isinstance(loaded, dict):
                    global_invariants = loaded
                    global_source = str(bundled)
    else:
        bundled = _find_bundled_global_invariants()
        if bundled is not None:
            loaded = load_yaml_file(bundled)
            if isinstance(loaded, dict):
                global_invariants = loaded
                global_source = str(bundled)

    project_invariants: dict[str, Any] = {}
    project_invariants_source: str | None = None
    adrs: list[dict[str, Any]] = []
    project_kb_present = False
    context_md_path: str | None = None

    if kb_root is not None:
        ctx_candidate = kb_root / "CONTEXT.md"
        if ctx_candidate.exists():
            context_md_path = str(ctx_candidate)

        if project_key:
            proj_dir = kb_root / "projects" / project_key
            if proj_dir.is_dir():
                project_kb_present = True
                inv_file = proj_dir / "invariants.yaml"
                if inv_file.exists():
                    loaded_proj = load_yaml_file(inv_file)
                    if isinstance(loaded_proj, dict):
                        project_invariants = loaded_proj
                        project_invariants_source = str(inv_file)
                adrs = _load_adrs(proj_dir / "adr")

    team_trees_index_path, team_trees_index = _load_team_trees_index(kb_root)

    return {
        "kb_root": str(kb_root) if kb_root else None,
        "context_md_path": context_md_path,
        "global_invariants": global_invariants,
        "global_invariants_source": global_source,
        "project_kb_present": project_kb_present,
        "project_invariants": project_invariants,
        "project_invariants_source": project_invariants_source,
        "adrs": adrs,
        "team_trees_index_path": team_trees_index_path,
        "team_trees_index": team_trees_index,
    }


def build_dataset_structural_context(
    *,
    project_key: str,
    dataset_name: str,
    ds_raw: dict[str, Any],
    zone_name: str | None = None,
    zone_id: str | None = None,
    node_type: str | None = None,
) -> dict[str, Any]:
    """Normalize live DSS dataset JSON into structural match keys for invariant rules."""
    params = ds_raw.get("params") or {}
    flow_opts = ds_raw.get("flowOptions") or {}
    return {
        "project_key": project_key,
        "dataset_name": dataset_name,
        "dataset_managed": bool(ds_raw.get("managed", False)),
        "dataset_type": ds_raw.get("type"),
        "dataset_params_mode": params.get("mode"),
        "params_mode": params.get("mode"),
        "dataset_params_tableCreationMode": params.get("tableCreationMode"),
        "params_tableCreationMode": params.get("tableCreationMode"),
        "connection": params.get("connection"),
        "flowOptions_virtualizable": flow_opts.get("virtualizable"),
        "virtualizable": flow_opts.get("virtualizable"),
        "zone_name": zone_name,
        "zone_id": zone_id,
        "node_type": node_type,
    }


def _match_condition(rule_match: dict[str, Any], context: dict[str, Any]) -> tuple[bool, list[str]]:
    warnings: list[str] = []
    if not rule_match:
        return False, warnings
    for key, expected in rule_match.items():
        if key in ("require_tags_any", "tags", "require_tags"):
            warnings.append(
                f"Invariant rule uses mutable UI tag filter '{key}'; structural matching should not rely on UI tags."
            )
            return False, warnings
        if key not in context:
            return False, warnings
        actual = context.get(key)
        if isinstance(expected, list):
            if actual not in expected:
                return False, warnings
        else:
            if actual != expected:
                return False, warnings
    return True, warnings


def evaluate_invariants(
    context: dict[str, Any],
    *,
    operation: str | None = None,
    job_type: str | None = None,
    kb_bundle: dict[str, Any] | None = None,
    require_design_node: bool = False,
) -> dict[str, Any]:
    """Evaluate global and project invariants against structural live properties."""
    kb = kb_bundle or load_kb_context(None, context.get("project_key"))
    global_inv = kb.get("global_invariants") or {}
    project_inv = kb.get("project_invariants") or {}

    matched_rules: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    warnings: list[str] = []

    if require_design_node and context.get("node_type"):
        allowed = global_inv.get("allowed_write_node_types") or ["DESIGN"]
        if str(context["node_type"]).upper() not in [str(x).upper() for x in allowed]:
            violations.append(
                {
                    "id": "node_type_write_guard",
                    "scope": "global",
                    "message": (
                        f"Write operation '{operation or 'mutate'}' requires node_type in {allowed}, "
                        f"but connected instance is '{context['node_type']}'."
                    ),
                }
            )

    all_rules: list[tuple[str, dict[str, Any]]] = []
    for r in global_inv.get("global_rules") or []:
        if isinstance(r, dict):
            all_rules.append(("global", r))
    for r in project_inv.get("rules") or []:
        if isinstance(r, dict):
            all_rules.append(("project", r))

    for scope, rule in all_rules:
        match_spec = rule.get("match") or {}
        if not isinstance(match_spec, dict):
            continue
        matched, rule_warnings = _match_condition(match_spec, context)
        warnings.extend(rule_warnings)
        if not matched:
            continue

        forbid_ops = [str(x) for x in (rule.get("forbid_operations") or [])]
        forbid_jobs = [str(x).upper() for x in (rule.get("forbid_job_types") or [])]
        entry = {
            "id": rule.get("id", "unnamed_rule"),
            "scope": scope,
            "match": match_spec,
            "forbid_operations": forbid_ops,
            "forbid_job_types": forbid_jobs,
            "message": rule.get("message", ""),
        }
        matched_rules.append(entry)

        if operation and operation in forbid_ops:
            violations.append(
                {
                    "id": entry["id"],
                    "scope": scope,
                    "operation": operation,
                    "message": entry["message"],
                }
            )
        if job_type and job_type.upper() in forbid_jobs:
            violations.append(
                {
                    "id": entry["id"],
                    "scope": scope,
                    "job_type": job_type,
                    "message": entry["message"],
                }
            )

    return {
        "allowed": len(violations) == 0,
        "matched_rules": matched_rules,
        "violations": violations,
        "warnings": warnings,
    }


def find_matching_adrs(
    kb_bundle: dict[str, Any],
    *,
    dataset_name: str | None = None,
    recipe_name: str | None = None,
    zone_name: str | None = None,
    tags: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Return ADRs whose scope or dss_pointer_tag matches the inspected object."""
    adrs = kb_bundle.get("adrs") or []
    tag_set = set(tags or [])
    matched: list[dict[str, Any]] = []
    for adr in adrs:
        scope = adr.get("scope") or {}
        ds_list = scope.get("datasets") or []
        rc_list = scope.get("recipes") or []
        zn_list = scope.get("zones") or []
        ptr = adr.get("dss_pointer_tag")
        if (
            (dataset_name and dataset_name in ds_list)
            or (recipe_name and recipe_name in rc_list)
            or (zone_name and zone_name in zn_list)
            or (ptr and ptr in tag_set)
        ):
            matched.append(adr)
    return matched
