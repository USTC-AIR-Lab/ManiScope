"""Validate evaluation inputs without importing simulation or model packages."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
ROOT = Path(__file__).resolve().parents[1]


def load_frozen_episodes(task, count, *, offset=0, root=ROOT):
    """Return (seed, log identifier) pairs. Keep the actual seed out of run logs."""
    if not re.fullmatch(r"[A-Za-z0-9_]+", task):
        raise ValueError("Invalid task name")
    if count < 1 or offset < 0:
        raise ValueError("Episode count must be positive and offset nonnegative")
    relative = f"suite/seeds/{task}.json"
    path = root / relative
    if not path.is_file():
        lock = root / "protocol.lock.json"
        if lock.is_file() and relative in json.loads(lock.read_text())["sha256"]:
            raise RuntimeError(f"{task}: missing frozen seeds. Generate development seeds "
                               "with suite/gen_seeds.py (see suite/seeds/README.md).")
        return None  # Unlisted RoboTwin tasks can search for expert-solvable seeds.

    raw = path.read_bytes()
    data = json.loads(raw)
    seeds = data.get("seeds") if isinstance(data, dict) else None
    if not isinstance(seeds, list) or data.get("task", task) != task:
        raise ValueError(f"{task}: invalid seed file or task mismatch")
    if not all(type(seed) is int and 0 <= seed < 2**32 for seed in seeds):
        raise ValueError(f"{task}: seeds must be unsigned 32-bit integers")
    if len(set(seeds)) != len(seeds) or data.get("count", len(seeds)) != len(seeds):
        raise ValueError(f"{task}: duplicate seeds or count mismatch")
    if offset + count > len(seeds):
        raise RuntimeError(f"{task}: fewer frozen seeds than requested episodes at offset {offset}")

    # The file digest and row number identify the same episode across diagnostic chunks.
    tag = hashlib.sha256(raw).hexdigest()[:16]
    return [(seeds[i], f"{tag}.{i}") for i in range(offset, offset + count)]


def validate(tasks, episodes, task_config, frozen=True, root=ROOT):
    errors = []
    if episodes < 1:
        errors.append("episodes must be positive")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", task_config) or not (root / "task_config" / (task_config + ".yml")).is_file():
        errors.append("unknown task configuration")
    for task in tasks:
        if not re.fullmatch(r"[A-Za-z0-9_]+", task):
            errors.append("invalid task name"); continue
        for folder, suffix in [("envs", ".py"), ("description/task_instruction", ".json")]:
            if not (root / folder / (task + suffix)).is_file():
                errors.append(f"{task}: missing {folder} file")
        if frozen and episodes > 0:
            try:
                if load_frozen_episodes(task, episodes, root=root) is None:
                    errors.append(f"{task}: missing frozen seeds")
            except (ValueError, RuntimeError, OSError) as exc:
                errors.append(str(exc))
    return errors

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--episodes", type=int, default=50)
    ap.add_argument("--task-config", default="demo_clean")
    ap.add_argument("tasks", nargs="+")
    a = ap.parse_args()
    errors = validate(a.tasks, a.episodes, a.task_config, os.environ.get("ROBOTWIN_FROZEN_SEEDS", "1") != "0")
    if errors:
        raise SystemExit("Preflight failed:\n" + "\n".join(errors))

if __name__ == "__main__": main()
