"""Update the protocol lock only after reviewing the scene definitions and episode lists."""
import argparse
import hashlib
import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def protocol_files(root):
    manifest = yaml.safe_load((root / "suite/scenes_v2.yaml").read_text())
    files = {
        "suite/scenes_v2.yaml", "suite/table.py", "script/eval_policy.py", "tools/preflight.py",
        "envs/__init__.py", "envs/_GLOBAL_CONFIGS.py", "envs/_base_task.py",
        "envs/_place_a2b_novel.py", "envs/_compo_scene.py", "envs/_contacts.py",
        "envs/_placement_judge.py", "envs/_robot_state.py",
        "suite/gen_seeds.py", "suite/diag/expert_smoke.py", "script/eval_diagnostic.py",
        "diagnostics/episode_probe.py", "diagnostics/grip_tracker.py", "diagnostics/conditions.py",
    }
    for axis in manifest["axes"].values():
        for scene in axis["scenes"]:
            name = scene["name"]
            files.update({f"envs/{name}.py", f"description/task_instruction/{name}.json",
                          f"suite/seeds/{name}.json"})

    for folder in ("envs/utils", "envs/robot", "envs/camera", "description/utils",
                   "description/objects_description", "description/task_instruction", "task_config"):
        for path in (root / folder).rglob("*"):
            if path.is_file() and path.suffix in (".py", ".json", ".yml", ".yaml"):
                files.add(path.relative_to(root).as_posix())
    return sorted(files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--candidate", action="store_true",
                        help="mark this lock as ineligible for formal submissions")
    args = parser.parse_args()

    lock = {"version": args.version}
    if args.candidate:
        lock["status"] = "candidate"
    lock["sha256"] = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                      for name in protocol_files(ROOT)}
    (ROOT / "protocol.lock.json").write_text(json.dumps(lock, indent=2) + "\n")


if __name__ == "__main__":
    main()
