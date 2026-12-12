"""P3 Platform Admin operations with graceful 403 degradation for Personal API Keys."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dku_tool.client import DkuToolError, classify_api_error, get_node_type, is_permission_error, safe_call
from dku_tool.introspect import canonical_sha256


def _to_plain(item: Any) -> Any:
    if item is None or isinstance(item, (dict, list, str, int, float, bool)):
        return item
    if hasattr(item, "get_raw") and callable(item.get_raw):
        return item.get_raw()
    if hasattr(item, "raw") and isinstance(item.raw, (dict, list)):
        return item.raw
    if hasattr(item, "__dict__"):
        return {k: v for k, v in vars(item).items() if not k.startswith("_") and k != "client"}
    return str(item)


def admin_users(
    client: Any,
    *,
    user: str | None = None,
    group: str | None = None,
    list_groups: bool = False,
    own: bool = False,
) -> dict[str, Any]:
    """Inspect users, groups, or own user profile with non-admin Personal API Key fallbacks."""
    warnings: list[dict[str, Any]] = []

    if own:
        auth, aw = safe_call(lambda: client.get_auth_info(with_secrets=False), "get_auth_info", default={})
        own_raw, ow = safe_call(lambda: client.get_own_user().get_settings().get_raw(), "get_own_user.get_settings", default={})
        for w in (aw, ow):
            if w:
                warnings.append(w)
        return {"mode": "own", "auth_info": auth, "own_user_settings": own_raw, "warnings": warnings}

    if user:
        u_obj = client.get_user(user)
        info, iw = safe_call(lambda: _to_plain(u_obj.get_info()), f"get_user({user}).get_info")
        settings, sw = safe_call(lambda: u_obj.get_settings().get_raw(), f"get_user({user}).get_settings", is_admin_endpoint=True)
        activity, acw = safe_call(lambda: _to_plain(u_obj.get_activity()), f"get_user({user}).get_activity", is_admin_endpoint=True)
        for w in (iw, sw, acw):
            if w:
                warnings.append(w)
        return {
            "mode": "user_detail",
            "login": user,
            "info": info,
            "admin_settings": settings,
            "activity": activity,
            "warnings": warnings,
        }

    if group:
        g_def, gw = safe_call(
            lambda: client.get_group(group).get_definition(),
            f"get_group({group}).get_definition",
            is_admin_endpoint=True,
        )
        if gw:
            warnings.append(gw)
            # Non-admin fallback via list_groups_info()
            g_infos, giw = safe_call(client.list_groups_info, "list_groups_info", default=[])
            if giw:
                warnings.append(giw)
            matched = [_to_plain(g) for g in (g_infos or []) if (_to_plain(g) or {}).get("name") == group]
            return {"mode": "group_detail", "group": group, "info_fallback": matched, "warnings": warnings}
        return {"mode": "group_detail", "group": group, "definition": g_def, "warnings": warnings}

    if list_groups:
        groups_raw, gw = safe_call(client.list_groups, "list_groups", is_admin_endpoint=True)
        if gw:
            warnings.append(gw)
            g_infos, giw = safe_call(client.list_groups_info, "list_groups_info", default=[])
            if giw:
                warnings.append(giw)
            return {
                "mode": "groups",
                "source": "list_groups_info_non_admin_fallback",
                "groups": [_to_plain(g) for g in (g_infos or [])],
                "warnings": warnings,
            }
        return {"mode": "groups", "source": "admin_list_groups", "groups": groups_raw, "warnings": warnings}

    users_raw, uw = safe_call(
        lambda: client.list_users(as_objects=False, include_settings=False),
        "list_users",
        is_admin_endpoint=True,
    )
    if uw:
        warnings.append(uw)
        u_infos, uiw = safe_call(client.list_users_info, "list_users_info", default=[])
        if uiw:
            warnings.append(uiw)
        return {
            "mode": "users",
            "source": "list_users_info_non_admin_fallback",
            "users": [_to_plain(u) for u in (u_infos or [])],
            "warnings": warnings,
        }
    return {"mode": "users", "source": "admin_list_users", "users": users_raw, "warnings": warnings}


def _inspect_code_env(client: Any, lang: str, name: str, include_usages: bool) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    warnings: list[dict[str, Any]] = []
    ce = client.get_code_env(lang.upper(), name)
    settings, sw = safe_call(ce.get_settings, f"code_env({lang},{name}).get_settings")
    if sw:
        warnings.append(sw)
        return {"lang": lang.upper(), "name": name, "settings_error": sw}, warnings

    raw = settings.get_raw() if hasattr(settings, "get_raw") else {}
    # DSSAutomationCodeEnvSettings exposes .get_version(); DSSDesignCodeEnvSettings exposes .get_required_packages()
    is_automation_env = hasattr(settings, "get_version") and callable(settings.get_version)
    packages: Any = None
    if is_automation_env:
        ver_settings, vw = safe_call(lambda: settings.get_version(), f"code_env({name}).get_version")
        if vw:
            warnings.append(vw)
        elif ver_settings is not None and hasattr(ver_settings, "get_required_packages"):
            packages, pw = safe_call(lambda: ver_settings.get_required_packages(as_list=True), "get_required_packages")
            if pw:
                warnings.append(pw)
    elif hasattr(settings, "get_required_packages"):
        packages, pw = safe_call(lambda: settings.get_required_packages(as_list=True), "get_required_packages")
        if pw:
            warnings.append(pw)

    usages: Any = None
    if include_usages:
        usages, uw = safe_call(ce.list_usages, f"code_env({name}).list_usages", default=[])
        if uw:
            warnings.append(uw)

    return {
        "lang": lang.upper(),
        "name": name,
        "env_mode": "automation_versioned" if is_automation_env else "design",
        "required_packages": packages,
        "settings_raw": raw,
        "usages": usages,
    }, warnings


def admin_code_envs(
    client: Any,
    *,
    lang: str | None = None,
    name: str | None = None,
    include_usages: bool = False,
    action: str = "list",
    execute: bool = False,
    confirm: str | None = None,
    plan_out: Path | None = None,
) -> dict[str, Any]:
    """List, inspect, or update packages on DSS code environments."""
    warnings: list[dict[str, Any]] = []

    if action == "list" and not name:
        envs, lw = safe_call(lambda: client.list_code_envs(as_objects=False), "list_code_envs", is_admin_endpoint=True)
        if lw:
            return {
                "action": "list",
                "status": lw["status"],
                "code_envs": [],
                "guidance": (
                    "list_code_envs requires admin privileges. Pass --lang PYTHON|R --name <ENV_NAME> "
                    "to inspect a specific code env if your Personal API key has Manage/Create code envs permission."
                ),
                "warnings": [lw],
            }
        filtered = [
            e for e in (envs or [])
            if not lang or (isinstance(e, dict) and str(e.get("envLang", "")).upper() == lang.upper())
        ]
        return {"action": "list", "count": len(filtered), "code_envs": filtered, "warnings": warnings}

    if not name:
        raise DkuToolError("admin-code-envs inspect/update-packages requires --name <ENV_NAME>.", exit_code=2)

    resolved_lang = (lang or "PYTHON").upper()
    detail, dw = _inspect_code_env(client, resolved_lang, name, include_usages=include_usages or (action == "update-packages"))
    warnings.extend(dw)

    if action == "inspect":
        return {"action": "inspect", "code_env": detail, "warnings": warnings}

    if action == "update-packages":
        snap_hash = canonical_sha256(detail.get("settings_raw") or {"name": name, "lang": resolved_lang})
        if plan_out is not None:
            plan_out.parent.mkdir(parents=True, exist_ok=True)
            plan_out.write_text(
                json.dumps(
                    {
                        "plan_version": 1,
                        "tier": "T3",
                        "project_key": "PLATFORM",
                        "op": "admin-code-env-update-packages",
                        "target": name,
                        "snapshot_hash": snap_hash,
                        "patch": {"lang": resolved_lang},
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

        if not execute:
            return {
                "dry_run": True,
                "executed": False,
                "tier": "T3",
                "action": "update-packages",
                "code_env": detail,
                "plan_file": str(plan_out) if plan_out else None,
                "warnings": warnings,
            }

        if confirm != name:
            raise DkuToolError(
                f"admin-code-envs update-packages --execute requires --confirm {name}",
                exit_code=3,
            )

        ce = client.get_code_env(resolved_lang, name)
        try:
            res = ce.update_packages(wait=True)
        except Exception as exc:  # noqa: BLE001
            if is_permission_error(exc):
                raise DkuToolError(
                    f"Permission denied (403) updating code env '{name}'.",
                    exit_code=4,
                    details=classify_api_error(exc, f"code_env({name}).update_packages", is_admin_endpoint=True),
                ) from exc
            raise
        return {
            "dry_run": False,
            "executed": True,
            "tier": "T3",
            "action": "update-packages",
            "lang": resolved_lang,
            "name": name,
            "result": res,
            "warnings": warnings,
        }

    raise DkuToolError(f"Unsupported admin-code-envs action '{action}'.", exit_code=2)


def admin_plugins(
    client: Any,
    *,
    plugin_id: str | None = None,
    include_usages: bool = False,
    action: str = "list",
    git_url: str | None = None,
    branch: str = "main",
    execute: bool = False,
    confirm: str | None = None,
    plan_out: Path | None = None,
) -> dict[str, Any]:
    """List, inspect, or update DSS plugins from Git."""
    warnings: list[dict[str, Any]] = []

    if action == "list" and not plugin_id:
        plugins, lw = safe_call(client.list_plugins, "list_plugins", is_admin_endpoint=True)
        if lw:
            return {
                "action": "list",
                "status": lw["status"],
                "plugins": [],
                "guidance": (
                    "list_plugins requires admin privileges. Pass --id <PLUGIN_ID> to inspect a plugin "
                    "if your Personal API key has Develop plugins permission."
                ),
                "warnings": [lw],
            }
        return {"action": "list", "count": len(plugins or []), "plugins": plugins, "warnings": warnings}

    if not plugin_id:
        raise DkuToolError("admin-plugins inspect/update-from-git requires --id <PLUGIN_ID>.", exit_code=2)

    p = client.get_plugin(plugin_id)
    settings_raw, sw = safe_call(lambda: p.get_settings().get_raw(), f"plugin({plugin_id}).get_settings")
    if sw:
        warnings.append(sw)

    usages_summary: Any = None
    if include_usages or action == "update-from-git":
        u_obj, uw = safe_call(p.list_usages, f"plugin({plugin_id}).list_usages")
        if uw:
            warnings.append(uw)
        elif u_obj is not None:
            usages_summary = {
                "maybe_used": u_obj.maybe_used() if hasattr(u_obj, "maybe_used") else None,
                "missing_types": getattr(u_obj, "missing_types", None),
                "usages": [_to_plain(u) for u in (getattr(u_obj, "usages", None) or [])],
            }

    if action == "inspect":
        return {
            "action": "inspect",
            "id": plugin_id,
            "settings_raw": settings_raw,
            "usages": usages_summary,
            "warnings": warnings,
        }

    if action == "update-from-git":
        if not git_url:
            raise DkuToolError("admin-plugins update-from-git requires --git-url <URL>.", exit_code=2)
        snap_hash = canonical_sha256(settings_raw or {"id": plugin_id})
        if plan_out is not None:
            plan_out.parent.mkdir(parents=True, exist_ok=True)
            plan_out.write_text(
                json.dumps(
                    {
                        "plan_version": 1,
                        "tier": "T3",
                        "project_key": "PLATFORM",
                        "op": "admin-plugin-update-from-git",
                        "target": plugin_id,
                        "snapshot_hash": snap_hash,
                        "patch": {"git_url": git_url, "branch": branch},
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

        if not execute:
            return {
                "dry_run": True,
                "executed": False,
                "tier": "T3",
                "action": "update-from-git",
                "id": plugin_id,
                "git_url": git_url,
                "branch": branch,
                "usages": usages_summary,
                "plan_file": str(plan_out) if plan_out else None,
                "warnings": warnings,
            }

        if confirm != plugin_id:
            raise DkuToolError(
                f"admin-plugins update-from-git --execute requires --confirm {plugin_id}",
                exit_code=3,
            )

        try:
            res = p.update_from_git(git_url, checkout=branch)
            if hasattr(res, "wait_for_result"):
                res = res.wait_for_result()
        except Exception as exc:  # noqa: BLE001
            if is_permission_error(exc):
                raise DkuToolError(
                    f"Permission denied (403) updating plugin '{plugin_id}' from Git.",
                    exit_code=4,
                    details=classify_api_error(exc, f"plugin({plugin_id}).update_from_git", is_admin_endpoint=True),
                ) from exc
            raise
        return {
            "dry_run": False,
            "executed": True,
            "tier": "T3",
            "action": "update-from-git",
            "id": plugin_id,
            "git_url": git_url,
            "branch": branch,
            "result": res,
            "warnings": warnings,
        }

    raise DkuToolError(f"Unsupported admin-plugins action '{action}'.", exit_code=2)


def admin_connections(client: Any, *, name: str | None = None) -> dict[str, Any]:
    """Inspect DSS connections with non-admin Personal API Key fallbacks."""
    warnings: list[dict[str, Any]] = []
    if name:
        conn = client.get_connection(name)
        settings_raw, sw = safe_call(lambda: conn.get_settings().get_raw(), f"connection({name}).get_settings", is_admin_endpoint=True)
        info_raw, iw = safe_call(lambda: _to_plain(conn.get_info()), f"connection({name}).get_info")
        for w in (sw, iw):
            if w:
                warnings.append(w)
        return {
            "name": name,
            "admin_settings": settings_raw,
            "connection_info": info_raw,
            "warnings": warnings,
        }

    names, nw = safe_call(lambda: client.list_connections_names("all"), "list_connections_names", default=[])
    if nw:
        warnings.append(nw)
    admin_list, aw = safe_call(
        lambda: client.list_connections(as_type="dictitems"),
        "list_connections",
        is_admin_endpoint=True,
    )
    if aw:
        warnings.append(aw)
    return {
        "accessible_connection_names": names or [],
        "admin_connections": admin_list,
        "warnings": warnings,
    }


def admin_globals(client: Any, *, section: str = "all") -> dict[str, Any]:
    """Inspect global variables, general settings, and licensing with graceful 403 handling."""
    node_type = get_node_type(client)
    warnings: list[dict[str, Any]] = []
    out: dict[str, Any] = {"node_type": node_type, "section": section}

    if section in ("all", "variables"):
        gvars, vw = safe_call(client.get_global_variables, "get_global_variables", is_admin_endpoint=True)
        if vw:
            warnings.append(vw)
        out["global_variables"] = dict(gvars) if isinstance(gvars, dict) else gvars

    if section in ("all", "general"):
        gset, gw = safe_call(lambda: client.get_general_settings().get_raw(), "get_general_settings", is_admin_endpoint=True)
        if gw:
            warnings.append(gw)
        out["general_settings"] = gset

    if section in ("all", "licensing"):
        lic, lw = safe_call(client.get_licensing_status, "get_licensing_status", is_admin_endpoint=True)
        if lw:
            warnings.append(lw)
        out["licensing_status"] = lic

    out["warnings"] = warnings
    return out


def admin_logs(client: Any, *, name: str | None = None, tail: int = 200) -> dict[str, Any]:
    """List or tail DSS instance logs (admin-only; distinct from DSSJob.get_log())."""
    warnings: list[dict[str, Any]] = []
    if name:
        raw_log, lw = safe_call(lambda: client.get_log(name), f"get_log({name})", is_admin_endpoint=True)
        if lw:
            warnings.append(lw)
            return {"name": name, "status": lw["status"], "lines": [], "warnings": warnings}
        lines = str(raw_log or "").splitlines()
        tailed = lines[-max(1, tail) :] if tail > 0 else lines
        return {"name": name, "total_lines": len(lines), "returned_lines": len(tailed), "lines": tailed, "warnings": warnings}

    logs, lw = safe_call(client.list_logs, "list_logs", is_admin_endpoint=True)
    if lw:
        warnings.append(lw)
        return {"status": lw["status"], "logs": [], "warnings": warnings}
    return {"logs": logs, "warnings": warnings}


def apply_admin_plan(client: Any, *, plan_path: Path, confirm: str | None = None) -> dict[str, Any]:
    """Apply a P3 admin plan generated via --plan-out with snapshot lock verification."""
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    op = str(plan["op"])
    patch = plan.get("patch") or {}
    target = str(plan["target"])
    expected_hash = plan.get("snapshot_hash")

    if op == "admin-code-env-update-packages":
        lang = str(patch.get("lang", "PYTHON"))
        if expected_hash:
            detail, _ = _inspect_code_env(client, lang, target, include_usages=False)
            if canonical_sha256(detail.get("settings_raw") or {"name": target, "lang": lang}) != expected_hash:
                raise DkuToolError("Snapshot hash mismatch for admin-code-envs plan; regenerate plan.", exit_code=3)
        return admin_code_envs(
            client,
            lang=lang,
            name=target,
            action="update-packages",
            execute=True,
            confirm=confirm,
        )
    if op == "admin-plugin-update-from-git":
        if expected_hash:
            s_raw, _ = safe_call(lambda: client.get_plugin(target).get_settings().get_raw(), "plugin.get_settings")
            if canonical_sha256(s_raw or {"id": target}) != expected_hash:
                raise DkuToolError("Snapshot hash mismatch for admin-plugins plan; regenerate plan.", exit_code=3)
        return admin_plugins(
            client,
            plugin_id=target,
            action="update-from-git",
            git_url=patch.get("git_url"),
            branch=str(patch.get("branch", "main")),
            execute=True,
            confirm=confirm,
        )
    raise DkuToolError(f"Unsupported admin plan op '{op}'.", exit_code=2)
