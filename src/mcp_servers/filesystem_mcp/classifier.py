"""File classifier for the filesystem-mcp server.

Classifies files against routing rules loaded from src/config/routing_rules.yaml.
"""

from __future__ import annotations

import fnmatch
import logging
import mimetypes
import os
import plistlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from src.mcp_servers.filesystem_mcp.models import ClassificationResult

logger = logging.getLogger("smart-desk.filesystem-mcp.classifier")

# ---------------------------------------------------------------------------
# Rules loading
# ---------------------------------------------------------------------------

_CONFIG_PATH = Path(__file__).parent.parent.parent / "config" / "routing_rules.yaml"


def _load_rules() -> list[dict[str, Any]]:
    """Load and sort routing rules by priority (ascending = highest priority first)."""
    try:
        with open(_CONFIG_PATH) as f:
            data: dict[str, Any] = yaml.safe_load(f)
        rules: list[dict[str, Any]] = data.get("rules", [])
        rules.sort(key=lambda r: r.get("priority", 999))
        return rules
    except OSError as exc:
        logger.error("Cannot load routing rules from %s: %s", _CONFIG_PATH, exc)
        return []


# Module-level load so we pay the I/O cost once.
_RULES: list[dict[str, Any]] = _load_rules()

# ---------------------------------------------------------------------------
# xattr helper
# ---------------------------------------------------------------------------


def _get_source_domain(path: str) -> str | None:
    """Return the download-source domain from macOS xattr, or None."""
    try:
        import xattr  # type: ignore[import-untyped]

        raw: bytes = xattr.getxattr(path, "com.apple.metadata:kMDItemWhereFroms")
        urls: list[str] = plistlib.loads(raw)
        for url in urls:
            if "://" in url:
                # Extract the hostname portion
                host = url.split("://", 1)[1].split("/")[0]
                if host.startswith("www."):
                    host = host[4:]
                return host
    except Exception:  # noqa: BLE001  — xattr missing, not macOS, or no attribute
        pass
    return None


# ---------------------------------------------------------------------------
# Template resolution
# ---------------------------------------------------------------------------

_FILE_TYPE_MAP: dict[str, str] = {
    ".pdf": "document",
    ".docx": "document",
    ".doc": "document",
    ".xlsx": "document",
    ".pptx": "document",
    ".txt": "document",
    ".md": "document",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".gif": "image",
    ".bmp": "image",
    ".tiff": "image",
    ".webp": "image",
    ".heic": "image",
    ".mp4": "video",
    ".mov": "video",
    ".avi": "video",
    ".mkv": "video",
    ".mp3": "audio",
    ".aac": "audio",
    ".flac": "audio",
    ".wav": "audio",
    ".py": "code",
    ".js": "code",
    ".ts": "code",
    ".rs": "code",
    ".go": "code",
    ".java": "code",
    ".zip": "archive",
    ".tar": "archive",
    ".gz": "archive",
    ".tgz": "archive",
    ".dmg": "archive",
    ".pkg": "archive",
    ".csv": "data",
    ".json": "data",
    ".xml": "data",
    ".yaml": "data",
    ".yml": "data",
}


def _infer_file_type(extension: str, mime_type: str | None) -> str:
    """Infer a broad file type from the extension and MIME type."""
    t = _FILE_TYPE_MAP.get(extension.lower())
    if t:
        return t
    if mime_type:
        prefix = mime_type.split("/")[0]
        if prefix in {"image", "video", "audio", "text"}:
            return prefix if prefix != "text" else "document"
    return "other"


def _resolve_destination(template: str, created_at: float) -> str:
    """Resolve {year}, {month}, {date}, {ext} template variables."""
    dt = datetime.fromtimestamp(created_at, tz=UTC)
    result = template
    result = result.replace("{year}", dt.strftime("%Y"))
    result = result.replace("{month}", dt.strftime("%m"))
    result = result.replace("{date}", dt.strftime("%Y-%m-%d"))
    return result


# ---------------------------------------------------------------------------
# Matching logic
# ---------------------------------------------------------------------------


def _rule_matches(
    rule: dict[str, Any],
    extension: str,
    name: str,
    mime_type: str | None,
    source_domain: str | None,
) -> bool:
    """Return True if a rule's match conditions are satisfied."""
    match_cfg: dict[str, Any] = rule.get("match", {})

    # any: true — always matches (catch-all)
    if match_cfg.get("any"):
        return True

    # Check all listed conditions — ALL must be satisfied (AND semantics)
    checks_present: list[bool] = []

    if "extension" in match_cfg:
        allowed: list[str] = [e.lower() for e in match_cfg["extension"]]
        checks_present.append(extension.lower() in allowed)

    if "filename_contains" in match_cfg:
        lower_name = name.lower()
        checks_present.append(
            any(token.lower() in lower_name for token in match_cfg["filename_contains"])
        )

    if "filename_pattern" in match_cfg:
        checks_present.append(fnmatch.fnmatch(name, match_cfg["filename_pattern"]))

    if "source_domain" in match_cfg:
        checks_present.append(
            source_domain is not None
            and any(source_domain.endswith(d) for d in match_cfg["source_domain"])
        )

    if "mime_prefix" in match_cfg:
        prefix: str = match_cfg["mime_prefix"]
        checks_present.append(mime_type is not None and mime_type.startswith(prefix))

    return bool(checks_present) and all(checks_present)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def classify_file(path: str) -> ClassificationResult:
    """Classify a file against the routing rules.

    Args:
        path: Absolute path to the file.

    Returns:
        A ClassificationResult with the best matching rule applied.
    """
    name = os.path.basename(path)
    extension = os.path.splitext(name)[1].lower()
    mime_type, _ = mimetypes.guess_type(name)
    file_type = _infer_file_type(extension, mime_type)

    try:
        stat = os.stat(path)
        created_at = getattr(stat, "st_birthtime", stat.st_ctime)
    except OSError as exc:
        logger.warning("Cannot stat %s for classification: %s", path, exc)
        created_at = 0.0

    source_domain = _get_source_domain(path)

    for rule in _RULES:
        if not _rule_matches(rule, extension, name, mime_type, source_domain):
            continue

        rule_name: str = rule.get("name", "unknown")
        action: str = rule.get("action", "move")

        if action == "classify_with_llm":
            return ClassificationResult(
                file_path=path,
                file_type=file_type,
                topic="unknown",
                confidence=0.5,
                method="llm",
                suggested_destination=rule.get("destination", ""),
                rule_matched=rule_name,
            )

        destination_template: str = rule.get("destination", "")
        destination = _resolve_destination(destination_template, created_at)

        # Derive topic from destination path heuristically
        home = str(Path.home())
        topic = destination.replace(home, "").strip("/").split("/")[0].lower()
        if not topic:
            topic = "unsorted"

        return ClassificationResult(
            file_path=path,
            file_type=file_type,
            topic=topic,
            confidence=0.9,
            method="rule",
            suggested_destination=destination,
            rule_matched=rule_name,
        )

    # Fallback — should not happen if routing_rules.yaml has a catch-all
    return ClassificationResult(
        file_path=path,
        file_type=file_type,
        topic="unknown",
        confidence=0.1,
        method="extension",
        suggested_destination="~/Downloads/",
        rule_matched=None,
    )
