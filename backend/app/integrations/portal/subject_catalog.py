"""Deterministic subject code-to-name catalog and display-name resolution.

Resolution precedence (highest to lowest):
1. Per-student confirmed alias (`subject_aliases`) -> source="confirmed"
2. Curated static catalog (`subject_catalog_vnr.json`) -> source="catalog"
3. Portal-supplied subject name (if non-empty and not "None") -> source="portal"
4. Fallback to raw subject code -> source="code"
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

SubjectNameSource = Literal["confirmed", "catalog", "portal", "code"]

_CATALOG_PATH = Path(__file__).with_name("subject_catalog_vnr.json")


def _load_static_catalog() -> dict[str, str]:
    if not _CATALOG_PATH.exists():
        return {}
    try:
        raw = json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
            out[k.strip().upper()] = v.strip()
    return out


_DEFAULT_CATALOG: dict[str, str] = _load_static_catalog()


def lookup_catalog_name(
    subject_code: str,
    catalog: Mapping[str, str] | None = None,
) -> str | None:
    """Return a curated catalog name for `subject_code`, or None if unknown."""
    source = catalog if catalog is not None else _DEFAULT_CATALOG
    return source.get(subject_code.strip().upper())


def _clean_portal_name(portal_name: str | None) -> str | None:
    if portal_name is None:
        return None
    cleaned = str(portal_name).strip()
    if not cleaned or cleaned.casefold() == "none":
        return None
    return cleaned


def resolve_subject_display_name(
    subject_code: str,
    portal_name: str | None = None,
    aliases: Mapping[str, str] | None = None,
    catalog: Mapping[str, str] | None = None,
) -> tuple[str, SubjectNameSource]:
    """Resolve `(display_name, name_source)` for a subject row."""
    code_clean = str(subject_code).strip()
    code_upper = code_clean.upper()

    if aliases:
        alias = aliases.get(code_upper)
        if alias and alias.strip():
            return alias.strip(), "confirmed"

    cat_name = lookup_catalog_name(code_upper, catalog=catalog)
    if cat_name:
        return cat_name, "catalog"

    cleaned_portal = _clean_portal_name(portal_name)
    if cleaned_portal:
        # If portal literally echoed the code back, still treat as unresolved code.
        if cleaned_portal.upper() == code_upper:
            return code_clean, "code"
        return cleaned_portal, "portal"

    return code_clean, "code"
