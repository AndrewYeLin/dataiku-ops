"""Lazy dataikuapi.DSSClient wrapper and structured 403/permission handling."""

from __future__ import annotations

import importlib.metadata
import re
import sys
from typing import Any, Callable, TypeVar

from dku_tool.config import ProfileConfig, redact_secrets

T = TypeVar("T")


class DkuToolError(RuntimeError):
    """Structured error carrying CLI exit code and JSON-serializable details."""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int = 1,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.details = details or {}


def create_dss_client(profile: ProfileConfig) -> Any:
    """Lazily import dataikuapi and instantiate DSSClient for a resolved profile."""
    if not profile.url or not profile.api_key:
        missing = []
        if not profile.url:
            missing.append("DSS URL (DKU_DSS_URL or profile.url)")
        if not profile.api_key:
            missing.append("API key (DKU_API_KEY or profile.api_key_env)")
        raise DkuToolError(
            f"Missing DSS credentials for profile '{profile.profile_name}': {', '.join(missing)}.",
            exit_code=2,
            details={"profile": profile.to_public_dict()},
        )

    try:
        import dataikuapi  # lazy import so offline commands & tests run without dataikuapi
    except ImportError as exc:
        raise DkuToolError(
            "The 'dataiku-api-client' package is required for live DSS commands. "
            "Install it with: pip install dataiku-api-client",
            exit_code=2,
            details={"missing_dependency": "dataikuapi"},
        ) from exc

    return dataikuapi.DSSClient(
        profile.url,
        profile.api_key,
        no_check_certificate=profile.no_check_certificate,
    )


def _extract_http_status(exc: Exception) -> int | None:
    for attr in ("status_code", "code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            return val
    resp = getattr(exc, "response", None)
    if resp is not None:
        code = getattr(resp, "status_code", None)
        if isinstance(code, int):
            return code
    msg = str(exc)
    if "403" in msg or "Forbidden" in msg or "Admin privileges" in msg or "admin rights" in msg.lower():
        return 403
    if "401" in msg or "Unauthorized" in msg:
        return 401
    if "404" in msg or "NotFound" in msg or "Not found" in msg:
        return 404
    return None


def is_permission_error(exc: Exception) -> bool:
    """Return True if an exception represents an HTTP 403 / authorization failure."""
    status = _extract_http_status(exc)
    if status == 403:
        return True
    lower = str(exc).lower()
    return any(
        needle in lower
        for needle in (
            "forbidden",
            "requires admin",
            "admin privileges",
            "administrator",
            "not authorized",
            "permission denied",
            "detailsreadability",
            "insufficient privileges",
        )
    )


def classify_api_error(
    exc: Exception,
    operation: str,
    *,
    is_admin_endpoint: bool = False,
    secrets: list[str] | None = None,
) -> dict[str, Any]:
    """Convert an SDK/HTTP exception into a structured, secret-safe diagnostic dict."""
    http_status = _extract_http_status(exc)
    raw_msg = redact_secrets(str(exc), secrets or [])

    if is_permission_error(exc):
        guidance = (
            f"Personal API key lacks admin privileges for '{operation}'. "
            "Use an admin-authorized profile or ask a DSS administrator."
            if is_admin_endpoint
            else f"Access restricted (403) on '{operation}' for current personal API key; degrading gracefully."
        )
        return {
            "ok": False,
            "status": "restricted_403",
            "http_status": 403,
            "operation": operation,
            "admin_required": is_admin_endpoint,
            "message": raw_msg,
            "guidance": guidance,
        }

    if http_status == 401:
        return {
            "ok": False,
            "status": "unauthorized_401",
            "http_status": 401,
            "operation": operation,
            "admin_required": is_admin_endpoint,
            "message": raw_msg,
            "guidance": "Authentication failed (401). Verify DSS URL and API key.",
        }

    if http_status == 404:
        return {
            "ok": False,
            "status": "not_found_404",
            "http_status": 404,
            "operation": operation,
            "admin_required": is_admin_endpoint,
            "message": raw_msg,
            "guidance": f"Resource not found (404) during '{operation}'.",
        }

    return {
        "ok": False,
        "status": "error",
        "http_status": http_status,
        "operation": operation,
        "admin_required": is_admin_endpoint,
        "message": raw_msg,
        "guidance": f"Operation '{operation}' failed: {raw_msg}",
    }


def safe_call(
    fn: Callable[[], T],
    operation: str,
    *,
    is_admin_endpoint: bool = False,
    default: T | None = None,
    secrets: list[str] | None = None,
) -> tuple[T | None, dict[str, Any] | None]:
    """Execute fn(), catching permission/API errors into a structured warning dict."""
    try:
        return fn(), None
    except Exception as exc:  # noqa: BLE001 - intentional boundary wrapper for SDK calls
        return default, classify_api_error(
            exc,
            operation,
            is_admin_endpoint=is_admin_endpoint,
            secrets=secrets,
        )


def get_node_type(client: Any) -> str:
    """Return normalized instance node_type ('DESIGN', 'AUTOMATION', 'DEPLOYER', or 'UNKNOWN')."""
    info = client.get_instance_info()
    raw_type = getattr(info, "node_type", None)
    if not raw_type and hasattr(info, "raw") and isinstance(info.raw, dict):
        raw_type = info.raw.get("nodeType")
    return str(raw_type or "UNKNOWN").upper()


def _parse_major_minor(ver_str: str | None) -> tuple[int, int] | None:
    if not ver_str:
        return None
    m = re.match(r"^\s*(\d+)\.(\d+)", str(ver_str))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


FEATURE_MIN_VERSIONS: dict[str, tuple[int, int]] = {
    "dss_version_endpoint_supported": (10, 0),
    "data_quality_rules_supported": (12, 6),
}

_VERSION_DELTA_DOCS: dict[int, tuple[str, str]] = {
    13: ("references/versions/dss-13.md", "https://developer.dataiku.com/version/13/"),
    12: ("references/versions/dss-12.md", "https://developer.dataiku.com/version/12/"),
    11: (
        "references/versions/dss-11.md",
        "https://developer.dataiku.com/version/11/python-apis/reference/dataikuapi/index.html",
    ),
}


def resolve_version_delta(dss_version: str | None) -> dict[str, Any] | None:
    """Return conditional version-delta ref ONLY for DSS < 14.0 (zero overhead on DSS 14+)."""
    server_mm = _parse_major_minor(dss_version)
    if server_mm is None or server_mm >= (14, 0):
        return None
    major = server_mm[0]
    lookup_major = major if major in _VERSION_DELTA_DOCS else 11
    ref, docs_url = _VERSION_DELTA_DOCS[lookup_major]
    return {
        "dss_major": major,
        "server_major_minor": f"{server_mm[0]}.{server_mm[1]}",
        "ref": ref,
        "docs_base_url": docs_url,
    }


def get_version_info(client: Any, *, instance_info: Any = None) -> dict[str, Any]:
    """Inspect DSS server version, installed dataikuapi SDK version, and major.minor compatibility."""
    inst = instance_info if instance_info is not None else client.get_instance_info()

    dss_version: str | None = None
    raw = getattr(inst, "raw", None)
    if isinstance(raw, dict) and raw.get("dssVersion"):
        dss_version = str(raw["dssVersion"])
    elif getattr(inst, "dss_version", None):
        dss_version = str(getattr(inst, "dss_version"))
    else:
        data_dict = getattr(inst, "_data", None)
        if isinstance(data_dict, dict) and data_dict.get("dssVersion"):
            dss_version = str(data_dict["dssVersion"])

    dataikuapi_version: str | None = None
    loaded_mod = sys.modules.get("dataikuapi")
    if loaded_mod is not None and getattr(loaded_mod, "__version__", None):
        dataikuapi_version = str(getattr(loaded_mod, "__version__"))
    else:
        try:
            dataikuapi_version = importlib.metadata.version("dataiku-api-client")
        except importlib.metadata.PackageNotFoundError:
            dataikuapi_version = None

    server_mm = _parse_major_minor(dss_version)
    client_mm = _parse_major_minor(dataikuapi_version)

    recommendation = (
        f"Pin dataiku-api-client=={server_mm[0]}.{server_mm[1]}.*"
        if server_mm is not None
        else None
    )

    if server_mm is not None and client_mm is not None:
        if client_mm[0] != server_mm[0] or client_mm[1] > server_mm[1]:
            compat = {
                "status": "mismatch",
                "compatible": False,
                "server_major_minor": f"{server_mm[0]}.{server_mm[1]}",
                "client_major_minor": f"{client_mm[0]}.{client_mm[1]}",
                "warning": (
                    f"SDK/Server major.minor mismatch: dataikuapi {dataikuapi_version} vs DSS {dss_version}. "
                    f"Per Dataiku's major.minor matching rule, {recommendation}."
                ),
                "recommendation": recommendation,
            }
        elif client_mm[1] < server_mm[1]:
            compat = {
                "status": "compatible_older_client",
                "compatible": True,
                "server_major_minor": f"{server_mm[0]}.{server_mm[1]}",
                "client_major_minor": f"{client_mm[0]}.{client_mm[1]}",
                "warning": None,
                "recommendation": recommendation,
            }
        else:
            compat = {
                "status": "compatible",
                "compatible": True,
                "server_major_minor": f"{server_mm[0]}.{server_mm[1]}",
                "client_major_minor": f"{client_mm[0]}.{client_mm[1]}",
                "warning": None,
                "recommendation": None,
            }
    else:
        compat = {
            "status": "unknown",
            "compatible": None,
            "server_major_minor": f"{server_mm[0]}.{server_mm[1]}" if server_mm else None,
            "client_major_minor": f"{client_mm[0]}.{client_mm[1]}" if client_mm else None,
            "warning": None,
            "recommendation": recommendation,
        }

    feature_hints = {
        feat: (
            (server_mm >= min_ver)
            if server_mm is not None
            else (dss_version is not None if feat == "dss_version_endpoint_supported" else None)
        )
        for feat, min_ver in FEATURE_MIN_VERSIONS.items()
    }
    version_delta = resolve_version_delta(dss_version)

    return {
        "dss_version": dss_version,
        "dataikuapi_version": dataikuapi_version,
        "version_compatibility": compat,
        "feature_hints": feature_hints,
        "version_delta": version_delta,
    }
