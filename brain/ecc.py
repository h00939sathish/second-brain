# -*- coding: utf-8 -*-
"""Local, role-scoped ECC rule bundles (spec-20261214-68fa3f, Phase 2).

The bundles ship with this repository rather than with a harness: every role
reads one token-light markdown file plus the short list of skills it may load.
`brain://session/ecc.md` renders the active role's bundle, so SessionStart stays
a pointer instead of pasting ~38 global skills into every prompt.
"""

import json
import os
from pathlib import Path

from . import const

DEFAULT_MAX_CHARS = 1600
ROLE_ALIASES = {"lead": "planner", "qa": "tester", "operator": "orchestrator"}
_MANIFEST_CACHE = {}


def ecc_dir() -> Path:
    """The vendored `ecc/` tree, overridable for tests and alternate installs.

    Resolved against this package, never against the active vault: an isolated
    test vault has no `ecc/` directory and must still read the repository's.
    """
    override = os.environ.get("SECOND_BRAIN_ECC_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return Path(__file__).resolve().parent.parent / "ecc"


def canonical_role(role: str) -> str:
    """Map a legacy or unknown role onto a canonical one ("" when unknown)."""
    name = ROLE_ALIASES.get(str(role or "").strip().lower(),
                            str(role or "").strip().lower())
    return name if name in const.ROLES else ""


def _root(root) -> Path:
    return Path(root).expanduser().resolve() if root is not None else ecc_dir()


def _bundle_path(root: Path, rel: str) -> Path:
    path = Path(rel)
    return path if path.is_absolute() else root.parent / path


def load_manifest(root: Path | None = None) -> dict:
    """Parse `ecc/manifest.json`, cached on (path, mtime, size) for hot reads.

    Missing or malformed manifests return `{}`; `validate_bundles` reports why.
    """
    path = _root(root) / "manifest.json"
    try:
        stat = path.stat()
    except OSError:
        return {}
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    cached = _MANIFEST_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    if len(_MANIFEST_CACHE) > 16:
        _MANIFEST_CACHE.clear()
    _MANIFEST_CACHE[key] = data
    return data


def role_bundle(role: str, root: Path | None = None) -> dict:
    """One role's bundle: file, allowed skills, char limit and markdown body."""
    base = _root(root)
    manifest = load_manifest(base)
    name = canonical_role(role)
    roles = manifest.get("roles")
    entry = (roles.get(name) or {}) if isinstance(roles, dict) and name else {}
    default_max = manifest.get("max_chars")
    if not _positive_int(default_max):
        default_max = DEFAULT_MAX_CHARS
    if not isinstance(entry, dict) or not entry:
        return {"role": name, "file": "", "skills": [], "max_chars": default_max,
                "markdown": ("No role-specific ECC bundle is defined. Stay inside "
                             "the session's granted tools and read-only resources.\n")}
    rel = str(entry.get("file") or f"ecc/roles/{name}.md")
    try:
        markdown = _bundle_path(base, rel).read_text(encoding="utf-8")
    except OSError:
        markdown = ""
    skills = entry.get("skills")
    limit = entry.get("max_chars")
    return {
        "role": name,
        "file": rel,
        "skills": [str(item) for item in skills] if isinstance(skills, (list, tuple)) else [],
        "max_chars": limit if _positive_int(limit) else default_max,
        "markdown": markdown,
    }


def role_markdown(role: str, root: Path | None = None) -> str:
    """The fixed-URI rendering: allowed skills header, then the role's rules."""
    bundle = role_bundle(role, root)
    name = bundle["role"] or str(role or "unknown")
    lines = [f"# ECC: {name}", ""]
    lines.append(f"Allowed skills: {', '.join(bundle['skills']) if bundle['skills'] else '(none)'}")
    lines.append("")
    body = str(bundle["markdown"] or "").strip()
    if body:
        lines.extend([body, ""])
    return "\n".join(lines)


def validate_bundles(root: Path | None = None) -> list:
    """Every reason the local manifest cannot be trusted, as readable strings."""
    base = _root(root)
    path = base / "manifest.json"
    if not path.is_file():
        return [f"missing {path}"]
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"{path} is not valid JSON: {exc}"]
    if not isinstance(manifest, dict):
        return [f"{path} must contain a JSON object"]
    errors = []
    default_max = manifest.get("max_chars", DEFAULT_MAX_CHARS)
    if not _positive_int(default_max):
        errors.append(f"manifest max_chars must be a positive integer, got {default_max!r}")
        default_max = DEFAULT_MAX_CHARS
    roles = manifest.get("roles")
    if not isinstance(roles, dict):
        return errors + ["manifest 'roles' must be a mapping"]
    for role in const.ROLES:
        entry = roles.get(role)
        if not isinstance(entry, dict):
            errors.append(f"manifest is missing role {role!r}")
            continue
        skills = entry.get("skills")
        if not isinstance(skills, (list, tuple)) or not skills \
                or not all(isinstance(item, str) for item in skills):
            errors.append(f"role {role!r} skills must be a non-empty list of strings")
        rel = entry.get("file")
        if not isinstance(rel, str) or not rel:
            errors.append(f"role {role!r} has no file")
            continue
        text_path = _bundle_path(base, rel)
        if not text_path.is_file():
            errors.append(f"role {role!r} file {rel} does not exist")
            continue
        try:
            text = text_path.read_text(encoding="utf-8")
        except OSError as exc:
            errors.append(f"role {role!r} file {rel} cannot be read: {exc}")
            continue
        limit = entry.get("max_chars", default_max)
        if not _positive_int(limit):
            errors.append(f"role {role!r} max_chars must be a positive integer")
            limit = default_max
        if len(text) > limit:
            errors.append(f"role {role!r} bundle {rel} is {len(text)} chars, "
                          f"over its {limit} limit")
    return errors


def _positive_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0
