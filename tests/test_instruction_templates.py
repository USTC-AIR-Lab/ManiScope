"""CPU checks for the formal instruction pools and the candidate generator."""
import ast
import json
from pathlib import Path
import shutil
import subprocess
import sys

import yaml

from description.utils.generate_episode_instructions import (
    filter_instructions,
    replace_placeholders_unseen,
)

ROOT = Path(__file__).resolve().parents[1]
RING = {"serve_teabox_then_ring", "pack_toycar_then_ring", "attr_teabox_basket_then_ring"}


def templates(name):
    path = ROOT / "description" / "task_instruction" / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_every_formal_template_binds_to_episode_fields():
    manifest = yaml.safe_load((ROOT / "suite/scenes_v2.yaml").read_text(encoding="utf-8"))
    with_b = {"move_cup_pad", "place_a2b_left_novel", "place_a2b_right_novel",
              "adjust_bottle_dustbin", "click_bell_press_stapler", "stapler_pad_press"}
    for axis in manifest["axes"].values():
        for scene in axis["scenes"]:
            name = scene["name"]
            fields = {"{A}": "target", "{a}": "left"}
            if name in with_b:
                fields["{B}"] = "reference"
            if name == "click_bell_press_stapler":
                fields["{b}"] = "right"
            data = templates(name)
            for split in ("seen", "unseen"):
                pool = data[split]
                assert pool and len(filter_instructions(pool.copy(), fields)) == len(pool), (name, split)


def test_spatial_templates_match_the_requested_side():
    for side, other in (("left", "right"), ("right", "left")):
        data = templates(f"place_a2b_{side}_novel")
        for text in data["seen"] + data["unseen"] + [data["full_description"], data["preference"]]:
            assert side in text and other not in text, text

    can = templates("place_can_right_of_plasticbox")
    for text in can["seen"] + can["unseen"]:
        assert "upright" in text and "right of the plastic box" in text, text


def test_handwritten_object_and_destination_phrases():
    cup = templates("move_cup_pad")
    assert "stapler" not in cup["full_description"] + cup["schema"]
    for text in cup["seen"] + cup["unseen"]:
        assert "{B} mat" in text or "{B} colored mat" in text, text

    # Object descriptions already include the article when substituted.
    fields = {"{A}": "001_bottle/base13", "{B}": "011_dustbin/base0", "{a}": "left"}
    for text in templates("adjust_bottle_dustbin")["unseen"]:
        sentence = replace_placeholders_unseen(text, fields)
        assert "the fallen the" not in sentence, sentence


def test_arm_hints_describe_the_correct_action():
    for name in RING:
        data = templates(name)
        assert any("{a}" in text for text in data["seen"]), name
        for text in data["seen"] + data["unseen"]:
            first, separator, second = text.partition(", then ")
            assert separator and "{A}" in first and "press the bell" in second, text
            assert "{a}" not in second, text
    pot = templates("lift_pot_to_pad")
    for text in pot["seen"] + pot["unseen"]:
        assert "both arms" in text and "{a}" not in text, text


def scene_attributes(path):
    """Read declarative scene fields without importing SAPIEN."""
    cls = next(node for node in ast.parse(path.read_text()).body if isinstance(node, ast.ClassDef))
    return {node.targets[0].id: ast.literal_eval(node.value)
            for node in cls.body if isinstance(node, ast.Assign)}


def test_candidate_generator_matches_reviewed_scenes(tmp_path):
    subprocess.run([sys.executable, str(ROOT / "suite/gen_scenes.py")], cwd=tmp_path, check=True)
    manifest = yaml.safe_load((ROOT / "suite/scenes_v2.yaml").read_text())
    for axis in manifest["axes"].values():
        for entry in axis["scenes"]:
            if entry["source"] != "generated":
                continue
            name = entry["name"]
            spec = Path("envs") / f"{name}.py"
            assert scene_attributes(tmp_path / "out" / spec) == scene_attributes(ROOT / spec), name
            path = tmp_path / "out" / "task_instruction" / f"{name}.json"
            generated = json.loads(path.read_text())
            for split in ("seen", "unseen"):
                assert generated[split] == templates(name)[split], (name, split)


def test_checklist_labels_match_scene_and_press_rules(tmp_path):
    # The generator writes beside its sources. Keep the checkout read-only.
    for name in ("gen_checklist.py", "gen_scenes.py", "scene_set.py", "table.py", "scenes.py",
                 "tested.json", "graspable.json", "scenes_v2.yaml"):
        shutil.copyfile(ROOT / "suite" / name, tmp_path / name)
    subprocess.run([sys.executable, "gen_checklist.py"], cwd=tmp_path, check=True)
    text = (tmp_path / "SCENE_GOALS.md").read_text()
    rows = {row.split("`")[1]: row for row in text.splitlines()
            if row.startswith("| ") and row.split("|")[1].strip().isdigit()}
    assert len(rows) == 48
    assert "Put the can on the coaster" in rows["move_can_coaster"]
    assert "pill bottle" not in text and "## D7 Mixture" in text
    for name in ("card_right_of_scanner", "card_right_of_scanner_mix"):
        assert "payment sign" in rows[name]
    for name in RING | {"attr_category_press_bell"}:
        assert "closed gripper" in rows[name]
