#!/usr/bin/env python3
"""Stdlib-only PreToolUse safety gate for Antigravity, Claude Code, and OpenAI Codex.

Reads PreToolUse JSON on stdin, auto-detects Antigravity (`toolCall.args.CommandLine`),
Claude Code (`tool_name == "Bash"`, `tool_input.command`), or OpenAI Codex
(`--dialect codex` / `turn_id` / `CODEX_*`), resolves `--plan` relative to
`payload["cwd"]`, and emits the matching hook decision JSON / exit code.
Zero third-party imports so startup stays <50 ms under sh -c / bash / cmd.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Any

READ_ONLY_SUBCOMMANDS = frozenset(
    {
        "discover",
        "auth-check",
        "project-digest",
        "inspect-object",
        "explain-sql-mode",
        "raw-get",
        "lineage",
        "sql-check",
        "audit-kb",
        "diff-plan",
        "bundle-inspect",
        "bundle-diff",
        "bundle-list",
        "deployer-status",
        "admin-users",
        "admin-connections",
        "admin-globals",
        "admin-logs",
    }
)

GLOBAL_VALUE_FLAGS = frozenset(
    {
        "--profile",
        "--profiles-file",
        "--kb-root",
        "--format",
        "--url",
    }
)
GLOBAL_BOOL_FLAGS = frozenset({"--no-check-certificate"})

PYTHON_ARG_OPTIONS = frozenset({"-W", "-X", "-Q", "--check-hash-based-pycs"})

RAW_MUTATING_PATTERNS = (
    ".save(",
    ".set_metadata(",
    ".set_variables(",
    ".update_variables(",
    ".set_schema(",
    ".set_table(",
    ".set_body(",
    ".set_name(",
    ".set_payload(",
    ".set_code(",
    ".set_definition(",
    ".set_definition_and_payload(",
    ".set_required_packages(",
    ".set_enabled(",
    ".set_single_version(",
    ".set_general_settings(",
    ".delete(",
    ".delete_exported_bundle(",
    ".delete_imported_bundle(",
    ".delete_users(",
    ".clear(",
    ".apply(",
    ".start(",
    ".run(",
    ".run_and_wait(",
    ".build(",
    ".abort(",
    ".create_dataset(",
    ".create_sql_table_dataset(",
    ".create_recipe(",
    ".create_scenario(",
    ".create_deployment(",
    ".create_project(",
    ".create_infra(",
    ".create_code_env(",
    ".create_user(",
    ".edit_users(",
    ".create_group(",
    ".create_connection(",
    ".create_zone(",
    ".move_to_zone(",
    ".new_managed_dataset(",
    ".preload_bundle(",
    ".activate_bundle(",
    ".import_bundle_from_archive(",
    ".import_bundle_from_stream(",
    ".export_bundle(",
    ".publish_bundle(",
    ".upload_bundle(",
    ".start_update(",
    ".update_packages(",
    ".update_from_git(",
    ".install_plugin_",
)

DECISION_RANK = {
    "allow": 0,
    "ask": 1,
    "force_ask": 2,
    "deny": 3,
}


def _strip_outer_quotes(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'"):
        return token[1:-1]
    return token


def _tokenize_segment(segment: str) -> list[str]:
    """Tokenize a shell command segment without eating Windows backslash paths."""
    try:
        tokens = shlex.split(segment, posix=False)
        return [_strip_outer_quotes(t) for t in tokens]
    except ValueError:
        return [t.strip("\"'") for t in segment.split() if t.strip()]


def _split_shell_segments(command_line: str) -> list[str]:
    """Split a command line on unquoted shell operators (&&, ||, ;, |, &)."""
    segments: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(command_line)
    while i < n:
        ch = command_line[i]
        if ch == "\\" and in_double and i + 1 < n:
            buf.append(ch)
            buf.append(command_line[i + 1])
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
            i += 1
            continue
        if not in_single and not in_double:
            if command_line[i : i + 2] in ("&&", "||"):
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf = []
                i += 2
                continue
            if ch in (";", "|", "&"):
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf = []
                i += 1
                continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    return segments


def _basename_lower(token: str) -> str:
    name = token.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if name.endswith(".exe"):
        name = name[:-4]
    return name


def _is_python_exe(token: str) -> bool:
    base = _basename_lower(token)
    return base == "py" or bool(re.fullmatch(r"python(\d+(\.\d+)*)?", base))


def _strip_env_assignments(tokens: list[str]) -> list[str]:
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tok):
            idx += 1
            continue
        if tok.lower() in ("env", "set"):
            idx += 1
            while idx < len(tokens) and tokens[idx].startswith("-"):
                if tokens[idx] in ("-u", "--unset") and idx + 1 < len(tokens):
                    idx += 2
                else:
                    idx += 1
            continue
        break
    return tokens[idx:]


def _extract_dku_subcommand_and_args(tokens: list[str]) -> tuple[str, list[str]] | None:
    """If tokens invoke dku-tool or python -m dku_tool, return (subcommand, remaining_args)."""
    tokens = _strip_env_assignments(tokens)
    if not tokens:
        return None

    head = _basename_lower(tokens[0])
    rest: list[str] | None = None

    if head in ("dku-tool", "dku_tool"):
        rest = tokens[1:]
    elif _is_python_exe(tokens[0]):
        idx = 1
        while idx < len(tokens):
            tok = tokens[idx]
            if tok == "-c" or tok.startswith("-c"):
                break
            if tok == "-m":
                if idx + 1 < len(tokens) and tokens[idx + 1] in ("dku_tool", "dku_tool.cli", "dku_tool.__main__"):
                    rest = tokens[idx + 2 :]
                break
            if tok in PYTHON_ARG_OPTIONS:
                idx += 2
                continue
            if tok.startswith("-"):
                idx += 1
                continue
            # Also treat direct script execution of dku_tool.py as dku-tool
            if _basename_lower(tok) in ("dku_tool.py",):
                rest = tokens[idx + 1 :]
                break
            break

    if rest is None:
        return None

    # Skip leading global options to locate subcommand while preserving all args for inspection
    subcommand = ""
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok in GLOBAL_BOOL_FLAGS or tok in ("-h", "--help", "--version"):
            i += 1
            continue
        if tok in GLOBAL_VALUE_FLAGS:
            i += 2
            continue
        if any(tok.startswith(f"{flag}=") for flag in GLOBAL_VALUE_FLAGS):
            i += 1
            continue
        if tok.startswith("-"):
            i += 1
            continue
        subcommand = tok
        break

    return subcommand, rest


def _get_flag_value(args: list[str], *flag_names: str) -> str | None:
    for i, tok in enumerate(args):
        if tok in flag_names and i + 1 < len(args):
            return args[i + 1]
        for fname in flag_names:
            prefix = f"{fname}="
            if tok.startswith(prefix):
                return _strip_outer_quotes(tok[len(prefix) :])
    return None


def _has_flag(args: list[str], *flag_names: str) -> bool:
    for tok in args:
        if tok in flag_names:
            return True
        for fname in flag_names:
            if tok.startswith(f"{fname}="):
                return True
    return False


def _evaluate_apply_plan(args: list[str], cwd: Path) -> dict[str, Any]:
    plan_arg = _get_flag_value(args, "--plan")
    if not plan_arg:
        return {
            "decision": "deny",
            "reason": "dku-tool apply-plan requires --plan <path>. Generate a diff-plan first.",
        }

    plan_path = Path(plan_arg)
    if not plan_path.is_absolute():
        plan_path = cwd / plan_path

    if not plan_path.exists():
        return {
            "decision": "deny",
            "reason": f"Plan file not found at '{plan_path}'. Run dku-tool diff-plan first.",
        }

    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {
            "decision": "deny",
            "reason": f"Plan file '{plan_path}' could not be parsed as JSON: {exc}",
        }

    if not isinstance(plan, dict) or "tier" not in plan:
        return {
            "decision": "deny",
            "reason": f"Plan file '{plan_path}' is missing required 'tier' field.",
        }

    tier = str(plan.get("tier", "")).upper()
    op = str(plan.get("op", "unknown"))
    target = str(plan.get("target", "unknown"))

    if tier == "T3":
        has_confirm = _has_flag(args, "--confirm-destructive", "--confirm")
        if not has_confirm:
            return {
                "decision": "deny",
                "reason": (
                    f"Tier 3 destructive/high-impact plan ({op} on {target}) requires explicit "
                    "--confirm-destructive <KEY>:<TARGET> (or --confirm) flag."
                ),
            }
        return {
            "decision": "force_ask",
            "reason": (
                f"Tier 3 Dataiku operation ({op} on {target}) requires explicit user confirmation "
                "and is never auto-cached."
            ),
        }

    if tier in ("T1", "T2"):
        return {
            "decision": "ask",
            "reason": f"Tier {tier} Dataiku mutation ({op} on {target}) requires user confirmation.",
        }

    return {
        "decision": "deny",
        "reason": f"Unrecognized plan tier '{tier}' in '{plan_path}'.",
    }


def _evaluate_dku_command(subcommand: str, args: list[str], cwd: Path) -> dict[str, Any]:
    if not subcommand or _has_flag(args, "-h", "--help"):
        return {"decision": "allow", "reason": "dku-tool help/usage inspection."}

    if subcommand in READ_ONLY_SUBCOMMANDS:
        return {"decision": "allow", "reason": f"Read-only or dry-run planning command '{subcommand}'."}

    if subcommand == "apply-plan":
        return _evaluate_apply_plan(args, cwd)

    is_dry_run = _has_flag(args, "--dry-run")
    is_execute = _has_flag(args, "--execute")

    if subcommand == "run-job":
        if is_dry_run and not is_execute:
            return {"decision": "allow", "reason": "run-job --dry-run is read-only."}
        mode = (_get_flag_value(args, "--mode") or "NON_RECURSIVE_FORCED_BUILD").upper()
        if is_execute and mode == "RECURSIVE_FORCED_BUILD":
            return {
                "decision": "force_ask",
                "reason": "run-job --execute with RECURSIVE_FORCED_BUILD rebuilds upstream datasets.",
            }
        return {
            "decision": "ask",
            "reason": f"run-job execution ({mode}) modifies DSS runtime/dataset state.",
        }

    if subcommand in ("bundle-export", "bundle-import"):
        if is_dry_run and not is_execute:
            return {"decision": "allow", "reason": f"{subcommand} --dry-run is read-only."}
        return {
            "decision": "ask",
            "reason": f"{subcommand} --execute modifies bundle state on DSS.",
        }

    if subcommand in ("bundle-activate", "deployer-update"):
        if is_dry_run and not is_execute:
            return {"decision": "allow", "reason": f"{subcommand} --dry-run is read-only."}
        if not is_execute:
            return {
                "decision": "ask",
                "reason": f"{subcommand} without --execute; confirm intent before proceeding.",
            }
        if not _has_flag(args, "--confirm", "--confirm-destructive"):
            return {
                "decision": "deny",
                "reason": f"{subcommand} --execute changes live production deployment state and requires --confirm <TARGET>.",
            }
        return {
            "decision": "force_ask",
            "reason": f"{subcommand} --execute modifies active deployment / bundle state (Tier 3).",
        }

    if subcommand == "admin-code-envs":
        action = (_get_flag_value(args, "--action") or "").lower()
        is_mut = _has_flag(args, "--update-packages") or action == "update-packages"
        if not is_mut or (is_dry_run and not is_execute):
            return {"decision": "allow", "reason": "Read-only or dry-run admin-code-envs check."}
        if not _has_flag(args, "--confirm"):
            return {
                "decision": "deny",
                "reason": "admin-code-envs update-packages --execute requires --confirm <ENV_NAME>.",
            }
        return {
            "decision": "force_ask",
            "reason": "admin-code-envs update-packages mutates shared platform code environment.",
        }

    if subcommand == "admin-plugins":
        action = (_get_flag_value(args, "--action") or "").lower()
        is_mut = _has_flag(args, "--update-from-git") or action == "update-from-git"
        if not is_mut or (is_dry_run and not is_execute):
            return {"decision": "allow", "reason": "Read-only or dry-run admin-plugins check."}
        if not _has_flag(args, "--confirm"):
            return {
                "decision": "deny",
                "reason": "admin-plugins update-from-git --execute requires --confirm <PLUGIN_ID>.",
            }
        return {
            "decision": "force_ask",
            "reason": "admin-plugins update-from-git mutates platform plugin installation.",
        }

    return {
        "decision": "ask",
        "reason": f"Unclassified dku-tool subcommand '{subcommand}' requires confirmation.",
    }


def _evaluate_inline_python(tokens: list[str], raw_segment: str) -> dict[str, Any] | None:
    tokens = _strip_env_assignments(tokens)
    if not tokens or not _is_python_exe(tokens[0]):
        return None
    has_dash_c = any(tok == "-c" or tok.startswith("-c") for tok in tokens[1:])
    if not has_dash_c:
        return None

    lowered = raw_segment.lower()
    if "dataikuapi" not in lowered and "dssclient" not in lowered:
        return None

    matched = [pat for pat in RAW_MUTATING_PATTERNS if pat in raw_segment]
    if matched:
        return {
            "decision": "deny",
            "reason": (
                "Direct inline python -c dataikuapi mutation detected "
                f"({', '.join(matched[:3])}). Use `dku-tool diff-plan` and `dku-tool apply-plan` "
                "(or `run-job` / `bundle-*` / `admin-*`) so snapshot locks and invariants apply."
            ),
        }
    return None


def evaluate_command_line(command_line: str, cwd: str | Path = ".") -> dict[str, Any]:
    """Evaluate a shell CommandLine and return a PreToolUse decision dict."""
    if not command_line.strip():
        return {"decision": "allow", "reason": "Empty command."}

    cwd_path = Path(cwd)
    best: dict[str, Any] | None = None

    for segment in _split_shell_segments(command_line):
        tokens = _tokenize_segment(segment)
        if not tokens:
            continue

        extracted = _extract_dku_subcommand_and_args(tokens)
        if extracted is not None:
            subcmd, args = extracted
            res = _evaluate_dku_command(subcmd, args, cwd_path)
        else:
            inline_res = _evaluate_inline_python(tokens, segment)
            res = (
                inline_res
                if inline_res is not None
                else {"decision": "allow", "reason": "Non-Dataiku command allowed."}
            )

        if best is None or DECISION_RANK[res["decision"]] > DECISION_RANK[best["decision"]] or (
            extracted is not None and best["decision"] == "allow" and res["decision"] == "allow"
        ):
            best = res

    return best or {"decision": "allow", "reason": "Empty command."}


def _format_claude_output(decision: str, reason: str) -> dict[str, Any]:
    mapped = "ask" if decision == "force_ask" else decision
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": mapped,
            "permissionDecisionReason": reason,
        }
    }


def _format_codex_outcome(decision: str, reason: str) -> tuple[int, dict[str, Any] | None, str | None]:
    """Map internal decision to Codex PreToolUse contract (allow=exit 0 JSON, deny=exit 2 + stderr).

    Codex PreToolUse does not support returning permissionDecision='ask'; structurally invalid
    or unconfirmed mutations remain hard-blocked (exit 2), while flag-verified operations
    pass to Codex's approval policy and AGENTS.md confirmation guardrails.
    """
    if decision == "deny":
        return 2, None, reason
    codex_reason = reason
    if decision in ("ask", "force_ask"):
        codex_reason = (
            f"{reason} (Verified plan/confirmation flags; ensure explicit user approval per AGENTS.md.)"
        )
    return (
        0,
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "permissionDecisionReason": codex_reason,
            }
        },
        None,
    )


def _detect_dialect(payload: dict[str, Any] | None, requested: str = "auto") -> str:
    if requested in ("antigravity", "claude", "codex"):
        return requested
    is_claude_env = "CLAUDE_PLUGIN_ROOT" in os.environ or "CLAUDE_PROJECT_DIR" in os.environ
    is_codex_env = bool(os.environ.get("CODEX_THREAD_ID")) and not is_claude_env

    if payload is None:
        if is_claude_env:
            return "claude"
        if is_codex_env:
            return "codex"
        return "antigravity"

    if "toolCall" in payload:
        return "antigravity"
    if "turn_id" in payload and not is_claude_env:
        return "codex"
    if is_codex_env and ("tool_name" in payload or "tool_input" in payload):
        return "codex"
    if "tool_name" in payload or "tool_input" in payload or is_claude_env:
        return "claude"
    return "antigravity"


def evaluate_payload(payload: dict[str, Any], *, dialect: str = "auto") -> dict[str, Any]:
    """Evaluate an Antigravity, Claude Code, or Codex PreToolUse stdin payload."""
    cwd = payload.get("cwd") or "."
    resolved_dialect = _detect_dialect(payload, requested=dialect)

    if resolved_dialect in ("claude", "codex"):
        tool_name = str(payload.get("tool_name", ""))
        if tool_name and tool_name != "Bash":
            return _format_claude_output("allow", f"Tool '{tool_name}' is not gated by command hook.")
        tool_input = payload.get("tool_input") or {}
        cmd = tool_input.get("command") or ""
        res = evaluate_command_line(str(cmd), cwd=cwd)
        if resolved_dialect == "codex":
            _, codex_json, codex_err = _format_codex_outcome(res["decision"], res["reason"])
            if codex_json is not None:
                return codex_json
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": codex_err or res["reason"],
                }
            }
        return _format_claude_output(res["decision"], res["reason"])

    tool_call = payload.get("toolCall") or {}
    tool_name = str(tool_call.get("name", ""))
    if tool_name and tool_name != "run_command":
        return {"decision": "allow", "reason": f"Tool '{tool_name}' is not gated by command hook."}

    args = tool_call.get("args") or {}
    cmd = args.get("CommandLine") or args.get("commandLine") or args.get("command") or ""
    return evaluate_command_line(str(cmd), cwd=cwd)


def _parse_cli_dialect(argv: list[str]) -> str:
    for idx, tok in enumerate(argv):
        if tok == "--dialect" and idx + 1 < len(argv):
            val = argv[idx + 1].lower()
            if val in ("auto", "antigravity", "claude", "codex"):
                return val
        elif tok.startswith("--dialect="):
            val = tok.split("=", 1)[1].lower()
            if val in ("auto", "antigravity", "claude", "codex"):
                return val
    return "auto"


def main(argv: list[str] | None = None) -> int:
    requested_dialect = _parse_cli_dialect(sys.argv[1:] if argv is None else argv)
    raw = sys.stdin.read()

    if not raw.strip():
        resolved = _detect_dialect(None, requested=requested_dialect)
        if resolved in ("claude", "codex"):
            print(json.dumps(_format_claude_output("allow", "Empty hook payload.")))
        else:
            print(json.dumps({"decision": "allow", "reason": "Empty hook payload."}))
        return 0

    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("Payload must be a JSON object.")
    except Exception as exc:  # noqa: BLE001
        msg = f"hook_gate failed to parse stdin payload safely: {exc}"
        resolved = _detect_dialect(None, requested=requested_dialect)
        if resolved == "codex":
            print(msg, file=sys.stderr)
            return 2
        if resolved == "claude":
            print(json.dumps(_format_claude_output("ask", msg)))
        else:
            print(json.dumps({"decision": "ask", "reason": msg}))
        return 0

    resolved = _detect_dialect(payload, requested=requested_dialect)
    if resolved == "codex":
        tool_name = str(payload.get("tool_name", ""))
        if tool_name and tool_name != "Bash":
            print(json.dumps(_format_claude_output("allow", f"Tool '{tool_name}' is not gated by command hook.")))
            return 0
        cwd = payload.get("cwd") or "."
        tool_input = payload.get("tool_input") or {}
        cmd = tool_input.get("command") or ""
        res = evaluate_command_line(str(cmd), cwd=cwd)
        rc, codex_json, codex_err = _format_codex_outcome(res["decision"], res["reason"])
        if rc != 0:
            print(codex_err or res["reason"], file=sys.stderr)
            return rc
        print(json.dumps(codex_json))
        return 0

    result = evaluate_payload(payload, dialect=resolved)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
