"""2D rigs: a character cut into parts for bone (cut-out) animation, ready for Spine, DragonBones, Godot or Unity.

A `kind: rig2d` asset (usually a sub-asset of the character, see forge/subassets.py) makes a *parts sheet*: the
character redrawn with every piece apart, complete and with spare overlap at the joints. Tessera then:

  1. finds each piece on the sheet (`game_tools.detect_sheet_items`),
  2. asks Tess's model what each piece is, which piece it hangs from and where its joints are (no model: numbered
     parts the user names on the page),
  3. cuts the pieces out into `<asset>/parts/<name>.png` and writes `<asset>/parts/rig.json`,
  4. exports `<asset>/parts/spine/` (Spine 4.1 JSON and its images), which Spine, DragonBones and the Spine runtimes
     for Godot and Unity import.

`rig.json` is Tessera's own format, in image pixels (y down):

    {"format": "tessera-rig2d", "version": 1, "sheet": "<image>", "parts": [
      {"name": "torso", "image": "torso.png", "w": 120, "h": 180, "pivot": [60, 170], "parent": null,
       "attach": [0, 0], "z": 2},
      {"name": "head", "image": "head.png", "w": 90, "h": 100, "pivot": [45, 92], "parent": "torso",
       "attach": [60, 8], "z": 5}, ...]}

`pivot` is the joint the part turns around, in its own image; `attach` is where that joint sits on the parent's
image. Put every child's pivot on its parent's attach point and the character stands assembled (the rest pose).
`z` is the draw order, back to front.
"""

from __future__ import annotations

import base64
import io
import json
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from forge.overview import move_to_trash, resolve_rel, slugify

FORMAT = "tessera-rig2d"
VERSION = 1
MAX_PARTS = 40
SPINE_VERSION = "4.1.00"

PARTS_SHEET_RULE = (
    "Draw this character as a parts sheet for 2D bone (cut-out) animation, as used in Spine: front view, neutral "
    "standing pose, arms hanging slightly away from the body. Every body part is drawn on its own, complete and "
    "unobstructed, including the areas other parts would normally hide, with a little extra at each joint end so the "
    "pieces can turn without gaps: head with face and hair, neck, torso, pelvis, and for each side the upper arm, "
    "forearm, hand, thigh, lower leg and foot. Add separate pieces for long hair, a cape, a tail, wings or a held "
    "weapon if the character has them. Lay the pieces out in a loose grid with clear empty space around each one; "
    "no piece touches or overlaps another. Flat plain white background, no shadows, no labels, no text, no guide "
    "lines."
)

SKELETON_PROMPT = """This is a parts sheet of a game character for 2D bone animation. Each separate piece has a pink numbered box.
For every box, say what part it is and how the character is assembled. Answer ONLY JSON:
{"parts": [{"n": 1, "name": "torso", "parent": null, "pivot": [0.5, 0.95], "attach": null, "z": 3}, ...]}
- name: a short unique name such as head, torso, pelvis, left upper arm, left forearm, left hand, right thigh,
  right shin, right foot, hair back, cape, sword ("left"/"right" from the character's own point of view).
- parent: the name of the piece it hangs from (head -> neck or torso, hand -> forearm, forearm -> upper arm,
  upper arm -> torso, thigh -> pelvis, pelvis -> torso...). Exactly one piece, the torso or pelvis, has null.
- pivot: the joint this piece turns around, as [x, y] fractions of ITS OWN box (0..1, top-left is [0, 0]); for a
  forearm that is the elbow end, for the head the neck.
- attach: where that same joint is on the PARENT's box, as [x, y] fractions of the parent's box; null for the root.
- z: draw order, small numbers behind (back arm, back leg, hair back), big numbers in front (front arm, head).
Answer for exactly {count} boxes, box 1 first."""


# ---------- reading and checking a rig ----------

def rig_dir(asset_path: Path) -> Path:
    return asset_path.parent / asset_path.stem / "parts"


def read_rig(ws_dir: Path, asset_rel: str) -> dict[str, Any] | None:
    path = rig_dir(resolve_rel(ws_dir, asset_rel)) / "rig.json"
    try:
        rig = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rig if isinstance(rig, dict) and rig.get("format") == FORMAT else None


def _point(value: Any, w: float, h: float) -> list[float]:
    try:
        x, y = float(value[0]), float(value[1])
    except (TypeError, ValueError, IndexError, KeyError):
        return [round(w / 2, 1), round(h / 2, 1)]
    # Well outside the image is a mistake; a joint a little past the edge is fine.
    return [round(min(max(x, -w), 2 * w), 1), round(min(max(y, -h), 2 * h), 1)]


def clean_rig(rig: dict[str, Any]) -> dict[str, Any]:
    """Check a rig sent by the page (or a model): unique names, parents that exist, no loops, one root."""
    raw = [p for p in (rig.get("parts") or []) if isinstance(p, dict)][:MAX_PARTS]
    if not raw:
        raise ValueError("The rig has no parts.")
    names: list[str] = []
    parts: list[dict[str, Any]] = []
    for index, part in enumerate(raw, start=1):
        name = " ".join(str(part.get("name") or "").split())[:40] or f"part {index}"
        base, n = name, 2
        while name.lower() in (x.lower() for x in names):
            name, n = f"{base} {n}", n + 1
        names.append(name)
        w, h = max(1, int(part.get("w") or 1)), max(1, int(part.get("h") or 1))
        image = Path(str(part.get("image") or "")).name
        if not image.endswith(".png"):
            raise ValueError(f"Part '{name}' has no image.")
        try:
            z = int(part.get("z") or 0)
        except (TypeError, ValueError):
            z = 0
        parts.append({"name": name, "image": image, "w": w, "h": h, "pivot": _point(part.get("pivot"), w, h),
                      "parent": str(part.get("parent") or "").strip() or None, "attach": part.get("attach"), "z": z})
    by_name = {p["name"].lower(): p for p in parts}
    for part in parts:
        parent = by_name.get((part["parent"] or "").lower())
        part["parent"] = parent["name"] if parent and parent is not part else None
    # Break loops: walk up from each part; a part that meets itself loses its parent.
    for part in parts:
        seen, current = {part["name"]}, part
        while current["parent"]:
            current = by_name[current["parent"].lower()]
            if current["name"] in seen:
                part["parent"] = None
                break
            seen.add(current["name"])
    roots = [p for p in parts if not p["parent"]]
    main = max(roots, key=lambda p: p["w"] * p["h"]) if roots else parts[0]
    for part in parts:
        if not part["parent"] and part is not main:
            part["parent"] = main["name"]  # one skeleton: a loose piece hangs from the root until the user moves it
        if part["parent"]:
            parent = by_name[part["parent"].lower()]
            part["attach"] = _point(part["attach"], parent["w"], parent["h"])
        else:
            part["attach"] = [0.0, 0.0]
    return {"format": FORMAT, "version": VERSION, "sheet": str(rig.get("sheet") or ""), "parts": parts}


def ordered(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Parents before children, as Spine wants its bones."""
    by_name = {p["name"]: p for p in parts}
    out: list[dict[str, Any]] = []
    done: set[str] = set()

    def visit(part: dict[str, Any]) -> None:
        if part["name"] in done:
            return
        if part["parent"]:
            visit(by_name[part["parent"]])
        done.add(part["name"])
        out.append(part)

    for part in parts:
        visit(part)
    return out


def rest_positions(rig: dict[str, Any]) -> dict[str, tuple[float, float]]:
    """Each part's pivot in the assembled character (the root's pivot at 0, 0; y down)."""
    world: dict[str, tuple[float, float]] = {}
    by_name = {p["name"]: p for p in rig["parts"]}
    for part in ordered(rig["parts"]):
        if not part["parent"]:
            world[part["name"]] = (0.0, 0.0)
            continue
        parent = by_name[part["parent"]]
        px, py = world[parent["name"]]
        world[part["name"]] = (px + part["attach"][0] - parent["pivot"][0], py + part["attach"][1] - parent["pivot"][1])
    return world


# ---------- exports ----------

def spine_json(rig: dict[str, Any], name: str) -> dict[str, Any]:
    """The rig as Spine 4.1 JSON (y up): one bone and one slot per part, images in ./images/."""
    by_name = {p["name"]: p for p in rig["parts"]}
    world = rest_positions(rig)
    xs = [world[p["name"]][0] - p["pivot"][0] for p in rig["parts"]] + [world[p["name"]][0] - p["pivot"][0] + p["w"] for p in rig["parts"]]
    ys = [world[p["name"]][1] - p["pivot"][1] for p in rig["parts"]] + [world[p["name"]][1] - p["pivot"][1] + p["h"] for p in rig["parts"]]
    bones: list[dict[str, Any]] = [{"name": "root"}]
    for part in ordered(rig["parts"]):
        if part["parent"]:
            parent = by_name[part["parent"]]
            x, y = part["attach"][0] - parent["pivot"][0], parent["pivot"][1] - part["attach"][1]
            bones.append({"name": part["name"], "parent": part["parent"], "x": round(x, 2), "y": round(y, 2)})
        else:
            bones.append({"name": part["name"], "parent": "root"})
    slots = [{"name": p["name"], "bone": p["name"], "attachment": Path(p["image"]).stem}
             for p in sorted(rig["parts"], key=lambda p: p["z"])]
    attachments = {p["name"]: {Path(p["image"]).stem: {
        "x": round(p["w"] / 2 - p["pivot"][0], 2), "y": round(p["pivot"][1] - p["h"] / 2, 2), "width": p["w"], "height": p["h"],
    }} for p in rig["parts"]}
    return {
        "skeleton": {"spine": SPINE_VERSION, "x": round(min(xs), 2), "y": round(-max(ys), 2),
                     "width": round(max(xs) - min(xs), 2), "height": round(max(ys) - min(ys), 2), "images": "./images/",
                     "name": name},
        "bones": bones,
        "slots": slots,
        "skins": [{"name": "default", "attachments": attachments}],
        "animations": {},
    }


def save_rig(ws_dir: Path, asset_rel: str, rig: dict[str, Any]) -> dict[str, Any]:
    """Check and write rig.json and the Spine export. Returns the saved rig with its file paths."""
    asset_path = resolve_rel(ws_dir, asset_rel)
    folder = rig_dir(asset_path)
    rig = clean_rig(rig)
    for part in rig["parts"]:
        if not (folder / part["image"]).is_file():
            raise FileNotFoundError(f"Part '{part['name']}' has no image '{part['image']}'. Cut the parts again.")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "rig.json").write_text(json.dumps(rig, indent=1), encoding="utf-8")
    spine = folder / "spine"
    images = spine / "images"
    images.mkdir(parents=True, exist_ok=True)
    for old in images.glob("*.png"):
        if old.name not in {p["image"] for p in rig["parts"]}:
            old.unlink()
    for part in rig["parts"]:
        (images / part["image"]).write_bytes((folder / part["image"]).read_bytes())
    (spine / f"{asset_path.stem}.json").write_text(json.dumps(spine_json(rig, asset_path.stem), indent=1), encoding="utf-8")
    return describe(ws_dir, asset_rel) or {}


def describe(ws_dir: Path, asset_rel: str) -> dict[str, Any] | None:
    """The saved rig with where its files are, for the page and ASSETS.md."""
    from forge.asset_studio import _ws_rel

    rig = read_rig(ws_dir, asset_rel)
    if rig is None:
        return None
    asset_path = resolve_rel(ws_dir, asset_rel)
    folder = rig_dir(asset_path)
    spine = folder / "spine" / f"{asset_path.stem}.json"
    return {**rig, "dir": _ws_rel(ws_dir, folder), "rig_json": _ws_rel(ws_dir, folder / "rig.json"),
            "spine": _ws_rel(ws_dir, spine) if spine.is_file() else "",
            "images": {p["name"]: _ws_rel(ws_dir, folder / p["image"]) for p in rig["parts"]}}


# ---------- cutting a parts sheet ----------

def _numbered(image: Image.Image, boxes: list[dict[str, float]]) -> str:
    view = image.convert("RGB")
    view.thumbnail((1024, 1024))
    draw = ImageDraw.Draw(view)
    for i, box in enumerate(boxes, start=1):
        x, y = box["x"] * view.width, box["y"] * view.height
        draw.rectangle((x, y, x + box["w"] * view.width, y + box["h"] * view.height), outline=(255, 0, 90), width=2)
        draw.rectangle((x, y, x + 24, y + 18), fill=(255, 0, 90))
        draw.text((x + 5, y + 3), str(i), fill=(255, 255, 255))
    buffer = io.BytesIO()
    view.save(buffer, "PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


async def ask_skeleton(image: Image.Image, boxes: list[dict[str, float]], model_call: Any) -> tuple[list[dict[str, Any]] | None, str]:
    """What Tess's model says each box is. (None, why) when it can't say."""
    try:
        result = await model_call(prompt=SKELETON_PROMPT.replace("{count}", str(len(boxes))),
                                  system_prompt="You rig 2D game characters and answer with JSON only.",
                                  images_b64=[("image/png", _numbered(image, boxes))], effort="low")
        match = re.search(r"\{.*\}", str(result.get("text") or ""), re.S)
        answer = json.loads(match.group(0)).get("parts") if match else None
        if not isinstance(answer, list) or len(answer) != len(boxes):
            return None, "Tess's answer didn't cover every part"
        return sorted(answer, key=lambda p: int(p.get("n") or 0)), ""
    except Exception as exc:  # no chat model, no vision, timeout, bad JSON: the user names the parts on the page
        return None, f"Tessera could not look at the sheet ({(str(exc).strip() or type(exc).__name__)[:160]})"


async def cut(ws_dir: Path, asset_rel: str, image_rel: str, model_call: Any | None) -> dict[str, Any]:
    """Cut a parts sheet into parts, guess the skeleton and save the rig."""
    from forge import game_tools

    asset_path = resolve_rel(ws_dir, asset_rel)
    sheet = Image.open(game_tools._asset_image(ws_dir, image_rel)).convert("RGBA")
    boxes = game_tools.detect_sheet_items(ws_dir, image_rel, min_area=0.0004, limit=MAX_PARTS, join=3)
    if len(boxes) < 2:
        raise ValueError("Tessera found fewer than two separate pieces on this picture. A parts sheet needs every "
                         "piece apart on a plain background: generate another one.")
    answer, note = (await ask_skeleton(sheet, boxes, model_call)) if model_call else (None, "No chat model to name the parts")
    folder = rig_dir(asset_path)
    if folder.is_dir():
        move_to_trash(ws_dir, folder)  # a new cut replaces the old rig; the old one stays in the trash
    folder.mkdir(parents=True, exist_ok=True)
    parts = []
    used: set[str] = set()
    for index, box in enumerate(boxes):
        left, top = round(box["x"] * sheet.width), round(box["y"] * sheet.height)
        right, bottom = round((box["x"] + box["w"]) * sheet.width), round((box["y"] + box["h"]) * sheet.height)
        piece = game_tools._knock_out_background(sheet.crop((left, top, right, bottom)))
        info = answer[index] if answer else {}
        name = " ".join(str(info.get("name") or "").split())[:40] or f"part {index + 1}"
        slug = slugify(name) or f"part-{index + 1}"
        while slug in used:
            slug += "-2"
        used.add(slug)
        piece.save(folder / f"{slug}.png")
        w, h = piece.size
        parts.append({"name": name, "image": f"{slug}.png", "w": w, "h": h, "z": info.get("z", index),
                      "parent": info.get("parent"), "pivot": frac_point(info.get("pivot"), w, h) or [w / 2, h * 0.1],
                      "attach_frac": info.get("attach")})
    by_name = {p["name"].lower(): p for p in parts}
    for part in parts:
        parent = by_name.get(str(part.get("parent") or "").lower())
        attach = part.pop("attach_frac")
        part["attach"] = (frac_point(attach, parent["w"], parent["h"]) if parent else None) or \
            ([parent["w"] / 2, parent["h"] * 0.9] if parent else None)
    saved = save_rig(ws_dir, asset_rel, {"sheet": image_rel, "parts": parts})
    return {**saved, "named_by": "tess" if answer else "numbers", "note": note}


def frac_point(value: Any, w: float, h: float) -> list[float] | None:
    try:
        return [float(value[0]) * w, float(value[1]) * h]
    except (TypeError, ValueError, IndexError, KeyError):
        return None
