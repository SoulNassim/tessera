"""Generation services the user signs in to instead of pasting an API key (ElevenLabs, Meshy, fal, Higgsfield, Tripo).

Each one runs a hosted MCP server behind OAuth. Tessera signs in like any MCP client: it discovers the server's
authorization server, registers itself (dynamic registration when offered, otherwise the client metadata
document Tessera publishes on its website, or a client id the service registered by hand with a loopback callback), runs the authorization-code flow with PKCE in the user's browser,
and keeps the tokens on this computer. Tess then sees each connected service's tools and can call
them, so a new service is one entry in SERVICES, with no code per provider.
"""

from __future__ import annotations

import base64
import hashlib
import html
import http.server
import json
import logging
import secrets
import socket
import subprocess
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from forge import brand, meshy_login
from forge.config import get_config_dir, write_secret_file

SERVICES: dict[str, dict[str, str]] = {
    "elevenlabs": {"label": "ElevenLabs", "url": "https://api.elevenlabs.io/v1/mcp", "makes": "Images, video, voices and sound effects",
                   "scope": "flows image_video_generation text_to_speech voice_generation speech_history_read"},
    # Meshy only lets its own apps sign in, so Tessera uses the Meshy CLI's login (forge/meshy_login.py) for its Meshy models.
    "meshy": {"label": "Meshy", "login": "meshy-cli", "makes": "3D models, textures, rigs and animations"},
    "fal": {"label": "fal", "url": "https://mcp.fal.ai/mcp-relay", "makes": "Hundreds of image, video, 3D and audio models"},
    "higgsfield": {"label": "Higgsfield", "url": "https://mcp.higgsfield.ai/mcp", "makes": "Images and cinematic video"},
    # Tripo Studio's MCP has neither dynamic registration nor metadata documents: it only takes client ids Tripo
    # registers by hand, each with one loopback callback. Tessera borrows the Claude Code one
    # (http://localhost:3000/callback) until Tripo registers a Tessera id; `_loopback` catches that callback.
    "tripo": {"label": "Tripo", "url": "https://msapi.tripo3d.ai/mcp", "makes": "3D models, textures, rigs and animations",
              "client_id": "studio-claude-code", "callback_port": "3000"},
}
# Tessera's client metadata document, for servers without dynamic registration. Served by GitHub Pages from docs/.
CLIENT_METADATA_URL = brand.SITE + "oauth/client.json"
CALLBACK_PATH = "/api/services/callback"
PROTOCOL_VERSION = "2025-06-18"
# The version each service agreed to, when it is not ours (Tripo only takes 2025-11-25 and newer).
_versions: dict[str, str] = {}


def _version(service: str) -> str:
    return _versions.get(service, PROTOCOL_VERSION)


def _supported_versions(text: str) -> list[str]:
    """The versions a server lists when it refuses ours: "Unsupported protocol version (supported versions: a,b)"."""
    import re

    return sorted(set(re.findall(r"\d{4}-\d{2}-\d{2}", text if "version" in text.lower() else "")))
TIMEOUT = httpx.Timeout(60.0, connect=15.0)
MAX_RESULT_CHARS = 12000

log = logging.getLogger(__name__)
_lock = threading.RLock()
_pending: dict[str, dict[str, Any]] = {}  # OAuth state -> {service, verifier, redirect_uri, started}
_sessions: dict[str, str] = {}  # service -> MCP session id
_tools: dict[str, tuple[float, list[dict[str, Any]]]] = {}


class ServiceError(RuntimeError):
    pass


# ---------- storage ----------

def _path():
    return get_config_dir() / "services.json"


def _load() -> dict[str, Any]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict[str, Any]) -> None:
    write_secret_file(_path(), json.dumps(data, indent=2))


def _update(service: str, fields: dict[str, Any]) -> dict[str, Any]:
    with _lock:
        data = _load()
        data[service] = data.get(service, {}) | fields
        _save(data)
        return data[service]


def status() -> list[dict[str, Any]]:
    data = _load()
    out = []
    for sid, spec in SERVICES.items():
        entry = data.get(sid, {})
        tools = _tools.get(sid)
        if spec.get("login") == "meshy-cli":
            # Powers Tessera's own Meshy models, not chat tools.
            out.append({"id": sid, "label": spec["label"], "makes": spec["makes"], "connected": meshy_login.signed_in(),
                        "pending": meshy_login.logging_in(), "error": "", "account": "", "tools": None, "use": "generators"})
            continue
        out.append({"id": sid, "label": spec["label"], "makes": spec["makes"], "connected": bool(entry.get("tokens")),
                    "error": entry.get("error", ""), "account": entry.get("account", ""), "tools": len(tools[1]) if tools else None, "use": "chat"})
    return out


def connected() -> list[str]:
    data = _load()
    return [sid for sid, spec in SERVICES.items() if "url" in spec and data.get(sid, {}).get("tokens")]


def disconnect(service: str) -> None:
    if _spec(service).get("login") == "meshy-cli":
        meshy_login.sign_out()
        return
    with _lock:
        data = _load()
        data.pop(service, None)
        _save(data)
    _sessions.pop(service, None)
    _tools.pop(service, None)


# ---------- OAuth ----------

def _spec(service: str) -> dict[str, str]:
    if service not in SERVICES or "url" not in SERVICES[service] and "login" not in SERVICES[service]:
        raise ServiceError(f"Unknown service '{service}'.")
    return SERVICES[service]


def _get_json(client: httpx.Client, url: str) -> dict[str, Any] | None:
    try:
        resp = client.get(url)
    except httpx.HTTPError:
        return None
    if resp.status_code != 200:
        return None
    try:
        data = resp.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def discover(service: str) -> dict[str, Any]:
    """The server's protected-resource metadata and its authorization server's metadata (RFC 9728, RFC 8414)."""
    url = _spec(service)["url"]
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    with httpx.Client(timeout=TIMEOUT, follow_redirects=True) as client:
        resource = _get_json(client, f"{origin}/.well-known/oauth-protected-resource{parts.path}") or _get_json(client, f"{origin}/.well-known/oauth-protected-resource")
        if not resource or not resource.get("authorization_servers"):
            raise ServiceError(f"{_spec(service)['label']} doesn't publish how to sign in.")
        issuer = str(resource["authorization_servers"][0]).rstrip("/")
        issuer_parts = urlsplit(issuer)
        issuer_origin = f"{issuer_parts.scheme}://{issuer_parts.netloc}"
        auth = (_get_json(client, f"{issuer_origin}/.well-known/oauth-authorization-server{issuer_parts.path}")
                or _get_json(client, f"{issuer}/.well-known/oauth-authorization-server")
                or _get_json(client, f"{issuer}/.well-known/openid-configuration"))
    if not auth or not auth.get("authorization_endpoint") or not auth.get("token_endpoint"):
        raise ServiceError(f"Could not read {_spec(service)['label']}'s sign-in settings.")
    return {"resource": resource, "auth": auth}


def _register(service: str, auth: dict[str, Any], redirect_uri: str) -> dict[str, str]:
    """A client id for this redirect: dynamic registration (RFC 7591) when offered, else Tessera's metadata document."""
    saved = _load().get(service, {}).get("client") or {}
    if saved.get("redirect_uri") == redirect_uri and saved.get("client_id"):
        return saved
    if auth.get("registration_endpoint"):
        body = {"client_name": brand.NAME, "client_uri": brand.SITE, "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"], "token_endpoint_auth_method": "none"}
        with httpx.Client(timeout=TIMEOUT) as client:
            resp = client.post(auth["registration_endpoint"], json=body)
        if resp.status_code >= 400:
            raise ServiceError(f"{_spec(service)['label']} refused to register Tessera ({resp.status_code}): {resp.text[:200]}")
        data = resp.json()
        client_info = {"client_id": data["client_id"], "client_secret": data.get("client_secret") or "", "redirect_uri": redirect_uri}
    elif auth.get("client_id_metadata_document_supported"):
        client_info = {"client_id": CLIENT_METADATA_URL, "client_secret": "", "redirect_uri": redirect_uri}
    else:
        raise ServiceError(f"{_spec(service)['label']} doesn't let apps like Tessera sign in yet. Use an API key instead.")
    _update(service, {"client": client_info})
    return client_info


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def start_sign_in(service: str, redirect_uri: str) -> str:
    """The URL to open in the browser. The callback finishes with `finish_sign_in`."""
    spec = _spec(service)
    if spec.get("login") == "meshy-cli":
        try:
            return meshy_login.start()
        except (meshy_login.MeshyLoginError, OSError, subprocess.SubprocessError) as exc:
            raise ServiceError(str(exc)) from exc
    meta = discover(service)
    auth, resource = meta["auth"], meta["resource"]
    if spec.get("client_id"):
        # A client id the service registered by hand, tied to its own loopback callback.
        redirect_uri = f"http://localhost:{spec['callback_port']}/callback"
        _loopback(int(spec["callback_port"]))
        client_info = {"client_id": spec["client_id"], "client_secret": "", "redirect_uri": redirect_uri}
        _update(service, {"client": client_info})
    else:
        client_info = _register(service, auth, redirect_uri)
    verifier, challenge = _pkce()
    state = secrets.token_urlsafe(24)
    scopes = spec.get("scope") or " ".join(resource.get("scopes_supported") or auth.get("scopes_supported") or [])
    if "offline_access" in (auth.get("scopes_supported") or []) and "offline_access" not in scopes.split():
        scopes = f"{scopes} offline_access".strip()
    with _lock:
        for key in [k for k, v in _pending.items() if time.time() - v["started"] > SIGN_IN_TTL_S]:
            _pending.pop(key, None)
        _pending[state] = {"service": service, "verifier": verifier, "redirect_uri": redirect_uri, "started": time.time(), "auth": auth}
    params = {"response_type": "code", "client_id": client_info["client_id"], "redirect_uri": redirect_uri, "state": state,
              "code_challenge": challenge, "code_challenge_method": "S256", "resource": spec["url"]}
    if scopes:
        params["scope"] = scopes
    return f"{auth['authorization_endpoint']}?{urlencode(params)}"


def _token_request(service: str, auth: dict[str, Any], form: dict[str, str]) -> dict[str, Any]:
    client_info = _load().get(service, {}).get("client") or {}
    form = form | {"client_id": client_info.get("client_id", ""), "resource": _spec(service)["url"]}
    if client_info.get("client_secret"):
        form["client_secret"] = client_info["client_secret"]
    with httpx.Client(timeout=TIMEOUT) as client:
        resp = client.post(auth["token_endpoint"], data=form, headers={"Accept": "application/json"})
    if resp.status_code >= 400:
        raise ServiceError(f"{_spec(service)['label']} sign-in failed ({resp.status_code}): {resp.text[:200]}")
    data = resp.json()
    if not data.get("access_token"):
        raise ServiceError(f"{_spec(service)['label']} sent no access token.")
    return {"access_token": data["access_token"], "refresh_token": data.get("refresh_token") or "",
            "expires_at": time.time() + float(data.get("expires_in") or 3600) - 60}


def finish_sign_in(state: str, code: str) -> str:
    """Exchange the code from the browser callback for tokens. Returns the service id."""
    with _lock:
        pending = _pending.pop(state, None)
    if not pending:
        raise ServiceError("This sign-in link expired. Start it again from Tessera.")
    service = pending["service"]
    tokens = _token_request(service, pending["auth"], {"grant_type": "authorization_code", "code": code,
                                                       "redirect_uri": pending["redirect_uri"], "code_verifier": pending["verifier"]})
    _update(service, {"tokens": tokens, "auth": {"token_endpoint": pending["auth"]["token_endpoint"]}, "error": "", "connected_at": time.time()})
    _sessions.pop(service, None)
    _tools.pop(service, None)
    return service


def callback_page(title: str, text: str, ok: bool) -> str:
    """The page the browser shows after signing in, from Tessera's own callback or a loopback one."""
    return ("<!doctype html><meta charset=utf-8><title>Tessera</title><body style=\"margin:0;display:grid;place-items:center;height:100vh;"
            "background:#070708;color:#f4f4f5;font:16px system-ui\"><div style=\"text-align:center;max-width:420px\">"
            f"<div style=\"font-size:46px\">{'🤜🤛' if ok else '⚠️'}</div><h1 style=\"font-size:24px\">{html.escape(title)}</h1>"
            f"<p style=\"color:#a1a1aa\">{html.escape(text)}</p></div>{'<script>setTimeout(()=>window.close(),1800)</script>' if ok else ''}")


def handle_callback(state: str, code: str, error: str = "", error_description: str = "") -> tuple[str, str, bool, str]:
    """Finish a sign-in from the browser's callback: (title, text, ok, service id or "")."""
    if error or not code:
        return "Sign-in cancelled", error_description or error or "No code came back. Try again from Tessera.", False, ""
    try:
        service = finish_sign_in(state, code)
    except (ServiceError, httpx.HTTPError) as exc:
        return "Sign-in failed", str(exc), False, ""
    return f"{SERVICES[service]['label']} is connected", "Tessera can use it now. You can close this tab and go back to Tessera.", True, service


_loopbacks: dict[int, list[http.server.HTTPServer]] = {}
_loopback_timers: dict[int, threading.Timer] = {}
SIGN_IN_TTL_S = 1800  # how long a started sign-in (and its loopback listener) waits for the browser
LOOPBACK_TTL_S = SIGN_IN_TTL_S


def _arm_loopback_timer(port: int, servers: list[http.server.HTTPServer]) -> None:
    """(Re)start the countdown that closes the listener; each new sign-in gets the full time again."""
    with _lock:
        old = _loopback_timers.pop(port, None)
        if old:
            old.cancel()
        timer = threading.Timer(LOOPBACK_TTL_S, _stop_loopback, args=(port, servers))
        timer.daemon = True
        _loopback_timers[port] = timer
    timer.start()


def _loopback(port: int) -> None:
    """Listen on localhost:<port> for one sign-in's /callback (both IPv4 and IPv6, since browsers may resolve
    localhost to either), then stop. Kept for LOOPBACK_TTL_S so a slow sign-in still lands."""
    with _lock:
        running = _loopbacks.get(port)
    if running:
        _arm_loopback_timer(port, running)
        return

    class Handler(http.server.BaseHTTPRequestHandler):
        def _send(self, status: int, title: str, text: str, ok: bool) -> None:
            body = callback_page(title, text, ok).encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 — http.server's name
            parts = urlsplit(self.path)
            log.info("Sign-in callback on port %s: %s", port, parts.path)
            if parts.path.rstrip("/") != "/callback":
                self._send(404, "Not a sign-in page", "This address only finishes a sign-in started from Tessera.", False)
                return
            query = {k: v[0] for k, v in parse_qs(parts.query).items()}
            try:
                title, text, ok, _ = handle_callback(query.get("state", ""), query.get("code", ""), query.get("error", ""),
                                                     query.get("error_description", ""))
            except Exception as exc:  # a crash here would leave the browser on an empty page
                log.exception("Sign-in callback failed")
                title, text, ok = "Sign-in failed", str(exc) or exc.__class__.__name__, False
            self._send(200 if ok else 400, title, text, ok)
            if ok:
                threading.Thread(target=_stop_loopback, args=(port,), daemon=True).start()

        def log_message(self, *args: Any) -> None:
            pass

    class V6Server(http.server.ThreadingHTTPServer):
        address_family = socket.AF_INET6

    servers: list[http.server.HTTPServer] = []
    try:
        servers.append(http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler))
    except OSError as exc:
        raise ServiceError(f"Tessera needs port {port} free to finish this sign-in, and something else is using it. "
                           f"Close that app (often a dev server) and try again.") from exc
    try:
        servers.append(V6Server(("::1", port), Handler))
    except OSError:
        pass  # no IPv6 loopback here; 127.0.0.1 is enough
    with _lock:
        _loopbacks[port] = servers
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    _arm_loopback_timer(port, servers)


def _stop_loopback(port: int, only: list[http.server.HTTPServer] | None = None) -> None:
    """Close the listener on `port`; with `only`, just when it is still that one (an old timer leaves a newer one alone)."""
    with _lock:
        if only is not None and _loopbacks.get(port) is not only:
            return
        servers = _loopbacks.pop(port, [])
        timer = _loopback_timers.pop(port, None)
    if timer:
        timer.cancel()
    for server in servers:
        server.shutdown()
        server.server_close()


def _access_token(service: str, force_refresh: bool = False) -> str:
    entry = _load().get(service, {})
    tokens = entry.get("tokens")
    if not tokens:
        raise ServiceError(f"Sign in to {_spec(service)['label']} first (Settings → Generators).")
    if force_refresh or time.time() >= float(tokens.get("expires_at") or 0):
        if not tokens.get("refresh_token"):
            _update(service, {"tokens": None, "error": "Signed out: sign in again."})
            raise ServiceError(f"{_spec(service)['label']} signed you out. Sign in again in Settings → Generators.")
        try:
            fresh = _token_request(service, entry.get("auth") or {}, {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]})
        except (ServiceError, httpx.HTTPError) as exc:
            _update(service, {"tokens": None, "error": "Signed out: sign in again."})
            raise ServiceError(f"{_spec(service)['label']} signed you out. Sign in again in Settings → Generators.") from exc
        fresh["refresh_token"] = fresh["refresh_token"] or tokens["refresh_token"]
        _update(service, {"tokens": fresh, "error": ""})
        return fresh["access_token"]
    return tokens["access_token"]


# ---------- MCP over Streamable HTTP ----------

def _parse(resp: httpx.Response, request_id: int) -> dict[str, Any]:
    if "text/event-stream" in resp.headers.get("content-type", ""):
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                try:
                    message = json.loads(line[5:].strip())
                except ValueError:
                    continue
                if isinstance(message, dict) and message.get("id") == request_id:
                    return message
        raise ServiceError("The service closed the stream without answering.")
    return resp.json() if resp.content else {}


def _post(service: str, payload: dict[str, Any], retry: bool = True) -> httpx.Response:
    headers = {"Authorization": f"Bearer {_access_token(service)}", "Accept": "application/json, text/event-stream",
               "Content-Type": "application/json", "MCP-Protocol-Version": _version(service)}
    if _sessions.get(service) and payload.get("method") != "initialize":
        headers["Mcp-Session-Id"] = _sessions[service]
    with httpx.Client(timeout=httpx.Timeout(300.0, connect=15.0)) as client:
        resp = client.post(_spec(service)["url"], json=payload, headers=headers)
    if resp.status_code == 401 and retry:
        _access_token(service, force_refresh=True)
        return _post(service, payload, retry=False)
    return resp


def _initialize(service: str) -> None:
    def start() -> httpx.Response:
        return _post(service, {"jsonrpc": "2.0", "id": 0, "method": "initialize",
                               "params": {"protocolVersion": _version(service), "capabilities": {},
                                          "clientInfo": {"name": "Tessera Studio", "version": "2"}}})

    resp = start()
    offered = _supported_versions(resp.text) if resp.status_code == 400 else []
    if offered and _version(service) not in offered:
        # Take the oldest version it speaks: the nearest to the one Tessera was written against.
        _versions[service] = offered[0]
        resp = start()
    if resp.status_code >= 400:
        raise ServiceError(f"{_spec(service)['label']} error {resp.status_code}: {resp.text[:200]}")
    message = _parse(resp, 0)
    agreed = str((message.get("result") or {}).get("protocolVersion") or "")
    if agreed and agreed != _version(service):
        _versions[service] = agreed
    if "error" in message:
        raise ServiceError(f"{_spec(service)['label']}: {message['error'].get('message', message['error'])}")
    if resp.headers.get("mcp-session-id"):
        _sessions[service] = resp.headers["mcp-session-id"]
    _post(service, {"jsonrpc": "2.0", "method": "notifications/initialized"})


def request(service: str, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """One JSON-RPC call; starts (or restarts) the MCP session when needed."""
    for attempt in range(2):
        if service not in _sessions:
            _initialize(service)
        request_id = secrets.randbelow(1_000_000) + 1
        resp = _post(service, {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})
        if resp.status_code in (400, 404) and _sessions.get(service) and attempt == 0:
            _sessions.pop(service, None)  # session expired on the server
            continue
        if resp.status_code >= 400:
            raise ServiceError(f"{_spec(service)['label']} error {resp.status_code}: {resp.text[:300]}")
        message = _parse(resp, request_id)
        if "error" in message:
            raise ServiceError(f"{_spec(service)['label']}: {message['error'].get('message', message['error'])}")
        return message.get("result") or {}
    raise ServiceError(f"{_spec(service)['label']} keeps dropping the session.")


def list_tools(service: str, fresh: bool = False) -> list[dict[str, Any]]:
    cached = _tools.get(service)
    if cached and not fresh and time.time() - cached[0] < 600:
        return cached[1]
    tools: list[dict[str, Any]] = []
    cursor = None
    for _ in range(10):
        result = request(service, "tools/list", {"cursor": cursor} if cursor else {})
        tools += [t for t in result.get("tools") or [] if isinstance(t, dict)]
        cursor = result.get("nextCursor")
        if not cursor:
            break
    _tools[service] = (time.time(), tools)
    return tools


GENERATION_WORDS = ("generate", "image", "video", "3d", "speech", "audio", "music", "sound", "voice", "upload", "status", "job", "model")


def tool_summary(service: str, query: str = "") -> str:
    """Tool names with the first line of each description, for the chat. Generation tools come first, since a
    service can have well over a hundred tools and the list gets cut; `query` keeps only matching tools."""
    tools = list_tools(service)
    words = [w for w in query.lower().split() if w]
    if words:
        tools = [t for t in tools if any(w in f"{t.get('name')} {t.get('description')}".lower() for w in words)]
    tools.sort(key=lambda t: not any(w in str(t.get("name") or "").lower() for w in GENERATION_WORDS))
    lines = [f"  - {t.get('name')}: {' '.join(str(t.get('description') or '').split())[:140]}" for t in tools]
    head = f"{len(tools)} tools{f' matching {query!r}' if words else ''} (generation tools first; pass query to search):"
    return "\n".join([head, *lines])


def tool_schema(service: str, name: str) -> dict[str, Any]:
    for t in list_tools(service):
        if t.get("name") == name:
            return {"name": name, "description": t.get("description", ""), "inputSchema": t.get("inputSchema", {})}
    raise ServiceError(f"{_spec(service)['label']} has no tool '{name}'.")


def call_tool(service: str, name: str, arguments: dict[str, Any]) -> str:
    """Run a tool; returns its text (and any links) for the chat."""
    result = request(service, "tools/call", {"name": name, "arguments": arguments or {}})
    parts = []
    for item in result.get("content") or []:
        kind = item.get("type")
        if kind == "text":
            parts.append(str(item.get("text") or ""))
        elif kind == "resource_link":
            parts.append(f"[file] {item.get('uri')}")
        elif kind == "resource":
            res = item.get("resource") or {}
            parts.append(str(res.get("text") or f"[file] {res.get('uri')}"))
        elif kind in ("image", "audio"):
            parts.append(f"[{kind} returned inline, {item.get('mimeType', '')}]")
    if result.get("structuredContent") and not parts:
        parts.append(json.dumps(result["structuredContent"])[:MAX_RESULT_CHARS])
    text = "\n".join(p for p in parts if p).strip() or "(no output)"
    if result.get("isError"):
        raise ServiceError(text[:600])
    return text[:MAX_RESULT_CHARS]


def call_tool_data(service: str, name: str, arguments: dict[str, Any]) -> Any:
    """Run a tool for Tessera itself: its structured result, or its text parsed as JSON when it is JSON."""
    result = request(service, "tools/call", {"name": name, "arguments": arguments or {}})
    texts = [str(item.get("text") or "") for item in result.get("content") or [] if item.get("type") == "text"]
    if result.get("isError"):
        raise ServiceError(("\n".join(texts) or "The tool failed.")[:600])
    if isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    for text in texts:
        try:
            return json.loads(text)
        except ValueError:
            continue
    return {"text": "\n".join(texts)}
