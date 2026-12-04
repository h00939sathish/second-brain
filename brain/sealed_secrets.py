# -*- coding: utf-8 -*-
"""AES-256-GCM sealed secret store bound to (ref, SecretUse).

Master key and sealed envelopes live in `VAULT/.trust/` sealed with owner-only
permissions (`paths.seal_private`). Secrets marked `held` / `held-env` cannot be
opened until explicitly released via `release_held()`.
"""

import base64
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import paths

ENVELOPE_PREFIX = "s1:"
ENVELOPE_VERSION = 1
MAX_SECRET_CHARS = 65_536
VALID_USES = ("http", "env", "app", "held", "held-env")
HELD_USES = ("held", "held-env")


def _trust_dir() -> Path:
    d = paths.vault_path() / ".trust"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _key_path() -> Path:
    return _trust_dir() / "secrets.key"


def _store_path() -> Path:
    return _trust_dir() / "secrets.json"


def _load_or_create_key() -> bytes:
    kpath = _key_path()
    if kpath.exists():
        raw = kpath.read_bytes()
        if len(raw) == 32:
            paths.seal_private(kpath)
            return raw
        try:
            decoded = bytes.fromhex(raw.decode("ascii").strip())
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("corrupted secrets.key") from exc
        if len(decoded) == 32:
            paths.seal_private(kpath)
            return decoded
        raise ValueError("corrupted secrets.key length")
    key = os.urandom(32)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(str(kpath), flags, 0o600)
    except FileExistsError:
        return _load_or_create_key()
    try:
        os.write(fd, key.hex().encode("ascii") + b"\n")
    finally:
        os.close(fd)
    paths.seal_private(kpath)
    return key


def base_address(url: str) -> str:
    """Normalize an http/https base URL and reject userinfo, queries, or fragments."""
    raw = str(url or "").strip()
    if not raw:
        raise ValueError("url is required")
    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"unsupported url scheme: {parts.scheme!r}")
    if parts.username is not None or parts.password is not None:
        raise ValueError("url must not contain userinfo")
    if parts.query or parts.fragment:
        raise ValueError("base url must not contain query or fragment")
    host = (parts.hostname or "").strip().rstrip(".")
    if not host:
        raise ValueError("url host is required")
    ascii_host = host.encode("idna").decode("ascii").lower()
    if ":" in ascii_host and not ascii_host.startswith("["):
        ascii_host = f"[{ascii_host}]"
    port = parts.port
    default_port = 443 if scheme == "https" else 80
    netloc = ascii_host if (port is None or port == default_port) else f"{ascii_host}:{port}"
    path = parts.path.rstrip("/")
    return f"{scheme}://{netloc}{path}"


def clean_use(use: dict) -> dict:
    """Validate and normalize a SecretUse descriptor."""
    if not isinstance(use, dict):
        raise ValueError("use must be a dict")
    kind = str(use.get("kind") or "").strip()
    if kind not in VALID_USES:
        raise ValueError(f"invalid secret use kind: {kind!r}")
    if kind in ("http", "held"):
        return {"kind": kind, "url": base_address(str(use.get("url") or ""))}
    return {"kind": kind}


def seal_secret(ref: str, use: dict, value: str, key: bytes | None = None) -> str:
    """Encrypt `(ref, use, value)` into an authenticated `s1:` envelope."""
    ref = str(ref or "").strip()
    if not ref:
        raise ValueError("secret ref is required")
    if not isinstance(value, str):
        raise ValueError("secret value must be a string")
    if len(value) > MAX_SECRET_CHARS:
        raise ValueError(f"secret exceeds {MAX_SECRET_CHARS} characters")
    normalized_use = clean_use(use)
    master = key if key is not None else _load_or_create_key()
    nonce = os.urandom(12)
    payload = json.dumps(
        {"r": ref, "u": normalized_use, "v": value},
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    ct = AESGCM(master).encrypt(nonce, payload, ref.encode("utf-8"))
    blob = bytes([ENVELOPE_VERSION]) + nonce + ct
    return ENVELOPE_PREFIX + base64.b64encode(blob).decode("ascii")


def _unseal_envelope(ref: str, envelope: str, key: bytes | None = None) -> dict:
    if not isinstance(envelope, str) or not envelope.startswith(ENVELOPE_PREFIX):
        raise ValueError("invalid sealed secret envelope")
    try:
        blob = base64.b64decode(envelope[len(ENVELOPE_PREFIX):], validate=True)
    except Exception as exc:
        raise ValueError(f"invalid base64 envelope: {exc}") from exc
    if len(blob) < 1 + 12 + 16:
        raise ValueError("truncated sealed secret envelope")
    if blob[0] != ENVELOPE_VERSION:
        raise ValueError(f"unsupported envelope version: {blob[0]}")
    nonce = blob[1:13]
    ct = blob[13:]
    master = key if key is not None else _load_or_create_key()
    try:
        raw = AESGCM(master).decrypt(nonce, ct, ref.encode("utf-8"))
    except InvalidTag as exc:
        raise ValueError("sealed secret integrity check failed") from exc
    data = json.loads(raw.decode("utf-8"))
    if data.get("r") != ref:
        raise ValueError("sealed secret ref mismatch")
    return data


def _load_store() -> dict:
    data = paths.read_json(_store_path(), default={})
    if not isinstance(data, dict):
        return {"version": 1, "secrets": {}}
    secrets_map = data.get("secrets")
    if not isinstance(secrets_map, dict):
        secrets_map = {}
    return {"version": 1, "secrets": secrets_map}


def _save_store(data: dict) -> None:
    spath = _store_path()
    paths.atomic_write(spath, json.dumps(data, indent=2, sort_keys=True) + "\n")
    paths.seal_private(spath)


def put_secret(ref: str, use: dict, value: str) -> None:
    """Seal and store a secret under `ref`."""
    ref = str(ref or "").strip()
    normalized_use = clean_use(use)
    envelope = seal_secret(ref, normalized_use, value)
    store = _load_store()
    store["secrets"][ref] = {
        "envelope": envelope,
        "use": normalized_use,
        "updated": paths.now(),
    }
    _save_store(store)


def open_sealed(ref: str, expected_use: dict) -> str:
    """Decrypt and verify a secret against `ref` and `expected_use`."""
    ref = str(ref or "").strip()
    asked = clean_use(expected_use)
    if asked["kind"] in HELD_USES:
        raise PermissionError(f"cannot open secret with held use {asked['kind']!r}")
    store = _load_store()
    entry = store["secrets"].get(ref)
    if not isinstance(entry, dict) or "envelope" not in entry:
        raise KeyError(f"secret {ref!r} not found")
    payload = _unseal_envelope(ref, entry["envelope"])
    got_use = clean_use(payload.get("u"))
    if got_use["kind"] in HELD_USES:
        raise PermissionError(f"secret {ref!r} is held and must be released first")
    if got_use != asked:
        raise ValueError(f"secret {ref!r} use mismatch: expected {asked}, got {got_use}")
    return str(payload["v"])


def release_held(ref: str) -> dict:
    """Promote a held secret (`held`->`http`, `held-env`->`env`) by re-sealing it."""
    ref = str(ref or "").strip()
    store = _load_store()
    entry = store["secrets"].get(ref)
    if not isinstance(entry, dict) or "envelope" not in entry:
        raise KeyError(f"secret {ref!r} not found")
    payload = _unseal_envelope(ref, entry["envelope"])
    got_use = clean_use(payload.get("u"))
    if got_use["kind"] == "held":
        next_use = {"kind": "http", "url": got_use["url"]}
    elif got_use["kind"] == "held-env":
        next_use = {"kind": "env"}
    else:
        next_use = got_use
    entry["envelope"] = seal_secret(ref, next_use, str(payload["v"]))
    entry["use"] = next_use
    entry["updated"] = paths.now()
    _save_store(store)
    return next_use


def delete_secret(ref: str) -> bool:
    """Remove a secret by `ref`. Returns True if it existed."""
    ref = str(ref or "").strip()
    store = _load_store()
    existed = ref in store["secrets"]
    if existed:
        del store["secrets"][ref]
        _save_store(store)
    return existed


def list_secrets() -> list:
    """List sealed secret references and non-sensitive metadata only."""
    store = _load_store()
    rows = []
    for ref in sorted(store["secrets"]):
        entry = store["secrets"][ref] or {}
        rows.append({
            "ref": ref,
            "use": entry.get("use", {}),
            "updated": entry.get("updated", ""),
        })
    return rows
