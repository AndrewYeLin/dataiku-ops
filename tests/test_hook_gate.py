"""Unit tests for stdlib-only Antigravity, Claude Code, and Codex PreToolUse hook_gate.py."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

HOOK_DIR = str(Path(__file__).resolve().parents[1] / "skills" / "dataiku-ops" / "scripts")
if HOOK_DIR not in sys.path:
    sys.path.insert(0, HOOK_DIR)

import hook_gate  # noqa: E402


class TestHookGate(unittest.TestCase):
    def _eval(self, cmd: str, cwd: str | Path = ".") -> dict:
        payload = {
            "toolCall": {"id": "t1", "name": "run_command", "args": {"CommandLine": cmd}},
            "cwd": str(cwd),
        }
        return hook_gate.evaluate_payload(payload)

    def _eval_claude(self, tool_name: str, command: str = "", cwd: str | Path = ".") -> dict:
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": tool_name,
            "tool_input": {"command": command} if tool_name == "Bash" else {"file_path": "/tmp/x"},
            "cwd": str(cwd),
        }
        return hook_gate.evaluate_payload(payload)

    def test_allows_tier0_and_dry_runs(self) -> None:
        for cmd in (
            "dku-tool discover --query churn",
            "python -m dku_tool --profile dev explain-sql-mode --project FIN --dataset DS1",
            "dku-tool bundle-inspect --archive bundle.zip",
            "dku-tool diff-plan --project FIN --op set-sql-payload --target r1 --out plan.json",
            "dku-tool run-job --project FIN --target ds1 --kind dataset --dry-run",
            "dku-tool admin-code-envs --name py311 --update-packages --dry-run",
            "git status",
        ):
            res = self._eval(cmd)
            self.assertEqual(res["decision"], "allow", msg=f"Expected allow for {cmd}: {res}")

    def test_apply_plan_resolves_relative_to_payload_cwd_by_tier(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            (cwd / "sub").mkdir()
            (cwd / "sub" / "t1.json").write_text(json.dumps({"tier": "T1", "op": "patch-metadata", "target": "ds1"}))
            (cwd / "t2.json").write_text(json.dumps({"tier": "T2", "op": "set-sql-payload", "target": "r1"}))
            (cwd / "t3.json").write_text(json.dumps({"tier": "T3", "op": "delete-dataset", "target": "ds1"}))

            # Missing plan file -> deny
            self.assertEqual(self._eval("dku-tool apply-plan --plan missing.json", cwd)["decision"], "deny")

            # T1 / T2 -> ask (supports relative POSIX & backslash paths and quoted --plan=...)
            self.assertEqual(self._eval("dku-tool apply-plan --plan sub/t1.json", cwd)["decision"], "ask")
            self.assertEqual(self._eval('dku-tool apply-plan --plan="sub/t1.json"', cwd)["decision"], "ask")
            self.assertEqual(self._eval(r"dku-tool apply-plan --plan sub\t1.json", cwd)["decision"], "ask")
            self.assertEqual(self._eval("python3 -m dku_tool apply-plan --plan t2.json", cwd)["decision"], "ask")

            # T3 without confirm -> deny; with confirm -> force_ask
            self.assertEqual(self._eval("dku-tool apply-plan --plan t3.json", cwd)["decision"], "deny")
            self.assertEqual(
                self._eval("dku-tool apply-plan --plan t3.json --confirm-destructive FIN:ds1", cwd)["decision"],
                "force_ask",
            )

    def test_gates_deployer_admin_and_run_job_execute(self) -> None:
        self.assertEqual(self._eval("dku-tool run-job --project P --target D --kind dataset --execute")["decision"], "ask")
        self.assertEqual(
            self._eval(
                "dku-tool run-job --project P --target D --kind dataset --mode RECURSIVE_FORCED_BUILD --execute"
            )["decision"],
            "force_ask",
        )
        self.assertEqual(self._eval("dku-tool bundle-export --project P --bundle-id b1 --execute")["decision"], "ask")
        self.assertEqual(self._eval("dku-tool bundle-activate --project P --bundle-id b1 --execute")["decision"], "deny")
        self.assertEqual(
            self._eval("dku-tool bundle-activate --project P --bundle-id b1 --execute --confirm P:b1")["decision"],
            "force_ask",
        )
        self.assertEqual(
            self._eval("dku-tool deployer-update --deployment dep1 --execute --confirm dep1")["decision"],
            "force_ask",
        )
        self.assertEqual(
            self._eval("dku-tool admin-code-envs --name py311 --update-packages --execute")["decision"],
            "deny",
        )
        self.assertEqual(
            self._eval("dku-tool admin-code-envs --name py311 --update-packages --execute --confirm py311")["decision"],
            "force_ask",
        )

    def test_blocks_inline_python_raw_dataikuapi_mutations_but_allows_reads(self) -> None:
        for mutate_cmd in (
            'python -c "import dataikuapi; c=dataikuapi.DSSClient(u,k); c.get_project(\'P\').get_dataset(\'D\').delete()"',
            'python -c "import dataikuapi; ds.set_schema({})"',
            'python -c "import dataikuapi; ds.get_settings().set_table(\'c\',\'s\',\'t\')"',
            'python -c "import dataikuapi; pd.create_deployment(\'d\',\'P\',\'i\',\'v1\')"',
            'python -c "import dataikuapi; p.preload_bundle(\'v1\')"',
            'python -c "import dataikuapi; sc.run()"',
            'python -c "import dataikuapi; b.start()"',
            'python -c "import dataikuapi; p.delete_exported_bundle(\'v1\')"',
        ):
            self.assertEqual(self._eval(mutate_cmd)["decision"], "deny", msg=f"Should deny: {mutate_cmd}")

        read_cmd = 'python -c "import dataikuapi; c=dataikuapi.DSSClient(u,k); print(c.list_project_keys())"'
        self.assertEqual(self._eval(read_cmd)["decision"], "allow")

    def test_python_arg_flags_before_module_do_not_bypass_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            (cwd / "t3.json").write_text(json.dumps({"tier": "T3", "op": "delete-dataset", "target": "ds1"}))
            for cmd in (
                "python -W ignore -m dku_tool apply-plan --plan t3.json",
                "python -X utf8 -W ignore -m dku_tool.cli apply-plan --plan t3.json",
                "py -3 -W default -m dku_tool apply-plan --plan t3.json --confirm-destructive FIN:ds1",
            ):
                res = self._eval(cmd, cwd)
                self.assertIn(res["decision"], ("deny", "force_ask"), msg=f"Bypassed gate for {cmd}: {res}")
                if "--confirm-destructive" in cmd:
                    self.assertEqual(res["decision"], "force_ask")
                else:
                    self.assertEqual(res["decision"], "deny")

    def test_compound_command_picks_strictest_decision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            (cwd / "t3.json").write_text(json.dumps({"tier": "T3", "op": "delete-dataset", "target": "ds1"}))
            cmd = "echo hello && dku-tool apply-plan --plan t3.json --confirm-destructive P:ds1"
            self.assertEqual(self._eval(cmd, cwd)["decision"], "force_ask")

    def test_claude_code_pretooluse_protocol(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            (cwd / "t2.json").write_text(json.dumps({"tier": "T2", "op": "set-sql-payload", "target": "r1"}))
            (cwd / "t3.json").write_text(json.dumps({"tier": "T3", "op": "delete-dataset", "target": "ds1"}))

            # Non-Bash tools are auto-allowed
            for tool_name in ("Read", "Grep", "Glob", "Edit"):
                res = self._eval_claude(tool_name, cwd=cwd)
                out = res["hookSpecificOutput"]
                self.assertEqual(out["hookEventName"], "PreToolUse")
                self.assertEqual(out["permissionDecision"], "allow")

            # Bash Tier 0 allow
            res_allow = self._eval_claude("Bash", "python3 -m dku_tool discover --query churn", cwd=cwd)
            self.assertEqual(res_allow["hookSpecificOutput"]["permissionDecision"], "allow")

            # Bash Tier 2 ask
            res_ask = self._eval_claude("Bash", "env DKU_PROFILE=dev dku-tool apply-plan --plan t2.json", cwd=cwd)
            self.assertEqual(res_ask["hookSpecificOutput"]["permissionDecision"], "ask")

            # Bash Tier 3 force_ask maps to Claude Code "ask"; missing confirm -> "deny"
            res_deny = self._eval_claude("Bash", "python3 -W ignore -m dku_tool apply-plan --plan t3.json", cwd=cwd)
            self.assertEqual(res_deny["hookSpecificOutput"]["permissionDecision"], "deny")

            res_t3_ask = self._eval_claude(
                "Bash",
                "python3 -W ignore -m dku_tool apply-plan --plan t3.json --confirm-destructive FIN:ds1",
                cwd=cwd,
            )
            self.assertEqual(res_t3_ask["hookSpecificOutput"]["permissionDecision"], "ask")

            # Inline python3 -c raw mutation -> deny
            res_inline = self._eval_claude(
                "Bash",
                "python3 -c 'import dataikuapi; ds.set_schema({})'",
                cwd=cwd,
            )
            self.assertEqual(res_inline["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_codex_pretooluse_dialect_never_emits_ask(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            (cwd / "t2.json").write_text(json.dumps({"tier": "T2", "op": "set-sql-payload", "target": "r1"}))
            (cwd / "t3.json").write_text(json.dumps({"tier": "T3", "op": "delete-dataset", "target": "ds1"}))

            # Auto-detects Codex via turn_id when CLAUDE_* env vars are absent
            codex_t2 = {
                "hook_event_name": "PreToolUse",
                "turn_id": "turn_123",
                "tool_name": "Bash",
                "tool_input": {"command": "dku-tool apply-plan --plan t2.json"},
                "cwd": str(cwd),
            }
            res_t2 = hook_gate.evaluate_payload(codex_t2)
            self.assertEqual(res_t2["hookSpecificOutput"]["permissionDecision"], "allow")
            self.assertIn("AGENTS.md", res_t2["hookSpecificOutput"]["permissionDecisionReason"])

            # Tier 3 without --confirm -> deny (and _format_codex_outcome returns exit code 2)
            codex_t3_missing = {
                "hook_event_name": "PreToolUse",
                "turn_id": "turn_124",
                "tool_name": "Bash",
                "tool_input": {"command": "dku-tool apply-plan --plan t3.json"},
                "cwd": str(cwd),
            }
            res_t3_deny = hook_gate.evaluate_payload(codex_t3_missing)
            self.assertEqual(res_t3_deny["hookSpecificOutput"]["permissionDecision"], "deny")
            rc, payload_out, stderr_msg = hook_gate._format_codex_outcome("deny", "Missing confirm")
            self.assertEqual(rc, 2)
            self.assertIsNone(payload_out)
            self.assertEqual(stderr_msg, "Missing confirm")

            # Non-Bash tools (e.g. apply_patch) auto-allow cleanly
            res_patch = hook_gate.evaluate_payload(
                {"hook_event_name": "PreToolUse", "turn_id": "turn_125", "tool_name": "apply_patch", "tool_input": {}, "cwd": str(cwd)}
            )
            self.assertEqual(res_patch["hookSpecificOutput"]["permissionDecision"], "allow")


if __name__ == "__main__":
    unittest.main()
