"""Unified `dku-tool` CLI entrypoint supporting P0-P3, multi-profile auth, and JSON/MD output."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from dku_tool.client import DkuToolError, create_dss_client
from dku_tool.config import ConfigError, ProfileConfig, redact_secrets, resolve_config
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


def _format_markdown(data: Any, title: str | None = None) -> str:
    lines: list[str] = []
    if title:
        lines.append(f"# {title}")
        lines.append("")

    if isinstance(data, dict):
        scalars: list[tuple[str, Any]] = []
        complex_items: list[tuple[str, Any]] = []
        for k, v in data.items():
            if isinstance(v, (dict, list)):
                complex_items.append((k, v))
            else:
                scalars.append((k, v))

        for k, v in scalars:
            lines.append(f"- **{k}**: `{v}`")
        if scalars and complex_items:
            lines.append("")

        for k, v in complex_items:
            lines.append(f"## {k}")
            if isinstance(v, list):
                if not v:
                    lines.append("_None_")
                elif all(isinstance(item, dict) for item in v) and len(v) <= 50:
                    cols: list[str] = []
                    for item in v:
                        for key in item.keys():
                            if key not in cols:
                                cols.append(str(key))
                    cols = cols[:8]
                    lines.append("| " + " | ".join(cols) + " |")
                    lines.append("| " + " | ".join(["---"] * len(cols)) + " |")
                    for item in v:
                        row_cells = [
                            str(item.get(c, "")).replace("\n", " ").replace("|", "\\|")[:80]
                            for c in cols
                        ]
                        lines.append("| " + " | ".join(row_cells) + " |")
                else:
                    for item in v:
                        lines.append(f"- {json.dumps(item, ensure_ascii=False, default=str)}")
            elif isinstance(v, dict):
                lines.append("```json")
                lines.append(json.dumps(v, indent=2, ensure_ascii=False, default=str))
                lines.append("```")
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    return "```json\n" + json.dumps(data, indent=2, ensure_ascii=False, default=str) + "\n```\n"


def _emit_output(payload: Any, fmt: str, title: str, profile: ProfileConfig | None) -> None:
    secrets = profile.collected_secrets() if profile else []
    safe_payload = redact_secrets(payload, secrets)
    if fmt == "md":
        sys.stdout.write(_format_markdown(safe_payload, title=title))
    else:
        sys.stdout.write(json.dumps(safe_payload, indent=2, ensure_ascii=False, default=str) + "\n")


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--profile", default=argparse.SUPPRESS, help="User-defined profile alias in profiles.yaml (e.g. dev, staging, prod).")
    common.add_argument("--profiles-file", default=argparse.SUPPRESS, help="Path to profiles.yaml (overrides DKU_PROFILES_FILE).")
    common.add_argument("--kb-root", default=argparse.SUPPRESS, help="Path to external $DKU_KB_ROOT repository.")
    common.add_argument("--format", choices=["json", "md"], default=argparse.SUPPRESS, help="Output format (default: json).")
    common.add_argument("--url", default=argparse.SUPPRESS, help="Explicit DSS base URL override.")
    common.add_argument(
        "--no-check-certificate",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Disable TLS certificate verification.",
    )

    parser = argparse.ArgumentParser(
        prog="dku-tool",
        description="Guardrailed Dataiku DSS CLI toolkit (P0 introspection, P1 hash-locked mutations, P2 Deployer/Bundles, P3 Admin).",
    )
    parser.add_argument("--profile", default=None, help="User-defined profile alias in profiles.yaml (e.g. dev, staging, prod).")
    parser.add_argument("--profiles-file", default=None, help="Path to profiles.yaml (overrides DKU_PROFILES_FILE).")
    parser.add_argument("--kb-root", default=None, help="Path to external $DKU_KB_ROOT repository.")
    parser.add_argument("--format", choices=["json", "md"], default="json", help="Output format (default: json).")
    parser.add_argument("--url", default=None, help="Explicit DSS base URL override.")
    parser.add_argument("--no-check-certificate", action="store_true", default=False, help="Disable TLS certificate verification.")

    sub = parser.add_subparsers(dest="subcommand", required=True)

    # --- P0 / P1 Read-Only ---
    p_disc = sub.add_parser("discover", parents=[common], help="Discover accessible Dataiku projects and matching datasets.")
    p_disc.add_argument("--query", default=None, help="Substring match against projectKey, name, shortDesc, tags.")
    p_disc.add_argument("--dataset", default=None, help="Scan projects for datasets matching this name.")
    p_disc.add_argument("--limit", type=int, default=25, help="Max projects returned (default: 25).")

    sub.add_parser("auth-check", parents=[common], help="Verify node_type, auth identity, groups, and connection visibility.")

    p_dig = sub.add_parser("project-digest", parents=[common], help="Compile compact live project overview and Wiki/KB index.")
    p_dig.add_argument("--project", required=True, help="Target project key.")
    p_dig.add_argument("--zone", default=None, help="Optional flow zone id or name filter.")

    p_insp = sub.add_parser("inspect-object", parents=[common], help="Inspect dataset, recipe, scenario, wiki, zone, or project.")
    p_insp.add_argument("--project", required=True, help="Project key.")
    p_insp.add_argument(
        "--type",
        required=True,
        choices=["dataset", "recipe", "scenario", "wiki", "zone", "project"],
        help="Object type.",
    )
    p_insp.add_argument("--name", required=True, help="Object name or ID.")
    p_insp.add_argument("--with-discussions", action="store_true", default=False, help="Include DSSObjectDiscussions threads.")

    p_exp = sub.add_parser("explain-sql-mode", parents=[common], help="4-layer SQL creation vs virtualization diagnosis.")
    p_exp.add_argument("--project", required=True, help="Project key.")
    p_exp.add_argument("--dataset", required=True, help="Dataset name.")

    p_raw = sub.add_parser("raw-get", parents=[common], help="Level-1 fallback read-only raw JSON inspector.")
    p_raw.add_argument("--project", required=True, help="Project key.")
    p_raw.add_argument(
        "--type",
        required=True,
        choices=["dataset", "recipe", "project", "scenario", "zone", "connection"],
        help="Object type.",
    )
    p_raw.add_argument("--name", required=True, help="Object name or ID.")

    p_lin = sub.add_parser("lineage", parents=[common], help="Traverse flow graph lineage, usages, and optional column lineage.")
    p_lin.add_argument("--project", required=True, help="Project key.")
    p_lin.add_argument("--object", required=True, help="Dataset or recipe name.")
    p_lin.add_argument("--depth", type=int, default=2, help="Traversal depth (default: 2).")
    p_lin.add_argument("--column", default=None, help="Optional column name for column-level lineage.")
    p_lin.add_argument("--usages", action="store_true", default=False, help="Include dataset.get_usages().")

    p_sql = sub.add_parser("sql-check", parents=[common], help="Read-only ad-hoc SQL check via DSSSQLQuery with .verify().")
    p_sql.add_argument("--connection", default=None, help="Target DSS connection name.")
    p_sql.add_argument("--dataset", dest="dataset_full_name", default=None, help="Dataset full name (PROJ.dataset) instead of connection.")
    p_sql.add_argument("--query", default=None, help="Inline SELECT/WITH/EXPLAIN SQL string.")
    p_sql.add_argument("--query-file", default=None, help="Path to SQL query file.")
    p_sql.add_argument("--project", default=None, help="Contextual project key.")
    p_sql.add_argument("--limit", type=int, default=20, help="Max rows to fetch (default: 20).")

    p_aud = sub.add_parser("audit-kb", parents=[common], help="Audit undocumented live anomalies and stale Git KB refs.")
    p_aud.add_argument("--project", required=True, help="Project key.")

    # --- P1 Mutations ---
    p_diff = sub.add_parser("diff-plan", parents=[common], help="Generate snapshot-locked, invariant-checked mutation plan.")
    p_diff.add_argument("--project", required=True, help="Project key.")
    p_diff.add_argument(
        "--op",
        required=True,
        help="Mutation op (e.g. set-sql-payload, patch-metadata, patch-schema, patch-settings, propagate-schema).",
    )
    p_diff.add_argument("--target", required=True, help="Target dataset, recipe, wiki article, or project.")
    p_diff.add_argument("--patch-file", default=None, help="JSON patch file path.")
    p_diff.add_argument("--set", dest="set_items", action="append", default=[], help="Inline key=value patch field.")
    p_diff.add_argument("--out", default=None, help="Output plan JSON path.")
    p_diff.add_argument("--allow-drop-and-recreate", action="store_true", default=False, help="Allow T3 drop_and_recreate=True.")
    p_diff.add_argument("--allow-destructive", action="store_true", default=False, help="Allow T3 destructive plan generation.")

    p_app = sub.add_parser("apply-plan", parents=[common], help="Apply a snapshot-locked plan.json after hash & policy verification.")
    p_app.add_argument("--plan", required=True, help="Path to plan JSON generated by diff-plan or --plan-out.")
    p_app.add_argument("--confirm-destructive", "--confirm", dest="confirm_destructive", default=None, help="Required T3 confirmation token (<KEY>:<TARGET>).")

    p_job = sub.add_parser("run-job", parents=[common], help="Dry-run or execute a dataset build, recipe run, or scenario.")
    p_job.add_argument("--project", required=True, help="Project key.")
    p_job.add_argument("--target", required=True, help="Dataset name, recipe name, or scenario ID.")
    p_job.add_argument("--kind", required=True, choices=["dataset", "recipe", "scenario"], help="Target kind.")
    p_job.add_argument("--mode", default="NON_RECURSIVE_FORCED_BUILD", help="DSS job build mode.")
    job_grp = p_job.add_mutually_exclusive_group(required=True)
    job_grp.add_argument("--dry-run", action="store_true", help="Preview targets and invariants without running.")
    job_grp.add_argument("--execute", action="store_true", help="Execute job/scenario on DSS.")
    p_job.add_argument("--partitions", default=None, help="Optional partition spec.")

    # --- P2 Deployer & Bundles ---
    p_bi = sub.add_parser("bundle-inspect", parents=[common], help="Inspect an offline Dataiku bundle .zip without a DSS connection.")
    p_bi.add_argument("--archive", "--bundle-zip", dest="archive", required=True, help="Path to bundle .zip archive.")

    p_bd = sub.add_parser("bundle-diff", parents=[common], help="Compare two offline Dataiku bundle .zip files.")
    p_bd.add_argument("--old", "--old-zip", dest="old_archive", required=True, help="Old bundle .zip path.")
    p_bd.add_argument("--new", "--new-zip", dest="new_archive", required=True, help="New bundle .zip path.")

    p_bl = sub.add_parser("bundle-list", parents=[common], help="List exported and/or imported bundles on a DSS project.")
    p_bl.add_argument("--project", required=True, help="Project key.")
    p_bl.add_argument("--source", choices=["exported", "imported", "all"], default="all", help="Bundle list source.")

    p_be = sub.add_parser("bundle-export", parents=[common], help="Export (and optionally download) a bundle on a Design node.")
    p_be.add_argument("--project", required=True, help="Project key.")
    p_be.add_argument("--bundle-id", required=True, help="Bundle ID to export.")
    p_be.add_argument("--out", "--out-zip", dest="out_zip", default=None, help="Optional local .zip download destination.")
    p_be.add_argument("--plan-out", default=None, help="Optional plan JSON output path for apply-plan workflow.")
    be_grp = p_be.add_mutually_exclusive_group(required=True)
    be_grp.add_argument("--dry-run", action="store_true", help="Preview/plan bundle export without mutating DSS.")
    be_grp.add_argument("--execute", action="store_true", help="Execute bundle export.")

    p_bim = sub.add_parser("bundle-import", parents=[common], help="Import a bundle archive onto an Automation node.")
    p_bim.add_argument("--project", required=True, help="Project key.")
    p_bim.add_argument("--archive", "--bundle-zip", dest="archive", default=None, help="Local bundle .zip path.")
    p_bim.add_argument("--bundle-id", default=None, help="Bundle ID (when importing/preloading existing bundle).")
    p_bim.add_argument("--preload", action="store_true", default=False, help="Preload bundle after import.")
    p_bim.add_argument("--plan-out", default=None, help="Optional plan JSON output path.")
    bim_grp = p_bim.add_mutually_exclusive_group(required=True)
    bim_grp.add_argument("--dry-run", action="store_true", help="Inspect bundle archive and preflight without importing.")
    bim_grp.add_argument("--execute", action="store_true", help="Execute bundle import on DSS.")

    p_ba = sub.add_parser("bundle-activate", parents=[common], help="Activate an imported bundle on an Automation node (Tier 3).")
    p_ba.add_argument("--project", required=True, help="Project key.")
    p_ba.add_argument("--bundle-id", required=True, help="Bundle ID to activate.")
    p_ba.add_argument("--confirm", "--confirm-destructive", dest="confirm", default=None, help="Confirmation token (<KEY>:<BUNDLE_ID>).")
    p_ba.add_argument("--plan-out", default=None, help="Optional plan JSON output path.")
    ba_grp = p_ba.add_mutually_exclusive_group(required=True)
    ba_grp.add_argument("--dry-run", action="store_true", help="Preview bundle activation without mutating DSS.")
    ba_grp.add_argument("--execute", action="store_true", help="Activate bundle on DSS.")

    p_ds = sub.add_parser("deployer-status", parents=[common], help="Inspect Project/API Deployer deployments, projects/services, and infras.")
    p_ds.add_argument("--kind", choices=["project", "api", "all"], default="all", help="Deployer domain.")
    p_ds.add_argument("--project", default=None, help="Optional published project key filter.")
    p_ds.add_argument("--deployment", default=None, help="Optional specific deployment ID.")
    p_ds.add_argument("--infra", default=None, help="Optional infra ID filter.")

    p_du = sub.add_parser("deployer-update", parents=[common], help="Update/deploy a Project or API Deployer deployment (Tier 3).")
    p_du.add_argument("--deployment", required=True, help="Deployment ID.")
    p_du.add_argument("--bundle-id", default=None, help="Target bundle or package/generation ID.")
    p_du.add_argument("--kind", choices=["project", "api"], default="project", help="Deployer kind (default: project).")
    p_du.add_argument("--confirm", "--confirm-destructive", dest="confirm", default=None, help="Confirmation token (<DEPLOYMENT_ID>).")
    p_du.add_argument("--plan-out", default=None, help="Optional plan JSON output path.")
    du_grp = p_du.add_mutually_exclusive_group(required=True)
    du_grp.add_argument("--dry-run", action="store_true", help="Preview deployer update without applying.")
    du_grp.add_argument("--execute", action="store_true", help="Trigger deployment update.")

    # --- P3 Platform Admin ---
    p_au = sub.add_parser("admin-users", parents=[common], help="Inspect users, groups, or own user profile (graceful 403 on personal keys).")
    p_au.add_argument("--user", default=None, help="Specific user login.")
    p_au.add_argument("--group", default=None, help="Specific group name.")
    p_au.add_argument("--groups", action="store_true", default=False, help="List all groups.")
    p_au.add_argument("--own", action="store_true", default=False, help="Inspect current API key's own user.")

    p_ace = sub.add_parser("admin-code-envs", parents=[common], help="List, inspect, or update DSS code environments.")
    p_ace.add_argument("--lang", type=str.lower, choices=["python", "r"], default=None, help="Code env language filter (python|r).")
    p_ace.add_argument("--name", default=None, help="Code env name.")
    p_ace.add_argument("--usages", action="store_true", default=False, help="Include code env usages.")
    p_ace.add_argument("--action", choices=["list", "inspect", "update-packages"], default=None, help="Action to run.")
    p_ace.add_argument("--update-packages", action="store_true", default=False, help="Trigger code env package rebuild/update.")
    p_ace.add_argument("--confirm", default=None, help="Confirmation token (<ENV_NAME>) for --execute.")
    p_ace.add_argument("--plan-out", default=None, help="Optional plan JSON output path.")
    p_ace.add_argument("--dry-run", action="store_true", default=False, help="Preview update-packages without executing.")
    p_ace.add_argument("--execute", action="store_true", default=False, help="Execute update-packages.")

    p_ap = sub.add_parser("admin-plugins", parents=[common], help="List, inspect, or update DSS plugins from Git.")
    p_ap.add_argument("--id", "--plugin", dest="plugin_id", default=None, help="Plugin ID.")
    p_ap.add_argument("--usages", action="store_true", default=False, help="Include plugin usages.")
    p_ap.add_argument("--action", choices=["list", "inspect", "update-from-git"], default=None, help="Action to run.")
    p_ap.add_argument("--update-from-git", action="store_true", default=False, help="Update plugin from Git repository.")
    p_ap.add_argument("--git-url", default=None, help="Git repository URL for plugin update.")
    p_ap.add_argument("--branch", default="main", help="Git branch/ref (default: main).")
    p_ap.add_argument("--confirm", default=None, help="Confirmation token (<PLUGIN_ID>) for --execute.")
    p_ap.add_argument("--plan-out", default=None, help="Optional plan JSON output path.")
    p_ap.add_argument("--dry-run", action="store_true", default=False, help="Preview update-from-git without executing.")
    p_ap.add_argument("--execute", action="store_true", default=False, help="Execute update-from-git.")

    p_ac = sub.add_parser("admin-connections", parents=[common], help="List/inspect connections with non-admin fallback.")
    p_ac.add_argument("--name", default=None, help="Specific connection name.")

    p_ag = sub.add_parser("admin-globals", parents=[common], help="Inspect global variables, general settings, and licensing.")
    p_ag.add_argument("--section", choices=["all", "variables", "general", "licensing"], default="all", help="Section to read.")

    p_al = sub.add_parser("admin-logs", parents=[common], help="List or tail DSS server logs (admin-only; graceful 403).")
    p_al.add_argument("--name", default=None, help="Log file name to retrieve.")
    p_al.add_argument("--tail", type=int, default=200, help="Number of trailing lines to return.")

    return parser


def _dispatch(args: argparse.Namespace, cfg: ProfileConfig) -> tuple[Any, str]:
    cmd = args.subcommand

    # Offline P2 commands (zero network/DSS client required!)
    if cmd == "bundle-inspect":
        from dku_tool.deployer import bundle_inspect

        return bundle_inspect(Path(args.archive)), f"Bundle Inspect: {args.archive}"

    if cmd == "bundle-diff":
        from dku_tool.deployer import bundle_diff

        return bundle_diff(Path(args.old_archive), Path(args.new_archive)), "Bundle Diff"

    # Online commands lazily instantiate DSSClient
    client = create_dss_client(cfg)

    if cmd == "discover":
        return discover(client, query=args.query, dataset=args.dataset, limit=args.limit), "Project Discovery"
    if cmd == "auth-check":
        return auth_check(client, cfg), "Auth & Node Check"
    if cmd == "project-digest":
        return project_digest(client, project_key=args.project, zone=args.zone, kb_root=cfg.kb_root), f"Project Digest: {args.project}"
    if cmd == "inspect-object":
        return (
            inspect_object(
                client,
                project_key=args.project,
                obj_type=args.type,
                name=args.name,
                with_discussions=args.with_discussions,
                kb_root=cfg.kb_root,
            ),
            f"Inspect {args.type}: {args.name}",
        )
    if cmd == "explain-sql-mode":
        return explain_sql_mode(client, project_key=args.project, dataset_name=args.dataset, kb_root=cfg.kb_root), f"SQL Mode: {args.dataset}"
    if cmd == "raw-get":
        return raw_get(client, project_key=args.project, obj_type=args.type, name=args.name), f"Raw Get {args.type}: {args.name}"
    if cmd == "lineage":
        return (
            lineage(
                client,
                project_key=args.project,
                obj_name=args.object,
                depth=args.depth,
                column=args.column,
                include_usages=args.usages,
            ),
            f"Lineage: {args.object}",
        )
    if cmd == "sql-check":
        return (
            sql_check(
                client,
                connection=args.connection,
                dataset_full_name=args.dataset_full_name,
                query=args.query,
                query_file=Path(args.query_file) if args.query_file else None,
                project_key=args.project,
                limit=args.limit,
            ),
            "SQL Check",
        )
    if cmd == "audit-kb":
        return audit_kb(client, project_key=args.project, kb_root=cfg.kb_root), f"KB Audit: {args.project}"

    if cmd == "diff-plan":
        patch = parse_patch_inputs(
            patch_file=Path(args.patch_file) if args.patch_file else None,
            set_items=args.set_items,
        )
        return (
            diff_plan(
                client,
                project_key=args.project,
                op=args.op,
                target=args.target,
                patch=patch,
                out_path=Path(args.out) if args.out else None,
                allow_drop_and_recreate=args.allow_drop_and_recreate,
                allow_destructive=args.allow_destructive,
                kb_root=cfg.kb_root,
            ),
            f"Diff Plan: {args.op} on {args.target}",
        )
    if cmd == "apply-plan":
        # Allow P2/P3 plan files as well as P1 plan files
        plan_path = Path(args.plan)
        if plan_path.exists():
            try:
                raw_plan = json.loads(plan_path.read_text(encoding="utf-8"))
                op = str(raw_plan.get("op", ""))
                if op.startswith("bundle-") or op.startswith("deployer-"):
                    from dku_tool.deployer import apply_deployer_plan

                    return apply_deployer_plan(client, plan_path=plan_path, confirm=args.confirm_destructive), f"Apply Plan: {op}"
                if op.startswith("admin-"):
                    from dku_tool.admin import apply_admin_plan

                    return apply_admin_plan(client, plan_path=plan_path, confirm=args.confirm_destructive), f"Apply Plan: {op}"
            except json.JSONDecodeError:
                pass
        return (
            apply_plan(
                client,
                plan_path=plan_path,
                confirm_destructive=args.confirm_destructive,
                kb_root=cfg.kb_root,
            ),
            f"Apply Plan: {args.plan}",
        )
    if cmd == "run-job":
        return (
            run_job(
                client,
                project_key=args.project,
                target=args.target,
                kind=args.kind,
                mode=args.mode,
                execute=args.execute,
                partitions=args.partitions,
                kb_root=cfg.kb_root,
            ),
            f"Run Job: {args.kind} {args.target}",
        )

    # P2 online commands
    if cmd == "bundle-list":
        from dku_tool.deployer import bundle_list

        return bundle_list(client, project_key=args.project, source=args.source), f"Bundles: {args.project}"
    if cmd == "bundle-export":
        from dku_tool.deployer import bundle_export

        return (
            bundle_export(
                client,
                project_key=args.project,
                bundle_id=args.bundle_id,
                out_zip=Path(args.out_zip) if args.out_zip else None,
                execute=args.execute,
                plan_out=Path(args.plan_out) if args.plan_out else None,
            ),
            f"Bundle Export: {args.bundle_id}",
        )
    if cmd == "bundle-import":
        from dku_tool.deployer import bundle_import

        return (
            bundle_import(
                client,
                project_key=args.project,
                archive=Path(args.archive) if args.archive else None,
                bundle_id=args.bundle_id,
                preload=args.preload,
                execute=args.execute,
                plan_out=Path(args.plan_out) if args.plan_out else None,
            ),
            f"Bundle Import: {args.project}",
        )
    if cmd == "bundle-activate":
        from dku_tool.deployer import bundle_activate

        return (
            bundle_activate(
                client,
                project_key=args.project,
                bundle_id=args.bundle_id,
                execute=args.execute,
                confirm=args.confirm,
                plan_out=Path(args.plan_out) if args.plan_out else None,
            ),
            f"Bundle Activate: {args.bundle_id}",
        )
    if cmd == "deployer-status":
        from dku_tool.deployer import deployer_status

        return (
            deployer_status(
                client,
                kind=args.kind,
                project_key=args.project,
                deployment_id=args.deployment,
                infra_id=args.infra,
            ),
            "Deployer Status",
        )
    if cmd == "deployer-update":
        from dku_tool.deployer import deployer_update

        return (
            deployer_update(
                client,
                deployment_id=args.deployment,
                bundle_id=args.bundle_id,
                kind=args.kind,
                execute=args.execute,
                confirm=args.confirm,
                plan_out=Path(args.plan_out) if args.plan_out else None,
            ),
            f"Deployer Update: {args.deployment}",
        )

    # P3 admin commands
    if cmd == "admin-users":
        from dku_tool.admin import admin_users

        return admin_users(client, user=args.user, group=args.group, list_groups=args.groups, own=args.own), "Admin Users"
    if cmd == "admin-code-envs":
        from dku_tool.admin import admin_code_envs

        action = args.action or ("update-packages" if args.update_packages else ("inspect" if args.name else "list"))
        return (
            admin_code_envs(
                client,
                lang=args.lang,
                name=args.name,
                include_usages=args.usages,
                action=action,
                execute=args.execute,
                confirm=args.confirm,
                plan_out=Path(args.plan_out) if args.plan_out else None,
            ),
            "Admin Code Envs",
        )
    if cmd == "admin-plugins":
        from dku_tool.admin import admin_plugins

        action = args.action or ("update-from-git" if args.update_from_git else ("inspect" if args.plugin_id else "list"))
        return (
            admin_plugins(
                client,
                plugin_id=args.plugin_id,
                include_usages=args.usages,
                action=action,
                git_url=args.git_url,
                branch=args.branch,
                execute=args.execute,
                confirm=args.confirm,
                plan_out=Path(args.plan_out) if args.plan_out else None,
            ),
            "Admin Plugins",
        )
    if cmd == "admin-connections":
        from dku_tool.admin import admin_connections

        return admin_connections(client, name=args.name), "Admin Connections"
    if cmd == "admin-globals":
        from dku_tool.admin import admin_globals

        return admin_globals(client, section=args.section), "Admin Globals"
    if cmd == "admin-logs":
        from dku_tool.admin import admin_logs

        return admin_logs(client, name=args.name, tail=args.tail), "Admin Logs"

    raise DkuToolError(f"Unknown subcommand '{cmd}'.", exit_code=2)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    cfg: ProfileConfig | None = None
    try:
        cfg = resolve_config(
            profile=args.profile,
            profiles_file=args.profiles_file,
            kb_root=args.kb_root,
            url=args.url,
            no_check_certificate=True if args.no_check_certificate else None,
        )
        result, title = _dispatch(args, cfg)
        _emit_output(result, args.format, title, cfg)
        return 0
    except ConfigError as exc:
        err = {"ok": False, "exit_code": 2, "error": str(exc)}
        sys.stderr.write(json.dumps(err, indent=2, ensure_ascii=False) + "\n")
        return 2
    except DkuToolError as exc:
        secrets = cfg.collected_secrets() if cfg else []
        err = redact_secrets(
            {"ok": False, "exit_code": exc.exit_code, "error": str(exc), "details": exc.details},
            secrets,
        )
        sys.stderr.write(json.dumps(err, indent=2, ensure_ascii=False, default=str) + "\n")
        return exc.exit_code
    except Exception as exc:  # noqa: BLE001
        secrets = cfg.collected_secrets() if cfg else []
        err = redact_secrets({"ok": False, "exit_code": 1, "error": str(exc)}, secrets)
        sys.stderr.write(json.dumps(err, indent=2, ensure_ascii=False) + "\n")
        return 1
