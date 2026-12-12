"""Sub-assets (forge/subassets.py) and 2D rigs (forge/rig2d.py)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from forge import asset_index, asset_studio, rig2d, showcase, subassets
from forge.overview import describe_folder


def hero(ws: Path, winner: bool = True) -> str:
    (ws / "heroes").mkdir(parents=True, exist_ok=True)
    (ws / "heroes/aria.md").write_text("---\nkind: character\nprompt: a fox knight\n---\n# Aria\n", encoding="utf-8")
    if winner:
        (ws / "heroes/aria/candidates").mkdir(parents=True)
        Image.new("RGB", (64, 64), "orange").save(ws / "heroes/aria/candidates/a.png")
        asset_studio.update_asset(ws, "heroes/aria.md", {"winner": "heroes/aria/candidates/a.png"})
    return "heroes/aria.md"


def test_folder_slots_fill_a_new_asset_and_nesting_stops_at_one_level(tmp_path):
    (tmp_path / "heroes").mkdir()
    subassets.set_folder_slots(tmp_path, "heroes", [{"name": "Top-down sprite", "kind": "character", "prompt": "{parent} from above"},
                                                    {"name": "Battle rig", "kind": "rig2d"}])
    rel = hero(tmp_path)
    assert subassets.fill_slots(tmp_path, rel) == ["heroes/aria/top-down-sprite.md", "heroes/aria/battle-rig.md"]
    assert subassets.fill_slots(tmp_path, rel) == []  # pressing again adds nothing
    page = asset_studio.describe_asset(tmp_path, "heroes/aria/top-down-sprite.md")
    assert page["prompt"] == "Aria from above" and page["parent"]["path"] == rel
    assert [c["title"] for c in asset_studio.describe_asset(tmp_path, rel)["subassets"]] == ["Battle rig", "Top-down sprite"]
    with pytest.raises(ValueError, match="can't have sub-assets"):
        subassets.create(tmp_path, "heroes/aria/battle-rig.md", "Hand", "prop")
    with pytest.raises(ValueError, match="uses for an asset's own files"):
        subassets.create(tmp_path, rel, "Candidates", "prop")
    # The wall lists the parent once, with a count; the board marks each sub-asset's parent.
    tile = next(f for f in describe_folder(tmp_path, "heroes")["files"] if f["path"] == rel)
    assert tile["subassets"] == 2
    assert not any(f["path"].startswith("heroes/aria/") for f in describe_folder(tmp_path, "heroes")["files"])
    entries = {a["path"]: a for g in showcase.board(tmp_path, "t")["groups"] for a in g["assets"]}
    assert entries["heroes/aria/battle-rig.md"]["parent"] == rel and entries[rel]["subassets"] == 2


def test_slots_are_inherited_and_an_empty_list_stops_them(tmp_path):
    subassets.set_folder_slots(tmp_path, "", [{"name": "Icon", "kind": "ui"}])
    (tmp_path / "heroes/villains").mkdir(parents=True)
    assert [s["name"] for s in subassets.folder_slots(tmp_path, tmp_path / "heroes/villains")] == ["Icon"]
    subassets.set_folder_slots(tmp_path, "heroes", [])
    assert subassets.folder_slots(tmp_path, tmp_path / "heroes/villains") == []
    with pytest.raises(ValueError, match="kind must be one of"):
        subassets.set_folder_slots(tmp_path, "heroes", [{"name": "Thing", "kind": "spaceship"}])


def test_new_images_of_a_sub_asset_start_from_the_parent_unless_switched_off(tmp_path):
    rel = hero(tmp_path)
    sub = subassets.create(tmp_path, rel, "Top-down sprite", "character")
    request = asset_studio.build_request(tmp_path, sub, "candidates")
    assert request["references"][0] == {"path": "heroes/aria/candidates/a.png", "source": "Aria", "role": "parent"}
    assert any(p["source"] == "Parent · Aria" for p in request["parts"])
    asset_studio.update_asset(tmp_path, sub, {"use_parent": False})
    assert not any(r["role"] == "parent" for r in asset_studio.build_request(tmp_path, sub, "candidates")["references"])
    # A parent without a picked image sends nothing.
    other = hero(tmp_path / "b", winner=False)
    plain = subassets.create(tmp_path / "b", other, "Icon", "ui")
    assert asset_studio.build_request(tmp_path / "b", plain, "candidates")["references"] == []


def test_a_sub_asset_drawn_from_its_parent_offers_the_folder_pillars_switched_off(tmp_path):
    rel = hero(tmp_path)
    (tmp_path / "heroes/pillars").mkdir()
    Image.new("RGB", (32, 32), "blue").save(tmp_path / "heroes/pillars/look.png")
    sub = subassets.create(tmp_path, rel, "Top-down sprite", "character")
    request = asset_studio.build_request(tmp_path, sub, "candidates")
    assert [r["role"] for r in request["references"]] == ["parent"]
    assert [r["path"] for r in request["off_references"]] == ["heroes/pillars/look.png"]
    assert request["pillar_rule"].startswith("Apart from the first attached image") and request["pillar_rule"] not in request["prompt"]
    # The parent itself still gets its folder pillars, and so does a sub-asset that doesn't start from it.
    assert [r["role"] for r in asset_studio.build_request(tmp_path, rel, "candidates")["references"]] == ["pillar"]
    asset_studio.update_asset(tmp_path, sub, {"use_parent": False})
    request = asset_studio.build_request(tmp_path, sub, "candidates")
    assert [r["role"] for r in request["references"]] == ["pillar"] and request["off_references"] == []


def test_a_new_asset_page_written_by_the_ui_gets_its_folder_slots(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from forge.server.app import app

    client = TestClient(app, base_url="http://127.0.0.1:8420")
    project = client.post("/api/projects", json={"name": "subs", "unique": True}).json()["project"]
    q = {"project": project}
    client.post("/api/overview/folder", params=q, json={"parent": "", "title": "Heroes"})
    assert client.put("/api/overview/folder/slots", params=q, json={"path": "heroes", "slots": [{"name": "Icon", "kind": "ui"}]}).status_code == 200
    saved = client.put("/api/overview/file", params=q, json={"path": "heroes/kai.md", "content": "---\nkind: character\nprompt: kai\n---\n# Kai\n"}).json()
    assert saved["subassets"] == ["heroes/kai/icon.md"]
    again = client.put("/api/overview/file", params=q, json={"path": "heroes/kai.md", "content": "---\nkind: character\nprompt: kai 2\n---\n# Kai\n"}).json()
    assert "subassets" not in again  # editing a page never adds slots
    made = client.post("/api/studio/subassets", params=q, json={"parent": "heroes/kai.md", "name": "Battle rig", "kind": "rig2d"})
    assert made.json() == {"path": "heroes/kai/battle-rig.md"}
    assert client.post("/api/studio/subassets", params=q, json={"parent": "heroes/kai/icon.md", "name": "X", "kind": "ui"}).status_code == 400


def parts_sheet(path: Path) -> None:
    sheet = Image.new("RGB", (800, 600), "white")
    draw = ImageDraw.Draw(sheet)
    for box in ((50, 50, 200, 250), (300, 60, 380, 140), (450, 50, 500, 200)):
        draw.rectangle(box, fill=(40, 90, 160))
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(path)


def test_cutting_a_parts_sheet_makes_a_rig_and_a_spine_export(tmp_path):
    rel = hero(tmp_path)
    sub = subassets.create(tmp_path, rel, "Battle rig", "rig2d")
    sheet = "heroes/aria/battle-rig/candidates/sheet.png"
    parts_sheet(tmp_path / sheet)
    answer = {"parts": [{"n": 1, "name": "torso", "parent": None, "pivot": [0.5, 0.9], "z": 2},
                        {"n": 2, "name": "head", "parent": "torso", "pivot": [0.5, 1], "attach": [0.5, 0], "z": 5},
                        {"n": 3, "name": "arm", "parent": "torso", "pivot": [0.5, 0], "attach": [1, 0.1], "z": 0}]}

    async def model(**_):
        return {"text": json.dumps(answer)}

    rig = asyncio.run(rig2d.cut(tmp_path, sub, sheet, model))
    assert rig["named_by"] == "tess" and [p["name"] for p in rig["parts"]] == ["torso", "head", "arm"]
    torso, head, _ = rig["parts"]
    # The head's neck sits on the top middle of the torso.
    pos = rig2d.rest_positions(rig)
    assert pos["head"][0] == pytest.approx(torso["w"] / 2 - torso["pivot"][0], abs=0.5)
    assert pos["head"][1] == pytest.approx(-torso["pivot"][1], abs=0.5)
    spine = json.loads((tmp_path / rig["spine"]).read_text())
    assert spine["skeleton"]["spine"].startswith("4.1")
    assert [b["name"] for b in spine["bones"]] == ["root", "torso", "head", "arm"]
    assert [s["name"] for s in spine["slots"]] == ["arm", "torso", "head"]  # back to front
    head_bone = next(b for b in spine["bones"] if b["name"] == "head")
    assert head_bone["y"] == pytest.approx(torso["pivot"][1], abs=0.5)  # y up in Spine
    assert sorted(p.name for p in (tmp_path / "heroes/aria/battle-rig/parts/spine/images").iterdir()) == ["arm.png", "head.png", "torso.png"]
    row = next(r for r in asset_index._rows(tmp_path) if r["rel"] == sub)
    assert row["parent"] == rel and row["rig2d"]["parts"] == ["torso", "head", "arm"]
    assert "Aria › Battle rig" in asset_index.render(tmp_path, "t")
    # No chat model: numbered parts, all hanging from the biggest one, for the user to name on the page.
    plain = asyncio.run(rig2d.cut(tmp_path, sub, sheet, None))
    assert plain["named_by"] == "numbers" and [p["parent"] for p in plain["parts"]] == [None, "part 1", "part 1"]


def test_a_rig_from_the_page_is_checked(tmp_path):
    parts = [{"name": "a", "image": "a.png", "w": 10, "h": 10, "parent": "b"},
             {"name": "b", "image": "b.png", "w": 20, "h": 20, "parent": "a"},  # a loop
             {"name": "a", "image": "c.png", "w": 5, "h": 5, "parent": "nobody"}]  # a duplicate name, a missing parent
    rig = rig2d.clean_rig({"parts": parts})
    assert [p["name"] for p in rig["parts"]] == ["a", "b", "a 2"]
    assert sum(1 for p in rig["parts"] if not p["parent"]) == 1
    with pytest.raises(ValueError, match="no parts"):
        rig2d.clean_rig({"parts": []})
