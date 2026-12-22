"""Generate expert-checked development episodes. Keep the resulting files private."""
import argparse
import json
from pathlib import Path
import sys

sys.path.append("./")
from suite.diag.expert_smoke import build_args, class_decorator, expert_trial


def generate(name, count, start, max_tries):
    env = class_decorator(name)
    args = build_args(name)
    seeds, poses = [], []
    for tries in range(1, max_tries + 1):
        seed = start + tries - 1
        result = expert_trial(env, args, tries, seed)
        if result is None:
            continue
        snapshot, _ = result
        seeds.append(seed)
        poses.append(snapshot)
        if len(seeds) % 10 == 0:
            print(f"{name}: {len(seeds)}/{count} ({tries} attempts)", flush=True)
        if len(seeds) == count:
            return {"task": name, "count": count, "seed_start": start, "tried": tries,
                    "yield": round(count / tries, 4), "seeds": seeds, "init_poses": poses}
    raise SystemExit(f"{name}: only {len(seeds)}/{count} valid episodes. No file written.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scene")
    parser.add_argument("count", nargs="?", type=int, default=100)
    parser.add_argument("seed_start", nargs="?", type=int, default=300000)
    parser.add_argument("max_tries", nargs="?", type=int, default=4000)
    options = parser.parse_args()
    if not 0 < options.count <= options.max_tries:
        parser.error("count must be positive and no larger than max_tries")
    if options.seed_start < 0 or options.seed_start + options.max_tries > 2**32:
        parser.error("search range must fit unsigned 32-bit seeds")

    output = Path("suite/seeds") / f"{options.scene}.json"
    data = generate(options.scene, options.count, options.seed_start, options.max_tries)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, indent=1) + "\n")
    print(f"{output}: {data['count']} accepted in {data['tried']} attempts", flush=True)
