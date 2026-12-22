"""Run the expert with the same success and instruction checks as seed generation."""
import argparse
import importlib
from pathlib import Path
import sys

import yaml

sys.path.append("./")
from description.utils.generate_episode_instructions import sample_episode_instruction
from envs import CONFIGS_PATH
from envs.utils.create_actor import UnStableError


def class_decorator(name):
    module = importlib.import_module(f"envs.{name}")
    return getattr(module, name)()


def build_args(task_name, task_config="demo_clean"):
    directory = Path(CONFIGS_PATH)
    args = yaml.safe_load((directory / f"{task_config}.yml").read_text())
    args.update(task_name=task_name, task_config=task_config, ckpt_setting="", render_freq=0, eval_mode=True)
    robots = yaml.safe_load((directory / "_embodiment_config.yml").read_text())
    cameras = yaml.safe_load((directory / "_camera_config.yml").read_text())
    head = cameras[args["camera"]["head_camera_type"]]
    args.update(head_camera_h=head["h"], head_camera_w=head["w"])

    names = args["embodiment"]
    args["dual_arm_embodied"] = len(names) == 1
    if len(names) > 1:
        args["embodiment_dis"] = names[2]
    for side, name in (("left", names[0]), ("right", names[0] if len(names) == 1 else names[1])):
        folder = robots[name]["file_path"]
        args[f"{side}_robot_file"] = folder
        args[f"{side}_embodiment_config"] = yaml.safe_load((Path(folder) / "config.yml").read_text())
    return args


def expert_trial(env, args, index, seed):
    """Reject unstable or unsolved states. Surface unexpected errors and broken templates."""
    try:
        env.setup_demo(now_ep_num=index, seed=seed, is_test=True, **args)
        poses = {}
        for role, actor in getattr(env, "_actors", {}).items():
            pose = actor.get_pose()
            poses[role] = [round(float(x), 5) for x in (*pose.p, *pose.q)]
        fields = env.play_once()["info"]
        if not env.plan_success or not env.check_success():
            return None
        prompts = {split: sample_episode_instruction(args["task_name"], fields, split, seed)
                   for split in ("seen", "unseen")}
        return poses, prompts
    except UnStableError:
        return None
    finally:
        env.close_env()


def smoke(task_name, target, max_tries, seed0):
    env = class_decorator(task_name)
    args = build_args(task_name)
    successes, tries, last = 0, 0, None
    while successes < target and tries < max_tries:
        result = expert_trial(env, args, tries, seed0 + tries)
        tries += 1
        if result is not None:
            _, prompts = result
            last = prompts["unseen"]
            successes += 1
    return successes, tries, last


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tasks", nargs="+")
    parser.add_argument("--target", type=int, default=2)
    parser.add_argument("--max_tries", type=int, default=15)
    parser.add_argument("--seed0", type=int, default=0)
    options = parser.parse_args()
    failed = False
    for task in options.tasks:
        try:
            n, total, instruction = smoke(task, options.target, options.max_tries, options.seed0)
        except Exception as exc:
            print(f"[FATAL] {task}: {exc!r}", flush=True)
            failed = True
            continue
        tag = "OK  " if n else "ZERO"
        print(f"[{tag}] {task}: expert {n}/{total}  instr={instruction!r}", flush=True)
        failed |= n == 0
    sys.exit(failed)
