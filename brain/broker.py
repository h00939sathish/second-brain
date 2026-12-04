# -*- coding: utf-8 -*-
"""Loopback capability broker for upstream API integrations.

Workers never see raw API keys: they receive an ephemeral per-dispatch
capability token (`BRAIN_BROKER_TOKEN`) and call `BRAIN_BROKER_URL/i/<id>/...`.
The broker verifies the token, confines paths under the registered `base_url`,
opens the sealed secret only for that exact HTTP base URL, strips worker auth/
cookies, injects upstream auth, and forwards without following redirects.
"""

import base64
import hmac
import http.server
import json
import re
import secrets
import threading
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from . import paths, sealed_secrets

MAX_BODY_BYTES = 10 * 1024 * 1024
UPSTREAM_TIMEOUT_SECONDS = 30
AUTH_MODES = ("none", "bearer", "header", "prefix", "query", "basic")
HOP_BY_HOP = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade",
})
STRIP_REQUEST_HEADERS = HOP_BY_HOP | frozenset({
    "authorization", "x-brain-broker-token", "host", "cookie", "content-length",
})
STRIP_RESPONSE_HEADERS = HOP_BY_HOP | frozenset({
    "content-encoding", "content-length", "set-cookie",
})
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def _integrations_path() -> Path:
    return paths.meta_path() / "integrations.json"


def _load_registry() -> dict:
    data = paths.read_json(_integrations_path(), default={})
    if not isinstance(data, dict):
        return {"version": 1, "integrations": {}}
    entries = data.get("integrations")
    if not isinstance(entries, dict):
        entries = {}
    return {"version": 1, "integrations": entries}


def _save_registry(data: dict) -> None:
    paths.write_json(_integrations_path(), data)


def register_integration(
    integration_id: str,
    base_url: str,
    auth_mode: str = "bearer",
    header_name: str = "",
    query_param: str = "",
    secret_value: str = "",
    enabled: bool = True,
    held: bool = False,
) -> dict:
    """Register an upstream integration and optionally seal its secret."""
    iid = str(integration_id or "").strip().lower()
    if not _ID_RE.match(iid):
        raise ValueError(f"invalid integration id: {integration_id!r}")
    mode = str(auth_mode or "bearer").strip().lower()
    if mode not in AUTH_MODES:
        raise ValueError(f"invalid auth_mode: {auth_mode!r}")
    normalized_url = sealed_secrets.base_address(base_url)
    secret_ref = f"int:{iid}" if (mode != "none" or secret_value) else ""
    if secret_value:
        use = {"kind": "held" if held else "http", "url": normalized_url}
        sealed_secrets.put_secret(secret_ref, use, secret_value)

    reg = _load_registry()
    entry = {
        "id": iid,
        "base_url": normalized_url,
        "auth_mode": mode,
        "header_name": str(header_name or "").strip(),
        "query_param": str(query_param or "").strip(),
        "enabled": bool(enabled),
        "secret_ref": secret_ref,
        "updated": paths.now(),
    }
    reg["integrations"][iid] = entry
    _save_registry(reg)
    return dict(entry)


def get_integration(integration_id: str) -> dict | None:
    iid = str(integration_id or "").strip().lower()
    entry = _load_registry()["integrations"].get(iid)
    return dict(entry) if isinstance(entry, dict) else None


def list_integrations(enabled_only: bool = False) -> list:
    reg = _load_registry()["integrations"]
    out = []
    for iid in sorted(reg):
        entry = reg[iid]
        if not isinstance(entry, dict):
            continue
        if enabled_only and not entry.get("enabled", True):
            continue
        out.append(dict(entry))
    return out


def remove_integration(integration_id: str) -> bool:
    iid = str(integration_id or "").strip().lower()
    reg = _load_registry()
    existed = iid in reg["integrations"]
    if existed:
        entry = reg["integrations"].pop(iid)
        _save_registry(reg)
        ref = (entry or {}).get("secret_ref")
        if ref:
            sealed_secrets.delete_secret(ref)
    return existed


def resolve_upstream_url(base_url: str, rel_path: str, query_string: str = "") -> str:
    """Confine `rel_path` strictly under `base_url`, blocking traversal and scheme injection."""
    base = sealed_secrets.base_address(base_url)
    raw = str(rel_path or "")
    decoded = unquote(raw)
    for candidate in (raw, decoded):
        if "://" in candidate or candidate.startswith("//") or "\\" in candidate:
            raise ValueError("invalid upstream path")
        for seg in candidate.split("/"):
            if seg in ("..", "."):
                raise ValueError("path traversal is not allowed")

    cleaned_rel = raw.lstrip("/")
    joined = f"{base}/{cleaned_rel}" if cleaned_rel else base
    base_parts = urlsplit(base)
    target_parts = urlsplit(joined)
    if target_parts.scheme != base_parts.scheme or target_parts.netloc != base_parts.netloc:
        raise ValueError("upstream origin mismatch")
    base_path = base_parts.path.rstrip("/")
    target_path = target_parts.path
    if base_path and not (target_path == base_path or target_path.startswith(base_path + "/")):
        raise ValueError("upstream path escapes base_url")
    return urlunsplit((target_parts.scheme, target_parts.netloc, target_path, query_string, ""))


def _inject_auth(entry: dict, url: str, headers: dict) -> tuple[str, dict]:
    mode = entry.get("auth_mode", "none")
    if mode == "none":
        return url, headers
    ref = entry.get("secret_ref") or f"int:{entry['id']}"
    secret = sealed_secrets.open_sealed(ref, {"kind": "http", "url": entry["base_url"]})
    out_headers = dict(headers)
    if mode == "bearer":
        out_headers["Authorization"] = f"Bearer {secret}"
    elif mode == "header":
        hname = entry.get("header_name") or "X-API-Key"
        out_headers[hname] = secret
    elif mode == "prefix":
        hname = entry.get("header_name") or "Authorization"
        out_headers[hname] = secret
    elif mode == "basic":
        encoded = base64.b64encode(secret.encode("utf-8")).decode("ascii")
        out_headers["Authorization"] = f"Basic {encoded}"
    elif mode == "query":
        qname = entry.get("query_param") or "api_key"
        parts = urlsplit(url)
        pairs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != qname]
        pairs.append((qname, secret))
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), ""))
    return url, out_headers


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirectHandler)


class IntegrationBroker:
    """Loopback-only HTTP proxy issuing per-worker capability tokens."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0):
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError(f"broker must bind loopback only, got {host!r}")
        self.host = host
        self.port = int(port)
        self._lock = threading.Lock()
        self._by_token: dict[str, dict] = {}
        self._by_worker: dict[str, str] = {}
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        if self._server is None:
            raise RuntimeError("broker is not running")
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def grant(self, worker_id: str, allowed_ids: list[str] | tuple[str, ...]) -> str:
        wid = str(worker_id or "").strip()
        if not wid:
            raise ValueError("worker_id is required")
        allowed = frozenset(str(i).strip().lower() for i in (allowed_ids or []) if str(i).strip())
        token = secrets.token_urlsafe(32)
        with self._lock:
            prev = self._by_worker.pop(wid, None)
            if prev:
                self._by_token.pop(prev, None)
            self._by_worker[wid] = token
            self._by_token[token] = {"worker_id": wid, "allowed": allowed}
        return token

    def revoke(self, worker_id: str) -> None:
        wid = str(worker_id or "").strip()
        with self._lock:
            tok = self._by_worker.pop(wid, None)
            if tok:
                self._by_token.pop(tok, None)

    def _authenticate(self, headers) -> dict | None:
        supplied = headers.get("X-Brain-Broker-Token") or ""
        if not supplied:
            auth = headers.get("Authorization") or ""
            if auth.lower().startswith("bearer "):
                supplied = auth[7:].strip()
        if not supplied:
            return None
        with self._lock:
            for tok, info in self._by_token.items():
                if hmac.compare_digest(tok, supplied):
                    return info
        return None

    def start(self) -> str:
        broker_self = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def _send_json(self, code: int, payload: dict) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _handle(self, method: str) -> None:
                client_ip = self.client_address[0]
                if not (client_ip.startswith("127.") or client_ip == "::1"):
                    return self._send_json(403, {"error": "loopback only"})
                grant_info = broker_self._authenticate(self.headers)
                if grant_info is None:
                    return self._send_json(401, {"error": "invalid or missing broker token"})

                parts = urlsplit(self.path)
                if parts.path == "/i" and method == "GET":
                    enabled = [
                        e["id"] for e in list_integrations(enabled_only=True)
                        if e["id"] in grant_info["allowed"]
                    ]
                    return self._send_json(200, {"integrations": enabled})

                if not parts.path.startswith("/i/"):
                    return self._send_json(404, {"error": "not found"})

                rest = parts.path[3:]
                if "/" in rest:
                    iid, rel_path = rest.split("/", 1)
                else:
                    iid, rel_path = rest, ""
                iid = iid.lower()
                if iid not in grant_info["allowed"]:
                    return self._send_json(403, {"error": f"integration {iid!r} not granted"})
                entry = get_integration(iid)
                if not entry or not entry.get("enabled", True):
                    return self._send_json(404, {"error": f"integration {iid!r} unavailable"})

                try:
                    upstream_url = resolve_upstream_url(entry["base_url"], rel_path, parts.query)
                except ValueError as exc:
                    return self._send_json(400, {"error": str(exc)})

                body = None
                clen_raw = self.headers.get("Content-Length")
                if clen_raw is not None:
                    try:
                        clen = int(clen_raw)
                    except ValueError:
                        return self._send_json(400, {"error": "invalid Content-Length"})
                    if clen < 0 or clen > MAX_BODY_BYTES:
                        return self._send_json(413, {"error": "payload too large"})
                    body = self.rfile.read(clen) if clen > 0 else b""

                fwd_headers = {
                    k: v for k, v in self.headers.items()
                    if k.lower() not in STRIP_REQUEST_HEADERS
                }
                try:
                    upstream_url, fwd_headers = _inject_auth(entry, upstream_url, fwd_headers)
                except (PermissionError, ValueError, KeyError) as exc:
                    return self._send_json(403, {"error": str(exc)})

                req = urllib.request.Request(upstream_url, data=body, headers=fwd_headers, method=method)
                try:
                    with _OPENER.open(req, timeout=UPSTREAM_TIMEOUT_SECONDS) as resp:
                        status = resp.status
                        resp_headers = list(resp.headers.items())
                        resp_body = resp.read(MAX_BODY_BYTES + 1)
                except urllib.error.HTTPError as err:
                    status = err.code
                    resp_headers = list(err.headers.items()) if err.headers else []
                    resp_body = err.read(MAX_BODY_BYTES + 1)
                except (urllib.error.URLError, TimeoutError, OSError) as exc:
                    return self._send_json(502, {"error": f"upstream error: {exc}"})

                if len(resp_body) > MAX_BODY_BYTES:
                    return self._send_json(502, {"error": "upstream response too large"})

                self.send_response(status)
                for hk, hv in resp_headers:
                    if hk.lower() in STRIP_RESPONSE_HEADERS:
                        continue
                    self.send_header(hk, hv)
                self.send_header("Content-Length", str(len(resp_body)))
                self.end_headers()
                self.wfile.write(resp_body)

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

            def do_PUT(self):
                self._handle("PUT")

            def do_PATCH(self):
                self._handle("PATCH")

            def do_DELETE(self):
                self._handle("DELETE")

            def log_message(self, *_args):
                pass

        class _Server(http.server.ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self._server = _Server((self.host, self.port), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.url

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
