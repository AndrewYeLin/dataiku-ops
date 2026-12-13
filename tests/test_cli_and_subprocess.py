"""CLI argument parsing and subprocess tests (including hook_gate.py stdin/stdout contract)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import tests  # noqa: F401
from dku_tool.cli import _build_parser, main
from tests.test_deployer_and_admin import _make_bundle_zip
from tests.test_introspect_and_mutate import _build_fixture_client

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOK_SCRIPT = REPO_ROOT / "skills" / "dataiku-ops" / "scripts" / "hook_gate.py"


class TestCLIAndSubprocess(unittest.TestCase):
    def test_global_flags_accepted_before_and_after_subcommand(self) -> None:
        parser = _build_parser()
        a1 = parser.parse_args(["--profile", "automation", "--format", "md", "discover", "--query", "fin"])
        a2 = parser.parse_args(["discover", "--query", "fin", "--profile", "automation", "--format", "md"])
        self.assertEqual(a1.profile, "automation")
        self.assertEqual(a1.format, "md")
        self.assertEqual(a2.profile, "automation")
        self.assertEqual(a2.format, "md")

        # Verify uppercase --lang PYTHON / R works on admin-code-envs
        a_upper = parser.parse_args(["admin-code-envs", "--lang", "PYTHON", "--name", "py311"])
        self.assertEqual(a_upper.lang, "python")
        a_r = parser.parse_args(["admin-code-envs", "--lang", "R", "--name", "r4"])
        self.assertEqual(a_r.lang, "r")

    def test_cli_main_json_and_md_output_redacts_secrets(self) -> None:
        fake_client = _build_fixture_client()
        env_patch = {
            "DKU_DSS_URL": "https://dss.example.com",
            "DKU_API_KEY": "super-secret-api-key-9999",
        }
        with patch.dict(os.environ, env_patch, clear=False), patch(
            "dku_tool.cli.create_dss_client", return_value=fake_client
        ):
            from io import StringIO

            buf_json = StringIO()
            with patch("sys.stdout", buf_json):
                rc = main(["auth-check"])
            self.assertEqual(rc, 0)
            out_json = buf_json.getvalue()
            self.assertNotIn("super-secret-api-key-9999", out_json)
            parsed = json.loads(out_json)
            self.assertEqual(parsed["instance"]["node_type"], "DESIGN")
            self.assertEqual(parsed["instance"]["dss_version"], "13.2.1")

            buf_md = StringIO()
            with patch("sys.stdout", buf_md):
                rc_md = main(["--format", "md", "project-digest", "--project", "FIN_CORE"])
            self.assertEqual(rc_md, 0)
            self.assertIn("# Project Digest: FIN_CORE", buf_md.getvalue())

            with tempfile.TemporaryDirectory() as tmp:
                plan_path = Path(tmp) / "schema_plan.json"
                buf_ps = StringIO()
                with patch("sys.stdout", buf_ps):
                    rc_ps = main(
                        [
                            "diff-plan",
                            "--project",
                            "FIN_CORE",
                            "--op",
                            "patch-schema",
                            "--target",
                            "EXT_USERS_TABLE",
                            "--set",
                            "column=old_col",
                            "--set",
                            "maxLength=255",
                            "--out",
                            str(plan_path),
                        ]
                    )
                self.assertEqual(rc_ps, 0)
                ps_out = json.loads(buf_ps.getvalue())
                self.assertEqual(ps_out["diff"]["columns"][0]["changes"]["maxLength"]["after"], 255)

    def test_hook_gate_subprocess_stdin_stdout_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            (cwd / "plan.json").write_text(json.dumps({"tier": "T2", "op": "set-sql-payload", "target": "r1"}))
            payload = {
                "hookEventName": "PreToolUse",
                "cwd": str(cwd),
                "toolCall": {
                    "id": "call_1",
                    "name": "run_command",
                    "args": {"CommandLine": "python -m dku_tool apply-plan --plan plan.json"},
                },
            }
            proc = subprocess.run(
                [sys.executable, str(HOOK_SCRIPT)],
                input=json.dumps(payload),
                text=True,
                capture_output=True,
                cwd=str(REPO_ROOT),
                timeout=5,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            out = json.loads(proc.stdout)
            self.assertEqual(out["decision"], "ask")

            # Claude Code PreToolUse subprocess contract
            claude_payload = {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "dku-tool bundle-activate --project P --bundle-id b1 --execute --confirm P:b1"},
                "cwd": str(cwd),
            }
            proc_cc = subprocess.run(
                [sys.executable, str(HOOK_SCRIPT)],
                input=json.dumps(claude_payload),
                text=True,
                capture_output=True,
                cwd=str(REPO_ROOT),
                timeout=5,
                check=False,
            )
            self.assertEqual(proc_cc.returncode, 0, msg=proc_cc.stderr)
            out_cc = json.loads(proc_cc.stdout)
            self.assertEqual(out_cc["hookSpecificOutput"]["hookEventName"], "PreToolUse")
            self.assertEqual(out_cc["hookSpecificOutput"]["permissionDecision"], "ask")

            # Codex PreToolUse subprocess contract (--dialect codex):
            # Missing --confirm -> exit code 2 + stderr reason; flag-verified T3 -> exit 0 + allow
            codex_deny_payload = {
                "hook_event_name": "PreToolUse",
                "turn_id": "turn_99",
                "tool_name": "Bash",
                "tool_input": {"command": "dku-tool bundle-activate --project P --bundle-id b1 --execute"},
                "cwd": str(cwd),
            }
            proc_cx_deny = subprocess.run(
                [sys.executable, str(HOOK_SCRIPT), "--dialect", "codex"],
                input=json.dumps(codex_deny_payload),
                text=True,
                capture_output=True,
                cwd=str(REPO_ROOT),
                timeout=5,
                check=False,
            )
            self.assertEqual(proc_cx_deny.returncode, 2)
            self.assertIn("--confirm", proc_cx_deny.stderr)

            codex_ok_payload = {
                "hook_event_name": "PreToolUse",
                "turn_id": "turn_100",
                "tool_name": "Bash",
                "tool_input": {"command": "dku-tool bundle-activate --project P --bundle-id b1 --execute --confirm P:b1"},
                "cwd": str(cwd),
            }
            proc_cx_ok = subprocess.run(
                [sys.executable, str(HOOK_SCRIPT), "--dialect", "codex"],
                input=json.dumps(codex_ok_payload),
                text=True,
                capture_output=True,
                cwd=str(REPO_ROOT),
                timeout=5,
                check=False,
            )
            self.assertEqual(proc_cx_ok.returncode, 0, msg=proc_cx_ok.stderr)
            out_cx = json.loads(proc_cx_ok.stdout)
            self.assertEqual(out_cx["hookSpecificOutput"]["permissionDecision"], "allow")

    def test_python_m_dku_tool_help_subprocess(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT / "src")
        proc = subprocess.run(
            [sys.executable, "-m", "dku_tool", "--help"],
            text=True,
            capture_output=True,
            cwd=str(REPO_ROOT),
            env=env,
            timeout=5,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("bundle-inspect", proc.stdout)
        self.assertIn("admin-users", proc.stdout)

    def test_offline_bundle_inspect_runs_without_credentials_or_dataikuapi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            z = _make_bundle_zip(Path(tmp) / "offline.zip", bundle_id="v99")
            env = {k: v for k, v in os.environ.items() if not k.startswith("DKU_")}
            env["PYTHONPATH"] = str(REPO_ROOT / "src")
            proc = subprocess.run(
                [sys.executable, "-m", "dku_tool", "bundle-inspect", "--bundle-zip", str(z)],
                text=True,
                capture_output=True,
                cwd=str(REPO_ROOT),
                env=env,
                timeout=5,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            parsed = json.loads(proc.stdout)
            self.assertTrue(parsed["offline"])
            self.assertEqual(parsed["bundleId"], "v99")


if __name__ == "__main__":
    unittest.main()
