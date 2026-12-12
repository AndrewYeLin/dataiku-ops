"""Configuration, multi-profile auth resolution, and stdlib YAML parsing."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from dku_tool import __version__


class ConfigError(RuntimeError):
    """Raised when configuration or profile resolution fails."""


def _try_pyyaml_load(text: str) -> tuple[bool, Any]:
    try:
        import yaml  # type: ignore
    except ImportError:
        return False, None
    return True, yaml.safe_load(text)


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx].rstrip()
    return line.rstrip()


def _split_top_level(text: str, sep: str = ",") -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    escaped = False
    depth_sq = 0
    depth_cu = 0
    for ch in text:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\" and in_double:
            buf.append(ch)
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double:
            if ch == "[":
                depth_sq += 1
            elif ch == "]":
                depth_sq = max(0, depth_sq - 1)
            elif ch == "{":
                depth_cu += 1
            elif ch == "}":
                depth_cu = max(0, depth_cu - 1)
            elif ch == sep and depth_sq == 0 and depth_cu == 0:
                parts.append("".join(buf).strip())
                buf = []
                continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _find_mapping_colon(text: str) -> int:
    in_single = False
    in_double = False
    escaped = False
    depth_sq = 0
    depth_cu = 0
    for idx, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double:
            if ch == "[":
                depth_sq += 1
            elif ch == "]":
                depth_sq = max(0, depth_sq - 1)
            elif ch == "{":
                depth_cu += 1
            elif ch == "}":
                depth_cu = max(0, depth_cu - 1)
            elif ch == ":" and depth_sq == 0 and depth_cu == 0:
                if idx + 1 == len(text) or text[idx + 1].isspace():
                    return idx
    return -1


def _parse_scalar_or_flow(raw: str) -> Any:
    val = raw.strip()
    if not val:
        return None
    if val in ("null", "Null", "NULL", "~"):
        return None
    if val in ("true", "True", "TRUE"):
        return True
    if val in ("false", "False", "FALSE"):
        return False

    if val.startswith('"') and val.endswith('"') and len(val) >= 2:
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            return val[1:-1].replace('\\"', '"').replace("\\n", "\n")

    if val.startswith("'") and val.endswith("'") and len(val) >= 2:
        return val[1:-1].replace("''", "'")

    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar_or_flow(item) for item in _split_top_level(inner)]

    if val.startswith("{") and val.endswith("}"):
        inner = val[1:-1].strip()
        if not inner:
            return {}
        out: dict[str, Any] = {}
        for item in _split_top_level(inner):
            cidx = _find_mapping_colon(item)
            if cidx == -1:
                raise ConfigError(f"Invalid YAML flow mapping item: {item!r}")
            k = _parse_scalar_or_flow(item[:cidx])
            v = _parse_scalar_or_flow(item[cidx + 1 :])
            out[str(k)] = v
        return out

    if re.fullmatch(r"[+-]?[0-9]+", val):
        try:
            return int(val)
        except ValueError:
            pass

    if re.fullmatch(r"[+-]?([0-9]+\.[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?", val):
        try:
            return float(val)
        except ValueError:
            pass

    return val


def _parse_block_scalar(
    raw_lines: list[str], start_idx: int, min_indent: int, folded: bool
) -> tuple[str, int]:
    collected: list[tuple[int, str]] = []
    block_indent: int | None = None
    idx = start_idx
    while idx < len(raw_lines):
        raw = raw_lines[idx]
        if not raw.strip():
            collected.append((0, ""))
            idx += 1
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent <= min_indent:
            break
        if block_indent is None:
            block_indent = indent
        collected.append((indent, raw[block_indent:] if len(raw) >= block_indent else raw.lstrip(" ")))
        idx += 1

    while collected and collected[-1][1] == "":
        collected.pop()

    if not collected:
        return "", idx

    if not folded:
        return "\n".join(text for _, text in collected), idx

    paragraphs: list[str] = []
    cur: list[str] = []
    for _, text in collected:
        if text == "":
            if cur:
                paragraphs.append(" ".join(cur))
                cur = []
            else:
                paragraphs.append("")
        else:
            cur.append(text.strip())
    if cur:
        paragraphs.append(" ".join(cur))
    return "\n".join(paragraphs), idx


def parse_yaml(text: str) -> Any:
    """Parse YAML text using PyYAML if installed, else a pure-stdlib YAML subset parser."""
    ok, loaded = _try_pyyaml_load(text)
    if ok:
        return loaded

    raw_lines = text.splitlines()
    tokens: list[tuple[int, str, int]] = []
    for line_no, raw in enumerate(raw_lines):
        stripped_ws = raw.strip()
        if not stripped_ws or stripped_ws in ("---", "..."):
            continue
        cleaned = _strip_yaml_comment(raw)
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        tokens.append((indent, cleaned.lstrip(" "), line_no))

    if not tokens:
        return None

    def parse_node(pos: int, expected_indent: int) -> tuple[Any, int]:
        indent, content, _ = tokens[pos]
        if content == "-" or content.startswith("- "):
            return parse_seq(pos, indent)
        if _find_mapping_colon(content) != -1:
            return parse_map(pos, indent)
        return _parse_scalar_or_flow(content), pos + 1

    def parse_seq(pos: int, seq_indent: int) -> tuple[list[Any], int]:
        items: list[Any] = []
        n = len(tokens)
        while pos < n:
            indent, content, line_no = tokens[pos]
            if indent < seq_indent:
                break
            if indent > seq_indent:
                break
            if not (content == "-" or content.startswith("- ")):
                break

            after = content[1:].lstrip(" ") if content.startswith("- ") else ""
            if not after:
                if pos + 1 < n and tokens[pos + 1][0] > seq_indent:
                    val, pos = parse_node(pos + 1, tokens[pos + 1][0])
                    items.append(val)
                else:
                    items.append(None)
                    pos += 1
                continue

            cidx = _find_mapping_colon(after)
            if cidx != -1:
                # Sequence item is an inline-started mapping: "- key: val"
                item_col = seq_indent + 2
                first_key = str(_parse_scalar_or_flow(after[:cidx]))
                first_val_str = after[cidx + 1 :].strip()
                item_map: dict[str, Any] = {}
                if first_val_str in ("|", "|-", ">", ">-"):
                    val, next_raw = _parse_block_scalar(
                        raw_lines, line_no + 1, item_col, first_val_str.startswith(">")
                    )
                    item_map[first_key] = val
                    pos += 1
                    while pos < n and tokens[pos][2] < next_raw:
                        pos += 1
                elif first_val_str == "":
                    if pos + 1 < n and tokens[pos + 1][0] > item_col:
                        val, pos = parse_node(pos + 1, tokens[pos + 1][0])
                        item_map[first_key] = val
                    elif (
                        pos + 1 < n
                        and tokens[pos + 1][0] == item_col
                        and (tokens[pos + 1][1] == "-" or tokens[pos + 1][1].startswith("- "))
                    ):
                        val, pos = parse_seq(pos + 1, item_col)
                        item_map[first_key] = val
                    else:
                        item_map[first_key] = None
                        pos += 1
                else:
                    item_map[first_key] = _parse_scalar_or_flow(first_val_str)
                    pos += 1

                # Parse remaining sibling keys belonging to this sequence dict item
                if pos < n and tokens[pos][0] > seq_indent:
                    sibling_indent = tokens[pos][0]
                    while pos < n:
                        s_indent, s_content, s_line = tokens[pos]
                        if s_indent < sibling_indent or s_indent == seq_indent:
                            break
                        if s_indent > sibling_indent:
                            break
                        if s_content == "-" or s_content.startswith("- "):
                            break
                        scidx = _find_mapping_colon(s_content)
                        if scidx == -1:
                            break
                        sk = str(_parse_scalar_or_flow(s_content[:scidx]))
                        sv_str = s_content[scidx + 1 :].strip()
                        if sv_str in ("|", "|-", ">", ">-"):
                            sv, next_raw = _parse_block_scalar(
                                raw_lines, s_line + 1, sibling_indent, sv_str.startswith(">")
                            )
                            item_map[sk] = sv
                            pos += 1
                            while pos < n and tokens[pos][2] < next_raw:
                                pos += 1
                        elif sv_str == "":
                            if pos + 1 < n and tokens[pos + 1][0] > sibling_indent:
                                sv, pos = parse_node(pos + 1, tokens[pos + 1][0])
                                item_map[sk] = sv
                            elif (
                                pos + 1 < n
                                and tokens[pos + 1][0] == sibling_indent
                                and (tokens[pos + 1][1] == "-" or tokens[pos + 1][1].startswith("- "))
                            ):
                                sv, pos = parse_seq(pos + 1, sibling_indent)
                                item_map[sk] = sv
                            else:
                                item_map[sk] = None
                                pos += 1
                        else:
                            item_map[sk] = _parse_scalar_or_flow(sv_str)
                            pos += 1
                items.append(item_map)
                continue

            if after in ("|", "|-", ">", ">-"):
                val, next_raw = _parse_block_scalar(
                    raw_lines, line_no + 1, seq_indent, after.startswith(">")
                )
                items.append(val)
                pos += 1
                while pos < n and tokens[pos][2] < next_raw:
                    pos += 1
            else:
                items.append(_parse_scalar_or_flow(after))
                pos += 1
        return items, pos

    def parse_map(pos: int, map_indent: int) -> tuple[dict[str, Any], int]:
        mapping: dict[str, Any] = {}
        n = len(tokens)
        while pos < n:
            indent, content, line_no = tokens[pos]
            if indent != map_indent:
                break
            if content == "-" or content.startswith("- "):
                break
            cidx = _find_mapping_colon(content)
            if cidx == -1:
                break
            key = str(_parse_scalar_or_flow(content[:cidx]))
            val_str = content[cidx + 1 :].strip()
            if val_str in ("|", "|-", ">", ">-"):
                val, next_raw = _parse_block_scalar(
                    raw_lines, line_no + 1, map_indent, val_str.startswith(">")
                )
                mapping[key] = val
                pos += 1
                while pos < n and tokens[pos][2] < next_raw:
                    pos += 1
            elif val_str == "":
                if pos + 1 < n and tokens[pos + 1][0] > map_indent:
                    val, pos = parse_node(pos + 1, tokens[pos + 1][0])
                    mapping[key] = val
                elif (
                    pos + 1 < n
                    and tokens[pos + 1][0] == map_indent
                    and (tokens[pos + 1][1] == "-" or tokens[pos + 1][1].startswith("- "))
                ):
                    val, pos = parse_seq(pos + 1, map_indent)
                    mapping[key] = val
                else:
                    mapping[key] = None
                    pos += 1
            else:
                mapping[key] = _parse_scalar_or_flow(val_str)
                pos += 1
        return mapping, pos

    result, _ = parse_node(0, tokens[0][0])
    return result


def load_yaml_file(path: Path) -> Any:
    """Load a YAML (or JSON) file safely using PyYAML if installed or stdlib parser."""
    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
    return parse_yaml(text)


def mask_secret(secret: str | None) -> str:
    """Return a non-sensitive display mask for an API key."""
    if not secret:
        return "<unset>"
    if len(secret) <= 6:
        return "***"
    return f"{secret[:3]}...{secret[-2:]}"


def redact_secrets(obj: Any, secrets: Iterable[str]) -> Any:
    """Recursively mask any non-empty secret substrings inside strings."""
    secret_list = [s for s in secrets if s and len(s) >= 4]
    if not secret_list:
        return obj

    if isinstance(obj, str):
        masked = obj
        for s in secret_list:
            if s in masked:
                masked = masked.replace(s, mask_secret(s))
        return masked
    if isinstance(obj, list):
        return [redact_secrets(item, secret_list) for item in obj]
    if isinstance(obj, dict):
        return {k: redact_secrets(v, secret_list) for k, v in obj.items()}
    return obj


@dataclass
class ProfileConfig:
    """Resolved DSS connection profile and KB configuration."""

    profile_name: str
    url: str | None = None
    api_key: str | None = field(default=None, repr=False)
    api_key_source: str = "none"
    url_source: str = "none"
    node_type_hint: str | None = None
    no_check_certificate: bool = False
    kb_root: Path | None = None
    kb_root_source: str = "none"
    profiles_file: Path | None = None
    version: str = __version__

    def collected_secrets(self) -> list[str]:
        return [self.api_key] if self.api_key else []

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile_name,
            "url": self.url,
            "url_source": self.url_source,
            "api_key_present": bool(self.api_key),
            "api_key_masked": mask_secret(self.api_key),
            "api_key_source": self.api_key_source,
            "node_type_hint": self.node_type_hint,
            "no_check_certificate": self.no_check_certificate,
            "kb_root": str(self.kb_root) if self.kb_root else None,
            "kb_root_source": self.kb_root_source,
            "profiles_file": str(self.profiles_file) if self.profiles_file else None,
        }


def _expand_path(raw: str | Path) -> Path:
    expanded = os.path.expandvars(str(raw))
    return Path(expanded).expanduser()


def _default_config_dir(environ: dict[str, str] | None = None) -> Path:
    env_map = environ if environ is not None else os.environ
    xdg = env_map.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg).expanduser() / "dataiku-ops"
    return Path.home() / ".config" / "dataiku-ops"


def _sanitize_env_prefix(profile_name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", profile_name).strip("_").upper()


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def resolve_config(
    *,
    profile: str | None = None,
    profiles_file: str | Path | None = None,
    kb_root: str | Path | None = None,
    url: str | None = None,
    api_key: str | None = None,
    no_check_certificate: bool | None = None,
    env: dict[str, str] | None = None,
) -> ProfileConfig:
    """Resolve active profile, DSS URL/key, and $DKU_KB_ROOT without leaking secrets."""
    environ = env if env is not None else os.environ

    # 1. Locate profiles.yaml and optional config.yaml
    resolved_profiles_file: Path | None = None
    explicit_profiles_arg = False
    if profiles_file:
        resolved_profiles_file = _expand_path(profiles_file)
        explicit_profiles_arg = True
    elif environ.get("DKU_PROFILES_FILE"):
        resolved_profiles_file = _expand_path(environ["DKU_PROFILES_FILE"])
        explicit_profiles_arg = True
    else:
        default_pf = _default_config_dir(environ) / "profiles.yaml"
        if default_pf.exists():
            resolved_profiles_file = default_pf

    if explicit_profiles_arg and resolved_profiles_file and not resolved_profiles_file.exists():
        raise ConfigError(f"Profiles file not found: {resolved_profiles_file}")

    profiles_doc: dict[str, Any] = {}
    if resolved_profiles_file and resolved_profiles_file.exists():
        loaded = load_yaml_file(resolved_profiles_file)
        if loaded is not None:
            if not isinstance(loaded, dict):
                raise ConfigError(f"Profiles file must be a mapping: {resolved_profiles_file}")
            profiles_doc = loaded

    config_doc: dict[str, Any] = {}
    default_cfg_file = _default_config_dir(environ) / "config.yaml"
    if default_cfg_file.exists():
        loaded_cfg = load_yaml_file(default_cfg_file)
        if isinstance(loaded_cfg, dict):
            config_doc = loaded_cfg

    # 2. Active profile name
    explicit_profile = profile is not None
    profile_name = (
        profile
        or environ.get("DKU_PROFILE")
        or profiles_doc.get("default_profile")
        or config_doc.get("default_profile")
        or "default"
    )

    profiles_map = profiles_doc.get("profiles")
    if not isinstance(profiles_map, dict):
        profiles_map = {}

    profile_entry = profiles_map.get(profile_name)
    if profile_entry is not None and not isinstance(profile_entry, dict):
        raise ConfigError(f"Profile '{profile_name}' in {resolved_profiles_file} must be a mapping.")

    # 3. Resolve URL & API Key
    resolved_url: str | None = None
    url_source = "none"
    resolved_key: str | None = None
    key_source = "none"
    node_hint: str | None = None
    resolved_no_check = False

    if profile_entry is not None:
        raw_url = profile_entry.get("url") or profile_entry.get("host")
        if raw_url:
            resolved_url = str(raw_url).rstrip("/")
            url_source = f"profiles_file:{profile_name}"

        key_env_name = profile_entry.get("api_key_env")
        if key_env_name and environ.get(str(key_env_name)):
            resolved_key = environ[str(key_env_name)]
            key_source = f"env:{key_env_name}"
        elif profile_entry.get("api_key"):
            resolved_key = str(profile_entry["api_key"])
            key_source = f"profiles_file:{profile_name}"

        if profile_entry.get("node_type"):
            node_hint = str(profile_entry["node_type"]).upper()
        if "no_check_certificate" in profile_entry:
            resolved_no_check = _as_bool(profile_entry["no_check_certificate"])
        elif "ssl_verify" in profile_entry:
            resolved_no_check = not _as_bool(profile_entry["ssl_verify"], default=True)

    # Profile-prefixed env vars (e.g. DKU_AUTOMATION_URL / DKU_AUTOMATION_API_KEY or DKU_API_KEY_AUTOMATION)
    if profile_name != "default":
        prefix = _sanitize_env_prefix(profile_name)
        env_url_var = f"DKU_{prefix}_URL"
        env_key_var = f"DKU_{prefix}_API_KEY"
        alt_key_var = f"DKU_API_KEY_{prefix}"
        if not resolved_url and environ.get(env_url_var):
            resolved_url = environ[env_url_var].rstrip("/")
            url_source = f"env:{env_url_var}"
        if not resolved_key and environ.get(env_key_var):
            resolved_key = environ[env_key_var]
            key_source = f"env:{env_key_var}"
        elif not resolved_key and environ.get(alt_key_var):
            resolved_key = environ[alt_key_var]
            key_source = f"env:{alt_key_var}"

    # Safety: if user explicitly requested a named profile not present anywhere, do NOT silently
    # fall back to generic DKU_DSS_URL (prevents accidentally mutating prod when staging is missing).
    allow_generic_env = (not explicit_profile) or (profile_name == "default") or (profile_entry is not None)
    if not resolved_url and allow_generic_env and environ.get("DKU_DSS_URL"):
        resolved_url = environ["DKU_DSS_URL"].rstrip("/")
        url_source = "env:DKU_DSS_URL"
    if not resolved_key and allow_generic_env and environ.get("DKU_API_KEY"):
        resolved_key = environ["DKU_API_KEY"]
        key_source = "env:DKU_API_KEY"

    # Optional fallback to ~/.dataiku/config.json if still unset and generic allowed
    if (not resolved_url or not resolved_key) and allow_generic_env:
        dku_cfg = Path.home() / ".dataiku" / "config.json"
        if dku_cfg.exists():
            try:
                raw_dku = json.loads(dku_cfg.read_text(encoding="utf-8"))
                instances = raw_dku.get("dss_instances", {})
                inst = instances.get(profile_name) or instances.get(raw_dku.get("default_instance", ""))
                if isinstance(inst, dict):
                    if not resolved_url and inst.get("url"):
                        resolved_url = str(inst["url"]).rstrip("/")
                        url_source = "~/.dataiku/config.json"
                    if not resolved_key and inst.get("api_key"):
                        resolved_key = str(inst["api_key"])
                        key_source = "~/.dataiku/config.json"
                    if not resolved_no_check and inst.get("no_check_certificate"):
                        resolved_no_check = _as_bool(inst["no_check_certificate"])
            except Exception:
                pass

    # Explicit CLI overrides always win
    if url:
        resolved_url = url.rstrip("/")
        url_source = "cli:--url"
    if api_key:
        resolved_key = api_key
        key_source = "cli"
    if no_check_certificate is not None:
        resolved_no_check = no_check_certificate
    elif environ.get("DKU_NO_CHECK_CERTIFICATE") is not None:
        resolved_no_check = _as_bool(environ.get("DKU_NO_CHECK_CERTIFICATE"))

    if explicit_profile and profile_name != "default" and profile_entry is None and not resolved_url and not resolved_key:
        prefix = _sanitize_env_prefix(profile_name)
        raise ConfigError(
            f"Profile '{profile_name}' not found in {resolved_profiles_file or 'profiles.yaml'} "
            f"and env vars DKU_{prefix}_URL / DKU_{prefix}_API_KEY are unset."
        )

    # 4. Resolve KB root
    resolved_kb_root: Path | None = None
    kb_source = "none"
    if kb_root:
        resolved_kb_root = _expand_path(kb_root)
        kb_source = "cli:--kb-root"
    elif environ.get("DKU_KB_ROOT"):
        resolved_kb_root = _expand_path(environ["DKU_KB_ROOT"])
        kb_source = "env:DKU_KB_ROOT"
    elif profile_entry and profile_entry.get("kb_root"):
        resolved_kb_root = _expand_path(profile_entry["kb_root"])
        kb_source = f"profiles_file:{profile_name}.kb_root"
    elif profiles_doc.get("kb_root"):
        resolved_kb_root = _expand_path(profiles_doc["kb_root"])
        kb_source = "profiles_file:kb_root"
    elif config_doc.get("kb_root"):
        resolved_kb_root = _expand_path(config_doc["kb_root"])
        kb_source = "config.yaml:kb_root"

    return ProfileConfig(
        profile_name=profile_name,
        url=resolved_url,
        api_key=resolved_key,
        api_key_source=key_source,
        url_source=url_source,
        node_type_hint=node_hint,
        no_check_certificate=resolved_no_check,
        kb_root=resolved_kb_root,
        kb_root_source=kb_source,
        profiles_file=resolved_profiles_file,
    )
