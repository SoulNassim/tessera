"""Sub-assets: asset pages that belong to another asset, such as a character's in-game forms under its splash art.

A sub-asset is an ordinary asset page kept in its parent's own folder: `art/heroes/aria.md` is the parent and
`art/heroes/aria/top-down.md` a sub-asset, whose outputs go in `art/heroes/aria/top-down/` as usual. Folder listings
already hide an asset's folder, so the wall shows one tile per parent. Nesting is one level deep: a sub-asset has no
sub-assets of its own (a 2D rig's body parts are outputs of the rig, not pages).

New images of a sub-asset start from the parent's picked image, so the in-game forms stay on-model, unless its page
says `use_parent: false`.

A folder page (README.md) can list slots every asset in that folder gets, inherited by the folders below it:

    subassets:
      - name: Top-down sprite
        kind: character
        prompt: "{parent} as a small top-down 2D game sprite, seen from above"
      - name: Battle rig
        kind: rig2d

New assets in the folder get those sub-assets as empty pages; nothing is generated until the user asks.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from forge.blueprint_contract import read_frontmatter, serialize_frontmatter
from forge.overview import FOLDER_PAGES, resolve_rel, slugify

# Names an asset's own folder already uses for its outputs: a sub-asset can't take them.
RESERVED = {"candidates", "variants", "edits", "views", "sheets", "3d", "rig", "animations", "textures", "parts",
            "icons", "sprites", "audio", "pillars", "rig2d"}
MAX_SLOTS = 12
# What a slot's prompt says when its folder page gives none.
DEFAULT_PROMPTS = {
    "rig2d": "{parent}, redrawn as separate body parts for 2D bone animation",
    "ui": "{parent} as a small square portrait icon for menus",
}


def _rel(ws_dir: Path, path: Path) -> str:
    return path.resolve().relative_to(ws_dir.resolve()).as_posix()


def _asset_meta(path: Path) -> dict[str, Any] | None:
    if not path.is_file() or path.suffix.lower() != ".md":
        return None
    try:
        meta, _, found = read_frontmatter(path)
    except OSError:
        return None
    return meta if found and str(meta.get("kind") or "").strip() else None


def parent_path(asset_path: Path) -> Path | None:
    """The parent asset page of a sub-asset, None for an ordinary asset."""
    folder = asset_path.parent
    page = folder.parent / f"{folder.name}.md"
    return page if _asset_meta(page) is not None else None


def parent_of(ws_dir: Path, rel: str) -> dict[str, Any] | None:
    """`{path, title, winner}` of a sub-asset's parent."""
    page = parent_path(resolve_rel(ws_dir, rel))
    if page is None:
        return None
    meta = _asset_meta(page) or {}
    return {"path": _rel(ws_dir, page), "title": _title(page, meta), "winner": str(meta.get("winner") or ""),
            "kind": str(meta.get("kind") or "")}


def _title(path: Path, meta: dict[str, Any]) -> str:
    return str(meta.get("title") or "").strip() or path.stem.replace("-", " ").replace("_", " ").strip().title()


def children_of(ws_dir: Path, rel: str) -> list[dict[str, Any]]:
    """The sub-assets of an asset, in name order, with what their cards show."""
    asset_path = resolve_rel(ws_dir, rel)
    folder = asset_path.parent / asset_path.stem
    if not folder.is_dir() or parent_path(asset_path) is not None:
        return []
    out = []
    for page in sorted(folder.glob("*.md"), key=lambda p: p.name.lower()):
        meta = _asset_meta(page)
        if meta is None:
            continue
        out.append({"path": _rel(ws_dir, page), "title": _title(page, meta), "kind": str(meta.get("kind") or ""),
                    "winner": str(meta.get("winner") or ""), "slot": str(meta.get("slot") or "")})
    return out


def count_children(asset_path: Path) -> int:
    folder = asset_path.parent / asset_path.stem
    if not folder.is_dir():
        return 0
    return sum(1 for page in folder.glob("*.md") if _asset_meta(page) is not None)


def uses_parent(meta: dict[str, Any]) -> bool:
    return meta.get("use_parent") is not False and str(meta.get("use_parent")).lower() not in ("false", "no", "off", "0")


def _clean_slot(raw: Any) -> dict[str, str] | None:
    if isinstance(raw, str):  # "Top-down sprite: character"
        name, _, kind = raw.partition(":")
        raw = {"name": name, "kind": kind}
    if not isinstance(raw, dict):
        return None
    name = " ".join(str(raw.get("name") or "").split())[:60]
    if not name or slugify(name) in RESERVED or not slugify(name):
        return None
    kind = str(raw.get("kind") or "").strip().lower()
    return {"name": name, "kind": kind, "prompt": " ".join(str(raw.get("prompt") or "").split())[:600]}


def folder_slots(ws_dir: Path, folder: Path) -> list[dict[str, str]]:
    """The slots the closest folder page from `folder` up to the workspace root lists (`subassets:`)."""
    root = ws_dir.resolve()
    current = folder.resolve()
    while True:
        for name in FOLDER_PAGES:
            page = current / name
            if page.is_file():
                try:
                    meta = read_frontmatter(page)[0]
                except OSError:
                    meta = {}
                if "subassets" in meta:
                    slots = [s for s in (_clean_slot(raw) for raw in (meta.get("subassets") or [])) if s]
                    return slots[:MAX_SLOTS]
        if current == root or root not in current.parents:
            return []
        current = current.parent


def set_folder_slots(ws_dir: Path, folder_rel: str, slots: list[Any]) -> list[dict[str, str]]:
    """Write the folder page's `subassets:` list (an empty list stops the folders above it from applying)."""
    from forge import asset_studio

    folder = resolve_rel(ws_dir, folder_rel) if folder_rel else ws_dir.resolve()
    if not folder.is_dir():
        raise FileNotFoundError(f"No folder '{folder_rel}'.")
    clean = [s for s in (_clean_slot(raw) for raw in slots) if s][:MAX_SLOTS]
    for slot in clean:
        if slot["kind"] not in asset_studio.ASSET_KINDS:
            raise ValueError(f"Slot '{slot['name']}': kind must be one of {', '.join(asset_studio.ASSET_KINDS)}.")
    page = next((folder / n for n in FOLDER_PAGES if (folder / n).is_file()), folder / FOLDER_PAGES[0])
    meta, body = ({}, f"# {folder.name.replace('-', ' ').title()}\n") if not page.is_file() else read_frontmatter(page)[:2]
    meta["subassets"] = [{k: v for k, v in s.items() if v} for s in clean]
    page.write_text(serialize_frontmatter(meta, body), encoding="utf-8")
    return clean


def create(ws_dir: Path, parent_rel: str, name: str, kind: str, prompt: str = "", slot: str = "") -> str:
    """A new sub-asset page under `parent_rel`. Returns its path."""
    from forge import asset_studio

    parent = resolve_rel(ws_dir, parent_rel)
    parent_meta = _asset_meta(parent)
    if parent_meta is None:
        raise FileNotFoundError(f"No asset '{parent_rel}'.")
    if parent_path(parent) is not None:
        raise ValueError("A sub-asset can't have sub-assets of its own. Add it to the main asset instead.")
    name = " ".join(str(name or "").split())[:60]
    slug = slugify(name)
    if not slug:
        raise ValueError("Give the sub-asset a name.")
    if slug in RESERVED:
        raise ValueError(f"'{name}' is a name Tessera uses for an asset's own files. Pick another name.")
    kind = (kind or "").strip().lower() or str(parent_meta.get("kind") or "")
    if kind not in asset_studio.ASSET_KINDS:
        raise ValueError(f"Kind must be one of: {', '.join(asset_studio.ASSET_KINDS)}.")
    folder = parent.parent / parent.stem
    folder.mkdir(parents=True, exist_ok=True)
    page = folder / f"{slug}.md"
    if page.exists():
        raise ValueError(f"{_title(parent, parent_meta)} already has a sub-asset called '{name}'.")
    parent_title = _title(parent, parent_meta)
    text = (prompt or DEFAULT_PROMPTS.get(kind) or "{parent}, " + name.lower()).replace("{parent}", parent_title)
    fields: dict[str, Any] = {"kind": kind, "title": name, "prompt": text}
    if slot:
        fields["slot"] = slot
    page.write_text(serialize_frontmatter(fields, f"# {name}\n\n{parent_title}'s {name.lower()}.\n"), encoding="utf-8")
    return _rel(ws_dir, page)


def fill_slots(ws_dir: Path, parent_rel: str) -> list[str]:
    """Add the sub-assets the parent's folder lists and it doesn't have yet. Returns the new pages."""
    parent = resolve_rel(ws_dir, parent_rel)
    if _asset_meta(parent) is None or parent_path(parent) is not None:
        return []
    folder = parent.parent / parent.stem
    created = []
    for slot in folder_slots(ws_dir, parent.parent):
        if (folder / f"{slugify(slot['name'])}.md").exists():
            continue
        try:
            created.append(create(ws_dir, parent_rel, slot["name"], slot["kind"], slot["prompt"], slot=slot["name"]))
        except ValueError:
            continue  # a slot with a kind Tessera doesn't know: skip it rather than fail the new asset
    return created
