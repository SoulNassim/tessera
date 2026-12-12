"""Sub-assets: asset pages that belong to another asset, such as a character's in-game forms under its splash art.

A sub-asset is an ordinary asset page kept in its parent's own folder: `art/heroes/aria.md` is the parent and
`art/heroes/aria/top-down.md` a sub-asset, whose outputs go in `art/heroes/aria/top-down/` as usual. Folder listings
already hide an asset's folder, so the wall shows one tile per parent. Nesting is one level deep: a sub-asset has no
sub-assets of its own (a 2D rig's body parts are outputs of the rig, not pages).

New images of a sub-asset start from the parent's picked image, so the in-game forms stay on-model, unless its page
says `use_parent: false`.

A sub-asset can also live in a section of its own and be linked to its parent by `parent:` in its header:
`chibis/aria.md` with `parent: heroes/aria.md` is Aria's chibi. It is an ordinary asset of that section, so the
section's pillars style it (the chibi look) while the parent's picked image keeps it the same character. The link is
written on the sub-asset only; a parent's linked sub-assets are found by looking for pages that name it.

A folder page (README.md) can list slots every asset in that folder gets, inherited by the folders below it:

    subassets:
      - name: Top-down sprite
        kind: character
        prompt: "{parent} as a small top-down 2D game sprite, seen from above"
      - name: Battle rig
        kind: rig2d
      - name: Chibi
        kind: character
        section: chibis        # made in that section and linked, instead of in the asset's own folder

New assets in the folder get those sub-assets as empty pages; nothing is generated until the user asks.
"""

from __future__ import annotations

import time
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


def _link(meta: dict[str, Any] | None) -> str:
    """The parent a page names in its header (`parent: heroes/aria.md`), workspace-relative."""
    value = str((meta or {}).get("parent") or "").strip().replace("\\", "/").strip("/")
    return value if value.lower().endswith(".md") else ""


def _folder_parent(asset_path: Path) -> Path | None:
    folder = asset_path.parent
    page = folder.parent / f"{folder.name}.md"
    return page if _asset_meta(page) is not None else None


def parent_path(asset_path: Path, ws_dir: Path | None = None) -> Path | None:
    """The parent asset page of a sub-asset, None for an ordinary asset.

    With `ws_dir`, a `parent:` link in the page's header counts too (even when that page is gone: the caller then
    finds no file there)."""
    if ws_dir is not None:
        link = _link(_asset_meta(asset_path))
        if link:
            try:
                return resolve_rel(ws_dir, link)
            except ValueError:
                return None
    return _folder_parent(asset_path)


def parent_of(ws_dir: Path, rel: str) -> dict[str, Any] | None:
    """`{path, title, winner, kind, linked, missing}` of a sub-asset's parent.

    `linked`: the sub-asset lives elsewhere (its own section) and names its parent in its header.
    `missing`: the page it names is gone (deleted or moved by hand)."""
    path = resolve_rel(ws_dir, rel)
    link = _link(_asset_meta(path))
    page = parent_path(path, ws_dir)
    if page is None:
        return None
    meta = _asset_meta(page)
    if meta is None:
        return {"path": link, "title": Path(link).stem.replace("-", " ").title(), "winner": "", "kind": "",
                "linked": True, "missing": True}
    return {"path": _rel(ws_dir, page), "title": _title(page, meta), "winner": str(meta.get("winner") or ""),
            "kind": str(meta.get("kind") or ""), "linked": bool(link), "missing": False}


def _title(path: Path, meta: dict[str, Any]) -> str:
    return str(meta.get("title") or "").strip() or path.stem.replace("-", " ").replace("_", " ").strip().title()


# Linked sub-assets by the parent they name, per workspace. Finding them reads every page's header, so a folder
# listing asks once and keeps the answer for a moment instead of once per tile.
_LINKS: dict[str, tuple[float, dict[str, list[str]]]] = {}
LINKS_TTL = 2.0


def _skip(part: str) -> bool:
    return part.startswith((".", "_"))


def links(ws_dir: Path, fresh: bool = False) -> dict[str, list[str]]:
    """`{parent rel: [linked sub-asset rels]}` for the whole workspace."""
    root = ws_dir.resolve()
    key = str(root)
    cached = _LINKS.get(key)
    if cached and not fresh and time.monotonic() - cached[0] < LINKS_TTL:
        return cached[1]
    found: dict[str, list[str]] = {}
    for page in root.rglob("*.md"):
        parts = page.relative_to(root).parts
        if any(_skip(part) for part in parts[:-1]):
            continue
        try:
            with page.open(encoding="utf-8", errors="ignore") as handle:
                head = handle.read(4096)
        except OSError:
            continue
        if "parent:" not in head or not head.startswith("---"):
            continue
        link = _link(_asset_meta(page))
        if link:
            found.setdefault(link, []).append(page.relative_to(root).as_posix())
    _LINKS[key] = (time.monotonic(), found)
    return found


def forget_links(ws_dir: Path | None = None) -> None:
    """Drop the cached links (after Tessera itself wrote or moved pages)."""
    if ws_dir is None:
        _LINKS.clear()
    else:
        _LINKS.pop(str(ws_dir.resolve()), None)


def _card(ws_dir: Path, page: Path, meta: dict[str, Any], linked: bool) -> dict[str, Any]:
    rel = _rel(ws_dir, page)
    section = rel.rsplit("/", 1)[0] if "/" in rel else ""
    return {"path": rel, "title": str(meta.get("slot") or "").strip() if linked and meta.get("slot") else _title(page, meta),
            "kind": str(meta.get("kind") or ""), "winner": str(meta.get("winner") or ""), "slot": str(meta.get("slot") or ""),
            "linked": linked, "section": section if linked else ""}


def children_of(ws_dir: Path, rel: str) -> list[dict[str, Any]]:
    """The sub-assets of an asset, in name order, with what their cards show: the pages in its own folder, then
    the pages elsewhere that link to it."""
    asset_path = resolve_rel(ws_dir, rel)
    if parent_path(asset_path, ws_dir) is not None:
        return []
    out = []
    folder = asset_path.parent / asset_path.stem
    if folder.is_dir():
        for page in sorted(folder.glob("*.md"), key=lambda p: p.name.lower()):
            meta = _asset_meta(page)
            if meta is not None and not _link(meta):
                out.append(_card(ws_dir, page, meta, False))
    linked = []
    for child in links(ws_dir).get(_rel(ws_dir, asset_path), []):
        page = resolve_rel(ws_dir, child)
        meta = _asset_meta(page)
        if meta is not None:
            linked.append(_card(ws_dir, page, meta, True))
    return out + sorted(linked, key=lambda c: c["title"].lower())


def count_children(asset_path: Path, ws_dir: Path | None = None) -> int:
    folder = asset_path.parent / asset_path.stem
    own = sum(1 for page in folder.glob("*.md") if _asset_meta(page) is not None) if folder.is_dir() else 0
    if ws_dir is None:
        return own
    return own + len(links(ws_dir).get(_rel(ws_dir, asset_path), []))


def relink(ws_dir: Path, old: str, new: str) -> list[str]:
    """After `old` (a page, or a folder) moved to `new`: point the sub-assets that named it at the new place."""
    old, new = old.strip("/"), new.strip("/")
    changed = []
    for parent, children in links(ws_dir, fresh=True).items():
        if parent == old:
            target = new
        elif parent.startswith(old + "/"):
            target = new + parent[len(old):]
        else:
            continue
        for child in children:
            page = resolve_rel(ws_dir, child)  # read after the move: already at its new place
            if _set_parent(page, target):
                changed.append(_rel(ws_dir, page))
    forget_links(ws_dir)
    return changed


def _set_parent(page: Path, parent_rel: str) -> bool:
    try:
        meta, body, found = read_frontmatter(page)
    except OSError:
        return False
    if not found:
        return False
    meta["parent"] = parent_rel
    page.write_text(serialize_frontmatter(meta, body), encoding="utf-8")
    return True


def keep_link(ws_dir: Path, page: Path, parent_rel: str) -> None:
    """A sub-asset moved out of its parent's folder keeps its parent by naming it in its header."""
    if _asset_meta(page) is not None and not _link(_asset_meta(page)):
        _set_parent(page, parent_rel)
        forget_links(ws_dir)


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
    section = str(raw.get("section") or "").strip().replace("\\", "/").strip("/")
    if ".." in section.split("/"):
        section = ""
    return {"name": name, "kind": kind, "prompt": " ".join(str(raw.get("prompt") or "").split())[:600], "section": section}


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


def _section_folder(ws_dir: Path, section: str) -> Path:
    """The section a linked sub-asset goes in, made (with a README) when it isn't there yet."""
    folder = resolve_rel(ws_dir, section)
    if folder.exists() and not folder.is_dir():
        raise ValueError(f"'{section}' is a file, not a section.")
    if not folder.is_dir():
        folder.mkdir(parents=True)
        (folder / FOLDER_PAGES[0]).write_text(f"# {folder.name.replace('-', ' ').replace('_', ' ').title()}\n", encoding="utf-8")
    return folder


def create(ws_dir: Path, parent_rel: str, name: str, kind: str, prompt: str = "", slot: str = "", section: str = "") -> str:
    """A new sub-asset page of `parent_rel`: in the parent's own folder, or with `section` a page of that section
    linked to the parent (`parent:` in its header), named after the parent. Returns its path."""
    from forge import asset_studio

    parent = resolve_rel(ws_dir, parent_rel)
    parent_meta = _asset_meta(parent)
    if parent_meta is None:
        raise FileNotFoundError(f"No asset '{parent_rel}'.")
    if parent_path(parent, ws_dir) is not None:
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
    parent_title = _title(parent, parent_meta)
    text = (prompt or DEFAULT_PROMPTS.get(kind) or "{parent}, " + name.lower()).replace("{parent}", parent_title)
    if section:
        folder = _section_folder(ws_dir, section)
        mine = _rel(ws_dir, parent)
        if any(c["slot"].lower() == (slot or name).lower() for c in children_of(ws_dir, mine) if c["linked"]):
            raise ValueError(f"{parent_title} already has a sub-asset called '{name}'.")
        page = folder / f"{parent.stem}.md"
        if page.exists() or page.with_suffix("").exists():
            page = folder / f"{parent.stem}-{slug}.md"
        if page.exists():
            raise ValueError(f"'{_rel(ws_dir, page)}' already exists.")
        fields: dict[str, Any] = {"kind": kind, "title": f"{parent_title} ({name})", "prompt": text, "parent": mine, "slot": slot or name}
        body = f"# {parent_title} ({name})\n\n{parent_title}'s {name.lower()}. The original is {mine}.\n"
        page.write_text(serialize_frontmatter(fields, body), encoding="utf-8")
        forget_links(ws_dir)
        return _rel(ws_dir, page)
    folder = parent.parent / parent.stem
    folder.mkdir(parents=True, exist_ok=True)
    page = folder / f"{slug}.md"
    if page.exists():
        raise ValueError(f"{parent_title} already has a sub-asset called '{name}'.")
    fields = {"kind": kind, "title": name, "prompt": text}
    if slot:
        fields["slot"] = slot
    page.write_text(serialize_frontmatter(fields, f"# {name}\n\n{parent_title}'s {name.lower()}.\n"), encoding="utf-8")
    return _rel(ws_dir, page)


def fill_slots(ws_dir: Path, parent_rel: str) -> list[str]:
    """Add the sub-assets the parent's folder lists and it doesn't have yet. Returns the new pages."""
    parent = resolve_rel(ws_dir, parent_rel)
    if _asset_meta(parent) is None or parent_path(parent, ws_dir) is not None:
        return []
    folder = parent.parent / parent.stem
    have = {c["slot"].lower() for c in children_of(ws_dir, parent_rel) if c["slot"]}
    created = []
    for slot in folder_slots(ws_dir, parent.parent):
        if slot["name"].lower() in have or (not slot["section"] and (folder / f"{slugify(slot['name'])}.md").exists()):
            continue
        try:
            created.append(create(ws_dir, parent_rel, slot["name"], slot["kind"], slot["prompt"], slot=slot["name"], section=slot["section"]))
        except ValueError:
            continue  # a slot with a kind Tessera doesn't know: skip it rather than fail the new asset
    return created
