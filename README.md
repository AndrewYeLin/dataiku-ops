# Dataiku Ops (`dataiku-ops`)

Portable Skill, Plugin (Claude Code + Antigravity), Codex bundle (`.agents/skills/` + `AGENTS.md` + `.codex/hooks.json`), Knowledge Base framework, and `dku-tool` CLI for inspecting, diagnosing, deploying, and safely modifying heterogeneous Dataiku DSS projects across **P0 (Introspection)**, **P1 (Guardrailed Mutations)**, **P2 (Deployer & Offline `.zip` Bundles)**, and **P3 (Platform Admin)** using **Personal API Keys**.

---

## 1. Install `dku-tool` on Linux

Requires Python `>=3.10`.

### Option A: Editable install into a virtual environment (Recommended)

```bash
cd /path/to/dataiku-ops
python3 -m venv .venv
source .venv/bin/activate

# Core offline mode (bundle-inspect, bundle-diff, diff-plan, tests) has zero dependencies:
pip install -e .

# Full live DSS + YAML support:
pip install -e ".[all]"
```

Verify the CWD-independent console entrypoint:

```bash
dku-tool --help
```

### Option B: Zero-install invocation (offline / dev)

```bash
export PYTHONPATH="/path/to/dataiku-ops/src"
python3 -m dku_tool --help
```

Run the test suite (zero external packages required):

```bash
cd /path/to/dataiku-ops
python3 -m unittest discover -s tests -v
```

---

## 2. Configure Multi-Profile Personal API Keys

**Personal API Keys** impersonate your DSS user account (preserving Git blame, `versionTag`, and group-based connection security). Never commit API keys to Git.

Create `$HOME/.config/dataiku-ops/profiles.yaml` (or set `$DKU_PROFILES_FILE` / `--profiles-file`):

```yaml
default_profile: dev

profiles:
  dev:
    url: https://dss-dev.example.com
    api_key_env: DKU_API_KEY_DEV          # recommended: read secret from env var
    no_check_certificate: false
  staging:
    url: https://dss-staging.example.com
    api_key_env: DKU_API_KEY_STAGING
    no_check_certificate: false
  prod:
    url: https://dss-prod.example.com
    api_key_env: DKU_API_KEY_PROD
    no_check_certificate: false
```

Profile keys (`dev`, `staging`, `prod`, etc.) are completely user-defined aliases matching your environments. `dku-tool` determines the actual DSS node role (`DESIGN`, `AUTOMATION`, `DEPLOYER`) dynamically via `client.get_instance_info()`, independent of profile names.

You can also store `api_key: dkuaps-...` directly in a local `0600`-permissioned `profiles.yaml` or override via environment variables:
- `DKU_PROFILES_FILE` — path to `profiles.yaml` (defaults to `$HOME/.config/dataiku-ops/profiles.yaml`)
- `DKU_PROFILE` — active profile name (overridden by `--profile <NAME>`)
- `DKU_DSS_URL` / `DKU_API_KEY` — direct single-target override
- `DKU_<PROFILE>_URL` / `DKU_<PROFILE>_API_KEY` — per-profile env overrides derived from your profile name (e.g., `DKU_DEV_API_KEY`)

Verify active node role and identity before running changes:

```bash
dku-tool auth-check --profile dev --format md
```

> **Personal API Key & DSS Version Note**: Admin endpoints (`admin-*`) and connection capability flags (`allowWrite`) degrade cleanly with HTTP `403` when using non-admin Personal API Keys. The core skill targets **DSS 14 (`/latest/`)** with zero overhead; when targeting DSS `11`–`13`, `auth-check` and `project-digest` emit a conditional `version_delta` pointer (`references/versions/dss-{11,12,13}.md`), and `dku-tool` gates unsupported APIs (e.g., Data Quality Rules on `< 12.6`).

---

## 3. Configure `DKU_KB_ROOT` (Decoupled Rationale Knowledge Base)

Keep team vocabulary, global invariants, and project ADRs outside the plugin folder so all 30–100+ projects share one versioned KB across any workspace:

```bash
mkdir -p "$HOME/dataiku-kb/projects"
cp /path/to/dataiku-ops/skills/dataiku-ops/resources/kb-templates/CONTEXT.md "$HOME/dataiku-kb/CONTEXT.md"
cp /path/to/dataiku-ops/skills/dataiku-ops/resources/kb-templates/global-invariants.yaml "$HOME/dataiku-kb/global-invariants.yaml"

export DKU_KB_ROOT="$HOME/dataiku-kb"
```

- Projects without a folder under `$DKU_KB_ROOT/projects/<KEY>/` work immediately (**cold-start mode**) using `global-invariants.yaml` plus live Dataiku `shortDesc`, `description`, `tags`, `custom.kv`, and `DSSWiki`.
- Add `$DKU_KB_ROOT/projects/<KEY>/invariants.yaml` and `adr/NNNN-*.md` lazily only for critical projects and decisions passing the 3-question ADR filter.
- **Pluggable Team Subtrees (`$DKU_KB_ROOT/trees/index.yaml`)**: Keep team-specific workflow conventions (such as external orchestrator/CI `${var}` variable injection or environment-specific SQL cleanup) out of `CONTEXT.md` by placing modular YAML subtrees under `$DKU_KB_ROOT/trees/`. Starter templates live in `skills/dataiku-ops/resources/kb-templates/trees/`; copy them to `$DKU_KB_ROOT/trees/` only if your team uses those conventions. When `dku-tool` detects matching runtime patterns (`detected_signals`), it emits `matched_team_trees` pointers so the agent loads only the relevant team subtree on demand.

---

## 4. Deploy on Linux (Claude Code, Antigravity & OpenAI Codex)

### A. Claude Code

1. **Mount as a Skill only** (`~/.claude/skills/`):

   ```bash
   mkdir -p ~/.claude/skills
   ln -s /path/to/dataiku-ops/skills/dataiku-ops ~/.claude/skills/dataiku-ops
   ```

2. **Or load as a Full Claude Code Plugin** (enables `.claude-plugin/plugin.json`, `hooks/hooks.json` `Bash` `PreToolUse` gate, `CLAUDE.md`, and the bundled skill):

   ```bash
   # Test or run for a session:
   claude --plugin-dir /path/to/dataiku-ops

   # Or install/link into a local plugin marketplace / ~/.claude/plugins/
   ```

   Claude Code executes `hooks/hooks.json` via `python3 "${CLAUDE_PLUGIN_ROOT}/skills/dataiku-ops/scripts/hook_gate.py"` on `Bash` tool calls.

### B. Antigravity

1. **Mount as a Standalone Skill** (`~/.agents/skills/` or `~/.gemini/config/skills/`):

   ```bash
   mkdir -p ~/.gemini/config/skills
   ln -s /path/to/dataiku-ops/skills/dataiku-ops ~/.gemini/config/skills/dataiku-ops
   ```

2. **Or mount as a Full Antigravity Plugin** (enables `plugin.json`, `rules/AGENTS.md`, and root `hooks.json` `run_command` `PreToolUse` gate):

   ```bash
   mkdir -p ~/.gemini/config/plugins
   ln -s /path/to/dataiku-ops ~/.gemini/config/plugins/dataiku-ops
   ```

   Or register in a repository's `.agents/plugins.json`:

   ```json
   {
     "entries": [
       { "path": "/path/to/plugins-parent-dir", "include_only": ["dataiku-ops"] }
     ]
   }
   ```

> **Hook Runtime Prerequisite**: Ensure both `dku-tool` and `python3` (`>=3.10`) are available on `PATH` in the agent's shell environment (`hook_gate.py` uses Python stdlib only and runs in `<50 ms`).

### C. OpenAI Codex (CLI / Desktop / IDE)

1. **Mount as a User-Global or Project Skill** (`~/.agents/skills/` or `<repo>/.agents/skills/`):

   ```bash
   mkdir -p ~/.agents/skills
   ln -s /path/to/dataiku-ops/skills/dataiku-ops ~/.agents/skills/dataiku-ops
   ```

2. **Project Rules (`AGENTS.md`)**: Repository root [AGENTS.md](AGENTS.md) is loaded automatically by Codex at session start (for user-global rules across all repos, append or link it into `~/.codex/AGENTS.md`).

3. **Optional PreToolUse Guardrail (`.codex/hooks.json`)**:
   - This repository ships [`.codex/hooks.json`](.codex/hooks.json), invoking `python3 ./skills/dataiku-ops/scripts/hook_gate.py --dialect codex` on `Bash`.
   - Enable hooks in `~/.codex/config.toml` and mark the repository as trusted:
     ```toml
     [features]
     hooks = true
     ```
   - Because Codex `PreToolUse` supports `allow` and `deny` (`exit 2` + `stderr`) rather than interactive `ask`, `--dialect codex` hard-blocks (`exit 2`) missing `--plan` files, missing `--confirm` / `--confirm-destructive` flags on Tier-3 commands, and raw mutating `python -c` `dataikuapi` scripts, while leaving final interactive confirmation to Codex's approval policy and `AGENTS.md`.

---

## 5. Quick Command Reference

```bash
# Offline bundle .zip inspection & release diff (no DSS connection required)
dku-tool bundle-inspect --bundle-zip ./MY_PROJ_v12.zip --format md
dku-tool bundle-diff --old-zip ./MY_PROJ_v11.zip --new-zip ./MY_PROJ_v12.zip --format md

# Live discovery & 4-layer SQL/virtualization diagnosis
dku-tool discover --query "ledger" --profile dev
dku-tool explain-sql-mode --project FIN_CORE --dataset CORE_LEDGER_LINES --profile dev

# Hash-locked mutation workflow
dku-tool diff-plan --project FIN_CORE --op set-sql-payload --target prep_ledger --patch-file ./patch.json --out ./plan.json --profile dev
dku-tool apply-plan --plan ./plan.json --profile dev
```

---

## 6. License & Attribution

Licensed under the [Apache License 2.0](LICENSE) — Copyright 2026 Andrew Lin.
Redistributions and derivative works must retain [LICENSE](LICENSE) and the attribution notice in [NOTICE](NOTICE) (source repository: [AndrewYeLin/dataiku-ops](https://github.com/AndrewYeLin/dataiku-ops)).
