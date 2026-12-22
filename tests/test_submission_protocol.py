"""Protocol provenance checks using synthetic runs and public digests only."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from tools import export_submission as export

ROOT = Path(__file__).resolve().parents[1]
LOCK = "protocol.lock.json"


def test_metadata_records_the_runtime_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("COMBO_STAGE2_BRIDGE", "1")
    subprocess.run([sys.executable, str(ROOT / "tools/run_metadata.py"), str(tmp_path),
                    "model", "move_can_coaster", "1", "demo_clean"], check=True)
    meta = json.loads((tmp_path / "_run_metadata.json").read_text())
    data = (ROOT / LOCK).read_bytes()
    assert meta["controls"]["COMBO_STAGE2_BRIDGE"] == "1"
    assert meta["protocol_version"] == json.loads(data)["version"]
    assert meta["sha256"][LOCK] == hashlib.sha256(data).hexdigest()


def test_legacy_protocol_and_explicit_override():
    meta = {"task": "demo", "sha256": {LOCK: "d32472002bcae7ebe61b3e4c517836d75c572e14cdac5b53aae5c1a800b98c46"}}
    assert export.run_protocol([meta], None) == ("formal48-v1", False)
    with pytest.raises(SystemExit, match="conflicting"):
        export.run_protocol([meta], "different")
    meta["sha256"][LOCK] = "a" * 64
    with pytest.raises(SystemExit, match="--protocol-version"):
        export.run_protocol([meta], None)
    assert export.run_protocol([meta], "legacy") == ("legacy", False)


def test_rejects_mixed_and_inconsistent_protocols():
    meta = {"task": "demo", "protocol_version": "custom", "sha256": {LOCK: "a" * 64}}
    assert export.run_protocol([meta], None) == ("custom", False)
    with pytest.raises(SystemExit, match="conflicting"):
        export.run_protocol([meta, dict(meta, protocol_version="old")], None)
    with pytest.raises(SystemExit, match="digest"):
        export.run_protocol([meta, dict(meta, sha256={LOCK: "b" * 64})], None)
    with pytest.raises(SystemExit, match="conflicting"):
        export.run_protocol([dict(meta, sha256={LOCK: next(iter(export.V1_LOCKS))})], None)


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Make one episode per scene, with a synthetic lock and no private seed files."""
    monkeypatch.setattr(export, "ROOT", str(tmp_path))
    hashes = {f"suite/seeds/{name}.json": hashlib.sha256(name.encode()).hexdigest()
              for name in export.scene_families()}
    raw = json.dumps({"version": "test-v2", "sha256": hashes}).encode()
    (tmp_path / LOCK).write_bytes(raw)
    output = tmp_path / "submission.json"
    monkeypatch.setattr(sys, "argv", ["export_submission.py", str(tmp_path / "run"),
                        "--out", str(output), "--display-name", "Example",
                        "--track", "open_system", "--kind", "agent"])

    def submit(names, *, seed_error=None, splits=None):
        for name in names:
            folder = tmp_path / "run" / name
            folder.mkdir(parents=True, exist_ok=True)
            path = f"suite/seeds/{name}.json"
            meta = {"task": name, "policy": "demo", "episodes": 1, "commit": "1234567",
                    "protocol_version": "test-v2", "controls": {"ROBOTWIN_FROZEN_SEEDS": "1"},
                    "sha256": {LOCK: hashlib.sha256(raw).hexdigest(), path: hashes.get(path)}}
            if name == names[0] and seed_error:
                seed_error(meta, path)
            (folder / "_run_metadata.json").write_text(json.dumps(meta))
            if splits:
                (folder / "_result.txt").write_text(f"Instruction Type: {splits[name]}\n")
            (folder / "_agent_timing.jsonl").write_text('{"episode": 0, "success": true}\n')
        export.main()
        return json.loads(output.read_text())["protocol"]
    return submit


def test_organizer_seeds_require_an_exact_match(run):
    names = list(export.scene_families())
    protocol = run(names)
    assert protocol["version"] == "test-v2"
    assert (protocol["scene_set"], protocol["seed_source"]) == ("formal48", "organizer_formal")
    for change in (lambda m, p: m["sha256"].update({p: "0" * 64}),
                   lambda m, p: m["sha256"].pop(p),
                   lambda m, p: m.pop("controls"),
                   lambda m, p: m["controls"].update(ROBOTWIN_FROZEN_SEEDS="0")):
        protocol = run(names, seed_error=change)
        assert (protocol["scene_set"], protocol["seed_source"]) == ("other", "self_generated_dev")


def test_scene_count_alone_does_not_establish_formal_coverage(run):
    names = list(export.scene_families())
    names[0] = "extra_scene"
    protocol = run(names)
    assert (protocol["scene_set"], protocol["seed_source"]) == ("other", "self_generated_dev")


def test_development_set_stays_development(run):
    protocol = run(export.load_yaml(export.DEV_SET)["scenes"])
    assert (protocol["scene_set"], protocol["seed_source"]) == ("dev6", "self_generated_dev")


def test_cannot_merge_different_policies(run):
    with pytest.raises(SystemExit, match="policy"):
        run(["move_can_coaster", "attr_category_press_bell"],
            seed_error=lambda meta, path: meta.update(policy="other"))


def test_official_export_requires_a_released_lock_and_matching_files(run, monkeypatch):
    monkeypatch.setattr(sys, "argv", sys.argv + ["--evaluated-by", "organizers"])
    names = list(export.scene_families())
    assert run(names)["scene_set"] == "formal48"
    with pytest.raises(SystemExit, match="Official exports"):
        run(names, seed_error=lambda meta, path: meta["sha256"].pop(path))


def test_export_reports_actual_instruction_split(run):
    names = ["move_can_coaster", "attr_category_press_bell"]
    splits = dict.fromkeys(names, "seen")
    assert run(names, splits=splits)["instruction_type"] == "seen"
    splits[names[0]] = "unseen"
    with pytest.raises(SystemExit, match="instruction split"):
        run(names, splits=splits)


@pytest.mark.parametrize("task,key", [
    ("stapler_pad_press", "STAPLER_STAGED_INSTRUCTION"),
    ("adjust_bottle_dustbin", "COMBO_STAGED_INSTRUCTION"),
    ("adjust_bottle_dustbin", "COMBO_STAGE2_BRIDGE"),
])
def test_oracle_run_is_not_a_standard_submission(run, task, key):
    with pytest.raises(SystemExit, match=key):
        run([task], seed_error=lambda m, p: m["controls"].update({key: "1"}))


def test_candidate_lock_cannot_certify_formal_results(tmp_path, monkeypatch):
    monkeypatch.setattr(export, "ROOT", str(tmp_path))
    path = "suite/seeds/example.json"
    data = {"version": "test-rc", "status": "candidate", "sha256": {path: "a" * 64}}
    raw = json.dumps(data).encode()
    (tmp_path / LOCK).write_bytes(raw)
    meta = {"task": "example", "controls": {"ROBOTWIN_FROZEN_SEEDS": "1"},
            "sha256": {LOCK: hashlib.sha256(raw).hexdigest(), path: data["sha256"][path]}}
    assert export.run_protocol([meta], None) == ("test-rc", False)


def test_lock_covers_every_protocol_input():
    from tools.lock_protocol import protocol_files

    lock = json.loads((ROOT / LOCK).read_text())
    assert sorted(lock["sha256"]) == protocol_files(ROOT)


@pytest.mark.parametrize("kind,expected", [("agent", 5), ("policy", 100)])
def test_partial_v1_run_cannot_be_published_as_official(run, monkeypatch, kind, expected):
    monkeypatch.setattr(export, "run_protocol", lambda metadata, version: ("formal48-v1", True))
    monkeypatch.setattr(sys, "argv", sys.argv[:-1] + [kind, "--evaluated-by", "organizers"])
    with pytest.raises(SystemExit, match=f"{expected} episodes per scene"):
        run(list(export.scene_families()))


@pytest.mark.parametrize("counts", [("0/1", "2/2"), ("1/1", "0/2"), ("1/1", "2/3")])
def test_invalid_cumulative_success_counts_are_rejected(tmp_path, counts):
    path = tmp_path / "scene.log"
    path.write_text("".join(f"Success rate: {pair}\n" for pair in counts))
    assert export.log_success_labels(path) is None
    path.write_text("Success rate: 0/1\nSuccess rate: 1/2\nSuccess rate: 1/3\n")
    assert export.log_success_labels(path) == [False, True, False]


def test_threshold_changes_are_scoped_to_the_scene(run, monkeypatch):
    from tools.run_metadata import scene_overrides

    monkeypatch.setenv("CUP_PAD_EPS_X", "0.0550")
    assert scene_overrides("move_cup_pad") == []
    monkeypatch.setenv("CUP_PAD_EPS_X", "0.5")
    assert scene_overrides("move_cup_pad") == ["CUP_PAD_EPS_X"]
    assert scene_overrides("move_can_coaster") == []

    def change(meta, path):
        meta["scene_overrides"] = scene_overrides("move_cup_pad")

    result = run(list(export.scene_families()), seed_error=change)
    assert result["seed_source"] == "self_generated_dev"


def test_agent_ledger_requires_exactly_one_entry_per_episode(tmp_path):
    ledger = tmp_path / "_agent_timing.jsonl"
    for indices in ([0, 0], [0, 2]):
        ledger.write_text("".join(json.dumps(dict(episode=i, success=True)) + "\n" for i in indices))
        with pytest.raises(SystemExit, match="missing or duplicate"):
            export.episode_records(tmp_path, "test", tmp_path / "absent.log", False)
