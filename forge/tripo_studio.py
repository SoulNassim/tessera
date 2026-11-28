"""Tripo through the user's Tripo Studio sign-in (its hosted MCP server, OAuth), instead of an API key.

The Studio tools work on assets in the user's Tripo account: a picture or model is uploaded to a short-lived slot
first, a task makes a model (whose id comes back when the task succeeds), and an export task turns that model into a
file Tessera downloads. Each task takes an idempotency key, so a retry after a dropped connection finds the first
task instead of paying for a second. Replies are read loosely (ids are searched for by name), as Tripo only
documents the inputs.

The sign-in can't draw pictures from text: its image tools only redraw (four views, upscale, split). Text-to-image
stays on the API key (forge/tripo.py).
"""

from __future__ import annotations

import mimetypes
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator

import httpx

from forge import services

SERVICE = "tripo"
POLL_LIMIT_S = 1200
DONE = {"success", "succeeded", "completed", "complete", "done", "delivered", "finished"}
FAILED = {"failed", "failure", "error", "cancelled", "canceled", "banned", "expired", "rejected"}
# 3D models the sign-in offers: (family, name, note). HD is the detailed one, Smart Mesh the low-poly game one.
MODELS: dict[str, tuple[str, str, str]] = {
    "v3.1-20260211": ("hd", "Tripo 3.1", "Best detail"),
    "v3.0-20250812": ("hd", "Tripo 3.0", ""),
    "v2.5-20250123": ("hd", "Tripo 2.5", "Fastest"),
    "Nexus-v2.0-20260801": ("smart_mesh", "Smart Mesh 2", "Low-poly with quads, game-ready"),
    "Nexus-v1.0-20260214": ("smart_mesh", "Smart Mesh 1", "Low-poly"),
}
# What the Make 3D window can change, with the defaults it opens on. Each is a field of Tripo's model tools.
SETTINGS: dict[str, Any] = {"texture": True, "pbr": True, "texture_quality": "standard", "delight": False, "face_limit": 0,
                            "quad": False, "symmetry": False, "geometry_quality": "standard", "texture_size": 2048}
CHOICES = {"texture_quality": ["standard", "detailed", "extreme"], "geometry_quality": ["standard", "detailed"],
           "texture_size": [1024, 2048, 4096], "face_presets": [5000, 10000, 20000, 50000, 100000]}


def face_cap(version: str, quad: bool, detailed: bool = False) -> int:
    """The most faces Tripo accepts for a model."""
    if version.startswith("Nexus-v1"):
        return 20000
    if version.startswith("Nexus-v2"):
        return 25000 if quad else 50000
    return 50000 if quad else 2000000 if detailed and version.startswith("v3.1") else 1000000


def settings_for(version: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
    """The window's settings, cut to what this model takes (Tripo refuses a field a model doesn't have)."""
    s = {**SETTINGS, "quad": version.startswith("Nexus-v2"), **{k: v for k, v in (options or {}).items() if k in SETTINGS}}
    out: dict[str, Any] = {"texture": bool(s["texture"])}
    if out["texture"]:
        out["pbr"] = bool(s["pbr"])
        if s["texture_quality"] in CHOICES["texture_quality"]:
            out["texture_quality"] = s["texture_quality"]
        if s["delight"]:
            out["delight"] = True
    if not version.startswith("Nexus-v1"):
        out["quad"] = bool(s["quad"])
    if version.startswith("Nexus-v2"):
        out["symmetry"] = bool(s["symmetry"])
    detailed = version.startswith("v3.1") and s["geometry_quality"] == "detailed"
    if version.startswith("v3.1"):
        out["geometry_quality"] = "detailed" if detailed else "standard"
    faces = int(s["face_limit"] or 0)
    if faces:
        out["face_limit"] = max(500, min(faces, face_cap(version, bool(out.get("quad")), detailed)))
    return out


TOPOLOGIES = ("biped", "quadruped", "hexapod", "octopod", "avian", "serpentine", "aquatic", "others")

Notify = Callable[[str], None]


class StudioError(RuntimeError):
    pass


def signed_in() -> bool:
    return SERVICE in services.connected()


# ---------- reading replies ----------

def _walk(obj: Any) -> Iterator[tuple[str, Any]]:
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield key, value
            yield from _walk(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _walk(value)


def _first(obj: Any, *keys: str) -> Any:
    return next((v for k, v in _walk(obj) if k in keys and v not in (None, "", [])), None)


def _call(tool: str, arguments: dict[str, Any]) -> Any:
    if not signed_in():
        raise StudioError("Sign in to Tripo Studio first (Settings → Accounts → Tripo).")
    try:
        return services.call_tool_data(SERVICE, tool, arguments)
    except services.ServiceError as exc:
        raise StudioError(f"Tripo: {exc}") from exc


def _key() -> str:
    return f"tessera-{uuid.uuid4()}"


# ---------- uploads ----------

def _put(grant: Any, data: bytes, content_type: str) -> str:
    url, key = _first(grant, "upload_url"), _first(grant, "object_key")
    if not url or not key:
        raise StudioError("Tripo gave no upload slot.")
    headers = {str(k): str(v) for k, v in (_first(grant, "required_headers") or {}).items()} or {"Content-Type": content_type}
    resp = httpx.put(str(url), content=data, headers=headers, timeout=300)
    if resp.status_code >= 300:
        raise StudioError(f"Uploading to Tripo failed ({resp.status_code}).")
    return str(key)


def upload_image(path: Path) -> str:
    """Upload a PNG, JPEG or WebP; returns the key Tripo's tools take as image_key."""
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    if mime not in ("image/png", "image/jpeg", "image/webp"):
        raise StudioError(f"Tripo takes PNG, JPEG or WebP pictures, not {path.suffix}.")
    data = path.read_bytes()
    return _put(_call("tripo_create_image_upload_grant", {"content_type": mime, "size_bytes": len(data)}), data, mime)


def import_model(path: Path, notify: Notify | None = None) -> str:
    """Bring a model file into the Tripo account (to rig one Tripo didn't make); returns its model id."""
    fmt = path.suffix.lower().lstrip(".")
    data = path.read_bytes()
    key = _put(_call("tripo_create_model_upload_grant", {"format": fmt, "size_bytes": len(data)}), data, "application/octet-stream")
    return model_id(run_task("tripo_import_model", {"resource_key": key}, notify, "Importing the model into Tripo"))


# ---------- tasks ----------

def run_task(tool: str, arguments: dict[str, Any], notify: Notify | None = None, what: str = "Tripo") -> Any:
    """Start one task and wait for it; returns the finished task."""
    key = _key()
    started = _call(tool, {**arguments, "idempotency_key": key})
    task_id = _first(started, "task_id")
    if not task_id:
        # The reply was lost or odd: look the task up by its key rather than starting a second one.
        started = _call("tripo_get_model_task_by_idempotency_key", {"creation_tool": tool, "idempotency_key": key})
        task_id = _first(started, "task_id")
    if not task_id:
        raise StudioError(f"Tripo did not start the task: {str(started)[:300]}")
    deadline = time.time() + POLL_LIMIT_S
    while True:
        task = _call("tripo_get_model_task", {"task_id": str(task_id)})
        state = str(_first(task, "status", "state") or "").lower()
        if state in FAILED:
            reason = _first(task, "error_message", "error", "message", "reason") or state
            raise StudioError(f"Tripo could not finish it: {str(reason)[:300]}")
        if state in DONE:
            return task
        if notify:
            progress = _first(task, "progress", "percent")
            notify(f"{what}: {state or 'queued'}{f' ({progress}%)' if progress is not None else ''}")
        if time.time() > deadline:
            raise StudioError(f"{what} took too long. It may still finish in your Tripo account.")
        time.sleep(4.0)


def model_id(task: Any) -> str:
    ids = _first(task, "model_ids")
    found = ids[0] if isinstance(ids, list) and ids else _first(task, "model_id", "source_model_id")
    if not found:
        raise StudioError(f"Tripo finished but named no model: {str(task)[:300]}")
    return str(found)


def export(model: str, fmt: str = "glb", notify: Notify | None = None, texture_size: int = 0) -> bytes:
    """Export a model in the account to a file and download it."""
    extra = {"texture_size": texture_size} if texture_size in CHOICES["texture_size"] else {}
    task = run_task("tripo_export_model", {"source_model_id": model, "format": fmt, **extra, **({"texture_packaging": "embedded"} if fmt in ("fbx", "obj") else {})},
                    notify, "Exporting from Tripo")
    export_id = _first(task, "export_id")
    if not export_id:
        raise StudioError(f"Tripo's export named no file: {str(task)[:300]}")
    info = _call("tripo_get_model_export", {"export_id": str(export_id)})
    url = _first(info, "download_url", "url", "file_url")
    if not url:
        raise StudioError("Tripo's export has no download link yet.")
    with httpx.Client(follow_redirects=True, timeout=600) as client:
        resp = client.get(str(url))
        resp.raise_for_status()
        return resp.content


# ---------- what Tessera asks for ----------

def make_3d(version: str, prompt: str, references: list[Path], notify: Notify | None = None,
            options: dict[str, Any] | None = None) -> tuple[bytes, str]:
    """A 3D model from pictures (front first, then left and back) or, with none, from text. Returns (GLB, model id).
    `options` are the Make 3D window's settings (see SETTINGS)."""
    if version not in MODELS:
        raise StudioError(f"Tripo has no 3D model '{version}'.")
    family = MODELS[version][0]
    args: dict[str, Any] = {"family": family, "model_version": version, **settings_for(version, options)}
    pictures = [p for p in references if p.is_file()][:4]
    if len(pictures) > 1:
        keys = [upload_image(p) for p in pictures]
        args.update({side: key for side, key in zip(("front", "left", "back", "right"), keys)})
        tool = "tripo_multiview_to_model"
    elif pictures:
        args["image_key"] = upload_image(pictures[0])
        tool = "tripo_image_to_model"
    else:
        if not prompt.strip():
            raise StudioError("Tripo needs a picture or a description to make a model.")
        args["prompt_text"] = prompt[:2000]
        tool = "tripo_text_to_model"
    made = model_id(run_task(tool, args, notify, "Tripo is making the model"))
    size = int((options or {}).get("texture_size") or 0) if args["texture"] else 0
    return export(made, "glb", notify, size), made


def rig(model_path: Path, topology: str = "biped", spec: str = "tripo", notify: Notify | None = None) -> tuple[bytes, str]:
    """Rig a GLB: import it, rig it in Tripo, export the rigged model. Returns (GLB, rigged model id)."""
    source = import_model(model_path, notify)
    args = {"source_model_id": source, "topology": topology if topology in TOPOLOGIES else "biped"}
    if spec and spec != "tripo":
        args["spec"] = spec
    rigged = model_id(run_task("tripo_rig_model", args, notify, "Tripo is rigging the model"))
    return export(rigged, "glb", notify), rigged


_presets: list[dict[str, str]] = []


def presets() -> list[dict[str, str]]:
    """Every motion preset, read once: {"motion_id", "title", "topology"}."""
    if not _presets:
        token, seen = "", 0
        while seen < 20:
            page = _call("tripo_list_motion_presets", {"page_size": 50, **({"page_token": token} if token else {})})
            _presets.extend(m for m in (page or {}).get("motions") or [] if m.get("motion_id"))
            token, seen = str((page or {}).get("next_page_token") or ""), seen + 1
            if not token:
                break
    return _presets


def motion_for(preset: str, topology: str = "biped") -> str:
    """The Studio motion id for a Tessera preset id ("preset:walk" or "preset:quadruped:walk")."""
    parts = preset.split(":")
    name = parts[-1].lower()
    body = parts[1] if len(parts) == 3 else topology
    hit = next((m["motion_id"] for m in presets() if m["motion_id"].lower() == f"preset:{body}:{name}"), "")
    hit = hit or next((m["motion_id"] for m in presets() if m.get("topology") == body and str(m.get("title") or "").lower() == name), "")
    if not hit:
        names = sorted({m["motion_id"].split(":")[-1] for m in presets() if m.get("topology") == body})
        raise StudioError(f"Tripo Studio has no '{name}' move for {body} rigs. It has: {', '.join(names[:40])}.")
    return hit


def animate(rigged: str, preset: str, topology: str = "biped", notify: Notify | None = None) -> bytes:
    """One preset move on a rigged model in the account; returns the animated GLB."""
    task = run_task("tripo_retarget_model", {"source_model_id": rigged, "motion_id": motion_for(preset, topology), "motion_source": "preset"},
                    notify, "Tripo is animating")
    # The animated model is named under retarget_result; the task may also carry the source model's id.
    animated = _first(_first(task, "retarget_result"), "model_id") or model_id(task)
    return export(str(animated), "glb", notify)
