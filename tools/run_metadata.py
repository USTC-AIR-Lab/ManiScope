"""Record reproducibility metadata. Only collect known evaluation controls."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
CONTROLS = ("ROBOTWIN_FROZEN_SEEDS", "ROBOTWIN_VIDEO_FIRST_N", "EVAL_WRIST_VIDEO",
            "STAPLER_STAGED_INSTRUCTION", "COMBO_STAGED_INSTRUCTION", "COMBO_STAGE2_BRIDGE")


# Only these settings directly change the reviewed scene or its acceptance threshold.
# Keep the values private. The exporter only needs to know which defaults changed.
SCENE_DEFAULTS = {
    "move_cup_pad": {"CUP_PAD_EPS_X": .055, "CUP_PAD_EPS_Y": .035, "CUP_PAD_EPS_Z": .02},
    "attr_bind_bottle": {"ATTR_MOVED_EPS": .05},
    "adjust_bottle_dustbin": {
        "COMBO_BOTTLE": "001_bottle", "COMBO_BOTTLE_ID": "13", "COMBO_DUSTBIN_PREFILL": 2,
        "COMBO_TABLE_BIAS": .38, "COMBO_RELEASE_AFTER_ADJUST": "0",
    },
}


def scene_overrides(task):
    changed = []
    for key, default in SCENE_DEFAULTS.get(task, {}).items():
        value = os.environ.get(key)
        if value is not None and type(default)(value) != default:
            changed.append(key)
    return changed


def git(*args):
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    if result.returncode:
        print(f"Warning: git {args[0]} failed. Check repository ownership and access.", file=sys.stderr)
        return None
    return result.stdout.strip()


def main(out, policy, task, episodes, task_config):
    paths = ["suite/scenes_v2.yaml", "suite/policies.yaml", f"suite/seeds/{task}.json"]
    status = git("status", "--porcelain")
    record = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "commit": git("rev-parse", "HEAD"),
        "dirty": None if status is None else bool(status),
        "policy": policy,
        "task": task,
        "episodes": int(episodes),
        "task_config": task_config,
        "controls": {name: os.environ.get(name) for name in CONTROLS},
        "scene_overrides": scene_overrides(task),
        "sha256": {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest()
                   for p in paths if (ROOT / p).is_file()},
    }
    lock = ROOT / "protocol.lock.json"
    if lock.is_file():
        data = lock.read_bytes()
        record["protocol_version"] = json.loads(data)["version"]
        record["sha256"][lock.name] = hashlib.sha256(data).hexdigest()
    Path(out, "_run_metadata.json").write_text(json.dumps(record, indent=2) + "\n")


if __name__ == "__main__":
    main(*sys.argv[1:])
