"""Tripo through the Tripo Studio sign-in (MCP tools, no API key): 3D, rigging and moves. No network."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from forge import game_tools, service_gen, services, tripo_studio
from forge.config import save_config

GLB = b"glTF" + b"\x00" * 12


class FakeStudio:
    """Answers Tripo Studio's tools: every task succeeds at once, every export downloads GLB."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, fail: str = "") -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.puts: list[tuple[str, dict[str, str]]] = []
        self.fail = fail
        self.n = 0
        fake = self

        def call(service: str, tool: str, args: dict[str, Any]) -> Any:
            assert service == "tripo"
            fake.calls.append((tool, args))
            if tool.endswith("_upload_grant"):
                return {"object_key": f"key-{len(fake.calls)}", "upload_url": "https://up.test/slot", "required_headers": {"Content-Type": "x/y"}}
            if tool == "tripo_get_model_task":
                kind = args["task_id"].split(":")[0]
                if kind == fake.fail:
                    return {"task": {"status": "failed", "error_message": "blocked"}}
                if kind == "tripo_export_model":
                    return {"task": {"status": "success", "export_id": "exp-1"}}
                if kind == "tripo_retarget_model":
                    return {"task": {"status": "success", "model_ids": ["rigged-1"], "retarget_result": {"animation_clip": "walk", "model_id": "anim-1"}}}
                return {"task": {"status": "success", "model_ids": [f"{kind}-model"]}}
            if tool == "tripo_get_model_export":
                return {"export": {"download_url": "https://cdn.test/m.glb"}}
            if tool == "tripo_list_motion_presets":
                return {"motions": [{"motion_id": "preset:biped:walk", "title": "walk", "topology": "biped"},
                                    {"motion_id": "preset:quadruped:walk", "title": "Walk", "topology": "quadruped"}]}
            fake.n += 1
            return {"task_id": f"{tool}:{fake.n}"}

        def put(url: str, content: bytes, headers: dict[str, str], timeout: float) -> httpx.Response:
            fake.puts.append((url, headers))
            return httpx.Response(200)

        def get(self: Any, url: str, **kwargs: Any) -> httpx.Response:
            return httpx.Response(200, content=GLB, request=httpx.Request("GET", url))

        monkeypatch.setattr(services, "call_tool_data", call)
        monkeypatch.setattr(services, "connected", lambda: ["tripo"])
        monkeypatch.setattr(tripo_studio.httpx, "put", put)
        monkeypatch.setattr(httpx.Client, "get", get)
        monkeypatch.setattr(tripo_studio.time, "sleep", lambda s: None)
        tripo_studio._presets.clear()

    def tools(self) -> list[str]:
        return [t for t, _ in self.calls if t not in ("tripo_get_model_task", "tripo_get_model_export")]

    def args(self, tool: str) -> dict[str, Any]:
        return next(a for t, a in self.calls if t == tool)


def _png(path: Path) -> Path:
    path.write_bytes(b"\x89PNG\r\n\x1a\n")
    return path


def test_one_picture_makes_a_model_and_exports_a_glb(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = FakeStudio(monkeypatch)
    glb, model = tripo_studio.make_3d("v3.1-20260211", "a knight", [_png(tmp_path / "front.png")])
    assert glb == GLB and model == "tripo_image_to_model-model"
    assert fake.tools() == ["tripo_create_image_upload_grant", "tripo_image_to_model", "tripo_export_model"]
    made = fake.args("tripo_image_to_model")
    assert made["family"] == "hd" and made["texture"] is True and made["image_key"].startswith("key-")
    assert made["idempotency_key"].startswith("tessera-")  # a retry finds this task instead of paying twice
    assert fake.puts[0][1] == {"Content-Type": "x/y"}  # the grant's own headers
    assert fake.args("tripo_export_model")["format"] == "glb"


def test_other_sides_go_to_multiview_and_text_to_text(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = FakeStudio(monkeypatch)
    tripo_studio.make_3d("Nexus-v2.0-20260801", "", [_png(tmp_path / "f.png"), _png(tmp_path / "l.png"), _png(tmp_path / "b.png")])
    sides = fake.args("tripo_multiview_to_model")
    assert sides["family"] == "smart_mesh" and {"front", "left", "back"} <= set(sides) and "right" not in sides
    tripo_studio.make_3d("v2.5-20250123", "a wooden barrel", [])
    assert fake.args("tripo_text_to_model")["prompt_text"] == "a wooden barrel"


def test_window_settings_reach_tripo_cut_to_what_the_model_takes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = FakeStudio(monkeypatch)
    picked = {"texture": True, "pbr": False, "texture_quality": "detailed", "delight": True, "face_limit": 9_000_000,
              "quad": True, "symmetry": True, "geometry_quality": "detailed", "texture_size": 4096}
    tripo_studio.make_3d("v3.1-20260211", "", [_png(tmp_path / "f.png")], options=picked)
    made = fake.args("tripo_image_to_model")
    assert made["texture_quality"] == "detailed" and made["delight"] is True and made["pbr"] is False
    assert made["geometry_quality"] == "detailed" and made["quad"] is True and made["face_limit"] == 50000  # quads cap at 50k
    assert "symmetry" not in made  # Smart Mesh 2 only
    assert fake.args("tripo_export_model")["texture_size"] == 4096

    bare = tripo_studio.settings_for("Nexus-v1.0-20260214", {"texture": False, "pbr": True, "quad": True, "face_limit": 100})
    assert bare == {"texture": False, "face_limit": 500}  # no texture fields, no quads on Smart Mesh 1, 500 faces at least
    assert tripo_studio.settings_for("Nexus-v2.0-20260801", {"symmetry": True})["symmetry"] is True


def test_the_3d_window_opens_on_tripo_studio_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from forge.asset_studio import build_request

    monkeypatch.setattr(services, "connected", lambda: ["tripo"])
    ws = tmp_path / "ws"
    (ws / "characters").mkdir(parents=True)
    (ws / "characters" / "hero.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (ws / "characters" / "hero.md").write_text("---\nkind: character\nwinner: characters/hero.png\n---\nA hero.\n", encoding="utf-8")
    req = build_request(ws, "characters/hero.md", "make_3d", model="svc:tripo/Nexus-v2.0-20260801")
    assert req["engine"] == "tripo-studio" and req["model"] == "svc:tripo/Nexus-v2.0-20260801"
    assert req["settings"]["quad"] is True and "face_presets" in req["choices"]
    assert build_request(ws, "characters/hero.md", "make_3d", model="meshy:meshy-6")["engine"] == "meshy"


def test_a_failed_task_says_why(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    FakeStudio(monkeypatch, fail="tripo_image_to_model")
    with pytest.raises(tripo_studio.StudioError, match="blocked"):
        tripo_studio.make_3d("v3.1-20260211", "", [_png(tmp_path / "front.png")])


def test_signed_in_tripo_lists_3d_models_and_generates(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    FakeStudio(monkeypatch)
    service_gen._catalog.clear()
    ids = [m["id"] for m in service_gen.catalog("3d")]
    assert "svc:tripo/v3.1-20260211" in ids and "svc:tripo/Nexus-v2.0-20260801" in ids
    assert service_gen.catalog("image") == []  # the sign-in can't draw pictures
    out = service_gen.generate("svc:tripo/v3.1-20260211", "3d", "", [_png(tmp_path / "front.png")], tmp_path / "out", "knight")
    assert out.name == "knight.glb" and out.read_bytes() == GLB


async def test_rig_and_moves_through_the_sign_in(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from forge.asset_studio import output_dir, read_asset

    save_config({"default_3d_provider": "tripo"})  # no API key anywhere
    fake = FakeStudio(monkeypatch)
    ws = tmp_path / "ws"
    (ws / "characters").mkdir(parents=True)
    (ws / "characters" / "hero.md").write_text("---\nkind: character\n---\nA hero.\n", encoding="utf-8")
    model = output_dir(read_asset(ws, "characters/hero.md")[0]) / "3d" / "hero.glb"
    model.parent.mkdir(parents=True)
    model.write_bytes(GLB)
    assert game_tools.rig_engine() == "tripo"

    made = await game_tools.rig_model(ws, "characters/hero.md", str(model.relative_to(ws)).replace("\\", "/"), settings={"rig_type": "quadruped"})
    assert made and made[0].endswith(".glb")
    assert fake.tools()[:4] == ["tripo_create_model_upload_grant", "tripo_import_model", "tripo_rig_model", "tripo_export_model"]
    assert fake.args("tripo_rig_model") == {**fake.args("tripo_rig_model"), "topology": "quadruped", "source_model_id": "tripo_import_model-model"}
    meta = read_asset(ws, "characters/hero.md")[1]
    assert meta["rig_task"] == "studio:tripo_rig_model-model" and meta["rig_provider"] == "tripo"

    clips = await game_tools.animate(ws, "characters/hero.md", ["preset:quadruped:walk"])
    assert len(clips) == 1 and "walk" in clips[0]
    move = fake.args("tripo_retarget_model")
    assert move["motion_id"] == "preset:quadruped:walk" and move["source_model_id"] == "tripo_rig_model-model"
    last_export = [a for t, a in fake.calls if t == "tripo_export_model"][-1]
    assert last_export["source_model_id"] == "anim-1"  # the animated model is exported, not the rig


def test_moves_map_to_studio_presets(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeStudio(monkeypatch)
    assert tripo_studio.motion_for("preset:walk") == "preset:biped:walk"
    assert tripo_studio.motion_for("preset:quadruped:walk") == "preset:quadruped:walk"
    with pytest.raises(tripo_studio.StudioError, match="has: walk"):
        tripo_studio.motion_for("preset:backflip")


def test_named_3d_presets_are_kept_in_the_config() -> None:
    from forge.config import load_config

    preset = {"name": "Low-poly prop", "model": "svc:tripo/v3.1-20260211", "settings": {"face_limit": 5000, "texture": True}}
    save_config({"presets_3d": [preset]})
    assert load_config().presets_3d == [preset]
