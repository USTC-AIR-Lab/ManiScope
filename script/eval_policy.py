import ast
from contextlib import nullcontext
import sys
import os
import time
import subprocess

sys.path.append("./")
sys.path.append(f"./policy")
from envs import CONFIGS_PATH
from envs.utils.create_actor import UnStableError

from pathlib import Path

import yaml
from datetime import datetime
import importlib
import argparse

from description.utils.generate_episode_instructions import sample_episode_instruction
from tools.preflight import load_frozen_episodes

current_file_path = os.path.abspath(__file__)
parent_directory = os.path.dirname(current_file_path)


def class_decorator(task_name):
    module = importlib.import_module(f"envs.{task_name}")
    return getattr(module, task_name)()


def eval_function_decorator(policy_name, model_name):
    return getattr(importlib.import_module(policy_name), model_name)


def get_camera_config(camera_type):
    camera_config_path = os.path.join(parent_directory, "../task_config/_camera_config.yml")

    assert os.path.isfile(camera_config_path), "task config file is missing"

    with open(camera_config_path, "r", encoding="utf-8") as f:
        args = yaml.load(f.read(), Loader=yaml.FullLoader)

    assert camera_type in args, f"camera {camera_type} is not defined"
    return args[camera_type]


def get_embodiment_config(robot_file):
    robot_config_file = os.path.join(robot_file, "config.yml")
    with open(robot_config_file, "r", encoding="utf-8") as f:
        embodiment_args = yaml.load(f.read(), Loader=yaml.FullLoader)
    return embodiment_args


def get_eval_video_size(args):
    head_camera_cfg = get_camera_config(args["camera"]["head_camera_type"])
    video_w = int(head_camera_cfg["w"])
    video_h = int(head_camera_cfg["h"])

    return f"{video_w}x{video_h}"


def get_eval_wrist_video_size(args):
    cfg = get_camera_config(args["camera"]["wrist_camera_type"])
    return f"{int(cfg['w'])}x{int(cfg['h'])}"


def want_wrist_video(args):
    if not args.get("camera", {}).get("collect_wrist_camera", True):
        return False
    return parse_bool(os.environ.get("EVAL_WRIST_VIDEO", "").strip() or "0")


def parse_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "y"}:
            return True
        if lowered in {"0", "false", "no", "n"}:
            return False
    return bool(value)


def parse_optional_nonnegative_int(value, name):
    if value is None:
        return None
    if isinstance(value, str) and value.strip().lower() in {"", "none", "null", "unlimited"}:
        return None
    parsed = int(value)
    if parsed < 0:
        raise ValueError(f"`{name}` must be >= 0 or None, got: {value}")
    return parsed


def _result_suffix_from_task_config(task_config):
    if task_config == "demo_clean":
        return "clean"
    if task_config == "demo_randomized":
        return "random"
    return None


def main(usr_args, *, probe=None):
    current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    task_name = usr_args["task_name"]
    task_config = usr_args["task_config"]
    ckpt_setting = usr_args["ckpt_setting"]
    # checkpoint_num = usr_args['checkpoint_num']
    policy_name = usr_args["policy_name"]
    instruction_type = usr_args["instruction_type"]
    skip_get_obs_within_replan = parse_bool(usr_args.get("skip_get_obs_within_replan", False))
    # Default to 50 episodes; the runner may explicitly override eval_num_episodes.
    eval_num_episodes = int(usr_args.get("eval_num_episodes", 50))
    if eval_num_episodes <= 0:
        raise ValueError(f"`eval_num_episodes` must be > 0, got: {eval_num_episodes}")
    max_success_videos = parse_optional_nonnegative_int(
        usr_args.get("max_success_videos"), "max_success_videos"
    )
    max_failure_videos = parse_optional_nonnegative_int(
        usr_args.get("max_failure_videos"), "max_failure_videos"
    )
    eval_output_dir = usr_args.get("eval_output_dir")
    save_dir = None
    video_save_dir = None
    video_size = None

    get_model = eval_function_decorator(policy_name, "get_model")

    with open(f"./task_config/{task_config}.yml", "r", encoding="utf-8") as f:
        args = yaml.load(f.read(), Loader=yaml.FullLoader)

    args['task_name'] = task_name
    args["task_config"] = task_config
    args["ckpt_setting"] = ckpt_setting

    embodiment_type = args.get("embodiment")
    embodiment_config_path = os.path.join(CONFIGS_PATH, "_embodiment_config.yml")

    with open(embodiment_config_path, "r", encoding="utf-8") as f:
        _embodiment_types = yaml.load(f.read(), Loader=yaml.FullLoader)

    def get_embodiment_file(embodiment_type):
        robot_file = _embodiment_types[embodiment_type]["file_path"]
        if robot_file is None:
            raise ValueError(f"No embodiment files for {embodiment_type}")
        return robot_file

    with open(CONFIGS_PATH + "_camera_config.yml", "r", encoding="utf-8") as f:
        _camera_config = yaml.load(f.read(), Loader=yaml.FullLoader)

    head_camera_type = args["camera"]["head_camera_type"]
    args["head_camera_h"] = _camera_config[head_camera_type]["h"]
    args["head_camera_w"] = _camera_config[head_camera_type]["w"]

    if len(embodiment_type) == 1:
        args["left_robot_file"] = get_embodiment_file(embodiment_type[0])
        args["right_robot_file"] = get_embodiment_file(embodiment_type[0])
        args["dual_arm_embodied"] = True
    elif len(embodiment_type) == 3:
        args["left_robot_file"] = get_embodiment_file(embodiment_type[0])
        args["right_robot_file"] = get_embodiment_file(embodiment_type[1])
        args["embodiment_dis"] = embodiment_type[2]
        args["dual_arm_embodied"] = False
    else:
        raise ValueError("embodiment must contain one or three entries")

    args["left_embodiment_config"] = get_embodiment_config(args["left_robot_file"])
    args["right_embodiment_config"] = get_embodiment_config(args["right_robot_file"])

    if len(embodiment_type) == 1:
        embodiment_name = str(embodiment_type[0])
    else:
        embodiment_name = str(embodiment_type[0]) + "+" + str(embodiment_type[1])

    if eval_output_dir is not None and str(eval_output_dir).strip() != "":
        save_dir = Path(str(eval_output_dir))
    else:
        save_dir = Path(f"eval_result/{task_name}/{policy_name}/{task_config}/{ckpt_setting}/{current_time}")
    save_dir.mkdir(parents=True, exist_ok=True)
    args["eval_output_dir"] = save_dir

    if args["eval_video_log"]:
        video_save_dir = save_dir
        video_size = get_eval_video_size(args)
        video_save_dir.mkdir(parents=True, exist_ok=True)
        args["eval_video_save_dir"] = video_save_dir

    # output camera config
    print("============= Config =============\n")
    print("\033[95mMessy Table:\033[0m " + str(args["domain_randomization"]["cluttered_table"]))
    print("\033[95mRandom Background:\033[0m " + str(args["domain_randomization"]["random_background"]))
    if args["domain_randomization"]["random_background"]:
        print(" - Clean Background Rate: " + str(args["domain_randomization"]["clean_background_rate"]))
    print("\033[95mRandom Light:\033[0m " + str(args["domain_randomization"]["random_light"]))
    if args["domain_randomization"]["random_light"]:
        print(" - Crazy Random Light Rate: " + str(args["domain_randomization"]["crazy_random_light_rate"]))
    print("\033[95mRandom Table Height:\033[0m " + str(args["domain_randomization"]["random_table_height"]))
    print("\033[95mRandom Head Camera Distance:\033[0m " + str(args["domain_randomization"]["random_head_camera_dis"]))

    print("\033[94mHead Camera Config:\033[0m " + str(args["camera"]["head_camera_type"]) + f", " +
          str(args["camera"]["collect_head_camera"]))
    print("\033[94mWrist Camera Config:\033[0m " + str(args["camera"]["wrist_camera_type"]) + f", " +
          str(args["camera"]["collect_wrist_camera"]))
    print("\033[94mEmbodiment Config:\033[0m " + embodiment_name)
    print("\n==================================")

    TASK_ENV = class_decorator(args["task_name"])
    args["policy_name"] = policy_name
    usr_args["left_arm_dim"] = len(args["left_embodiment_config"]["arm_joints_name"][0])
    usr_args["right_arm_dim"] = len(args["right_embodiment_config"]["arm_joints_name"][1])

    seed = usr_args["seed"]

    st_seed = 100000 * (1 + seed)
    test_num = eval_num_episodes

    model = get_model(usr_args)
    st_seed, suc_num = eval_policy(task_name,
                                   TASK_ENV,
                                   args,
                                   model,
                                   st_seed,
                                   test_num=test_num,
                                   video_size=video_size,
                                   instruction_type=instruction_type,
                                   skip_get_obs_within_replan=skip_get_obs_within_replan,
                                   max_success_videos=max_success_videos,
                                   max_failure_videos=max_failure_videos,
                                   probe=probe)

    result_suffix = _result_suffix_from_task_config(task_config)
    result_filename = f"_result_{result_suffix}.txt" if result_suffix is not None else "_result.txt"
    file_path = os.path.join(save_dir, result_filename)
    result_text = (
        f"Timestamp: {current_time}\n\n"
        f"Instruction Type: {instruction_type}\n\n"
        + str(suc_num / test_num)
    )
    with open(file_path, "w") as file:
        file.write(result_text)

    legacy_file_path = os.path.join(save_dir, "_result.txt")
    if legacy_file_path != file_path:
        with open(legacy_file_path, "w") as file:
            file.write(result_text)

    print(f"Data has been saved to {file_path}")
    # return task_reward


def _encoder(path, size):
    return subprocess.Popen([
        "ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pixel_format", "rgb24",
        "-video_size", size, "-framerate", "10", "-i", "-", "-pix_fmt", "yuv420p",
        "-vcodec", "libx264", "-crf", "23", str(path),
    ], stdin=subprocess.PIPE)


def _start_recording(env, args, video_size):
    if env.eval_video_path is None:
        return []
    directory = Path(env.eval_video_path)
    suffix = _result_suffix_from_task_config(args.get("task_config"))
    stem = f"episode{env.test_num}" + (f"_{suffix}" if suffix else "")
    head_path = directory / f".{stem}.tmp.mp4"
    paths = [(head_path, f"{stem}.mp4")]
    wrist = None
    if want_wrist_video(args):
        wrist_path = directory / f".{stem}_wrist.tmp.mp4"
        paths.append((wrist_path, f"{stem}_wrist.mp4"))
        wrist = _encoder(wrist_path, get_eval_wrist_video_size(args))
    env._set_eval_video_ffmpeg(_encoder(head_path, video_size), wrist)
    return paths


def _finish_recording(env, paths, success, keep):
    """Apply a single outcome and cap to the head and wrist views together."""
    env._del_eval_video_ffmpeg()
    folder = Path(env.eval_video_path) / ("success" if success else "failure")
    saved = False
    for source, filename in paths:
        if not source.is_file():
            continue
        if not keep:
            source.unlink()
            continue
        folder.mkdir(parents=True, exist_ok=True)
        source.replace(folder / filename)
        saved = True
    return saved


def _expert_episode(env, args, index, seed, *, frozen):
    """Fill the instruction fields. Only development runs search for a solvable seed."""
    try:
        env.setup_demo(now_ep_num=index, seed=seed, is_test=True, **dict(args, render_freq=0))
        fields = env.play_once()["info"]
        if not isinstance(fields, dict):
            raise ValueError("Missing episode instruction fields")
        if frozen or (env.plan_success and env.check_success()):
            return fields
    except Exception as exc:
        if not frozen and isinstance(exc, UnStableError):
            return None
        kind = "frozen" if frozen else "development"
        raise RuntimeError(f"{args['task_name']}: expert replay failed for {kind} episode {index}") from exc
    finally:
        env.close_env()
    return None


def _episode_inputs(env, args, start, count, split, probe):
    """Yield an instruction and a stable log key for each state to be scored."""
    name = args["task_name"]
    forced = probe.forced_instruction(env) if probe else None
    frozen = None
    if os.environ.get("ROBOTWIN_FROZEN_SEEDS", "1") != "0":
        offset = probe.seed_offset() if probe else 0
        frozen = load_frozen_episodes(name, count, offset=offset)

    if frozen is not None:
        print(f"[frozen] Replaying {len(frozen)} episodes of {name}")
        for index, (seed, key) in enumerate(frozen[:count]):
            text = forced
            if text is None:
                fields = _expert_episode(env, args, index, seed, frozen=True)
                text = sample_episode_instruction(name, fields, split, seed)
            yield index, seed, key, text
        return

    limit = int(os.environ.get("ROBOTWIN_MAX_EXPERT_SEED_ATTEMPTS", "100"))
    if limit < 1:
        raise ValueError("ROBOTWIN_MAX_EXPERT_SEED_ATTEMPTS must be positive")
    seed = start
    for index in range(count):
        for _ in range(limit):
            fields = _expert_episode(env, args, index, seed, frozen=False)
            if fields is not None:
                break
            seed += 1
        else:
            raise RuntimeError(f"No expert-validated seed for {name} after {limit} attempts. Episode is unscored.")
        text = forced if forced is not None else sample_episode_instruction(name, fields, split, seed)
        yield index, seed, seed, text
        seed += 1


def _write_record(directory, file, index, *fields):
    with (directory / file).open("a", encoding="utf-8") as stream:
        print(f"episode{index}", *fields, sep="\t", file=stream)


def _log_latency(directory, index, latencies, model, steps, wall):
    timings = sorted(latencies)
    count = len(timings)
    total = sum(latencies)
    model_times = getattr(model, "infer_times", None)
    model_total = f"{sum(model_times):.4f}" if model_times else "-"
    model_mean = f"{sum(model_times) / len(model_times):.4f}" if model_times else "-"

    def percentile(fraction):
        return timings[min(count - 1, int(fraction * count))] if count else 0.0

    _write_record(directory, "_latency.txt", index,
                  f"calls={count}", f"eval_wall_total={total:.4f}", f"eval_wall_mean={total / max(count, 1):.4f}",
                  f"eval_wall_p50={percentile(.5):.4f}", f"eval_wall_p95={percentile(.95):.4f}",
                  f"model_total={model_total}", f"model_mean={model_mean}", f"steps={steps}", f"episode_wall={wall:.2f}")


def _log_motion(directory, index, env, success):
    """Preserve the per-episode fields consumed by failure and timing analyses."""
    outcome = "success" if success else "failure"
    clearance = getattr(env, "_max_clearance", None)
    if clearance is not None:
        motion = getattr(env, "_maxdisp", None) or {}
        target = getattr(env, "TARGET", "target")
        moved = f"{motion[target]:.4f}" if target in motion else "-"
        others = max((value for role, value in motion.items() if role != target), default=0.0)
        distractor = f"{others:.4f}" if motion else "-"
        held = getattr(env, "_max_clearance_held", -1e9)
        grip = f"{held:.4f}" if held > -1e8 else "never_gripped"
        threshold = getattr(env, "_clearance_thr", None) or 0.
        _write_record(directory, "_lift.txt", index, f"max_clearance={clearance:.4f}",
                      f"max_gripped_clearance={grip}", f"threshold={threshold:.4f}",
                      f"target_displacement={moved}", f"max_distractor_displacement={distractor}", outcome)

    distance = getattr(env, "_min_contact_d", None)
    contacted = distance is not None and distance < 1e8
    wants_contact_log = getattr(env, "wants_contact_log", None)
    if contacted or (wants_contact_log and wants_contact_log()):
        value = f"{distance:.4f}" if contacted else "never_contacted"
        threshold = getattr(env, "_contact_thr", None) or 0.
        _write_record(directory, "_contact.txt", index, f"min_distance={value}", f"threshold={threshold:.4f}", outcome)


def _rollout(env, model, evaluate, skip_replans, observer):
    """Run full decisions and let a diagnostic stop at a decision boundary."""
    started = time.perf_counter()
    latencies = []
    success = False
    if hasattr(model, "infer_times"):
        model.infer_times = []
    while env.take_action_cnt < env.step_lim:
        need_obs = (not skip_replans or not hasattr(model, "should_request_observation")
                    or model.should_request_observation())
        observation = env.get_obs() if need_obs else None
        before = time.perf_counter()
        evaluate(env, model, observation)
        latencies.append(time.perf_counter() - before)
        if env.eval_success:
            success = True
            if getattr(env, "_post_success_actions", 0) >= int(getattr(env, "POST_SUCCESS_ACTIONS", 0)):
                break
        if observer and observer.complete():
            break
    return success, latencies, time.perf_counter() - started


def eval_policy(task_name,
                TASK_ENV,
                args,
                model,
                st_seed,
                test_num=50,
                video_size=None,
                instruction_type=None,
                skip_get_obs_within_replan=False,
                max_success_videos=None,
                max_failure_videos=None,
                *, probe=None):
    print(f"\033[34mTask Name: {args['task_name']}\033[0m")
    print(f"\033[34mPolicy Name: {args['policy_name']}\033[0m")

    TASK_ENV.suc = TASK_ENV.test_num = 0
    eval_func = eval_function_decorator(args["policy_name"], "eval")
    reset_func = eval_function_decorator(args["policy_name"], "reset_model")
    args = dict(args, eval_mode=True)
    clear_every = args["clear_cache_freq"]
    video_dir = args.get("eval_video_save_dir")
    output = args.get("eval_output_dir") or video_dir
    directory = Path(output) if output else None
    if directory is not None:
        directory.mkdir(parents=True, exist_ok=True)
    limits = {True: max_success_videos, False: max_failure_videos}
    saved = {True: 0, False: 0}
    prefix = int(os.environ.get("ROBOTWIN_VIDEO_FIRST_N", "10"))
    next_seed = st_seed
    inputs = _episode_inputs(TASK_ENV, args, st_seed, test_num, instruction_type, probe)
    for index, seed, key, instruction in inputs:
        next_seed = seed + 1
        episode_args = dict(args, eval_video_save_dir=video_dir if index < prefix else None)
        TASK_ENV.setup_demo(now_ep_num=index, seed=seed, is_test=True, **episode_args)
        recordings = []
        outcome = None
        try:
            TASK_ENV.set_instruction(instruction=instruction)
            if directory is not None:
                stages = getattr(TASK_ENV, "_stage_instructions", None)
                logged = " → ".join(stages) if stages else instruction
                _write_record(directory, "_instructions.txt", index, f"seed={key}", logged)

            recordings = _start_recording(TASK_ENV, episode_args, video_size)
            session = probe.observe(TASK_ENV) if probe else nullcontext()
            with session as observer:
                reset_func(model)
                succ, latencies, wall = _rollout(TASK_ENV, model, eval_func, skip_get_obs_within_replan, observer)
                if observer:
                    observer.write(args, model, index, key, instruction, succ, wall)
            if directory is not None:
                _log_latency(directory, index, latencies, model, TASK_ENV.take_action_cnt, wall)
                _log_motion(directory, index, TASK_ENV, succ)
            outcome = succ
        finally:
            if recordings:
                limit = limits.get(outcome)
                keep = outcome is not None and (limit is None or saved[outcome] < limit)
                if _finish_recording(TASK_ENV, recordings, outcome, keep):
                    saved[outcome] += 1
            TASK_ENV.close_env(clear_cache=clear_every > 0 and (index + 1) % clear_every == 0)
            if TASK_ENV.render_freq:
                TASK_ENV.viewer.close()

        if succ:
            TASK_ENV.suc += 1
            print("\033[92mSuccess!\033[0m")
        else:
            print("\033[91mFail!\033[0m")

        TASK_ENV.test_num += 1

        print(
            f"\033[93m{task_name}\033[0m | \033[94m{args['policy_name']}\033[0m | \033[92m{args['task_config']}\033[0m | \033[91m{args['ckpt_setting']}\033[0m\n"
            f"Success rate: \033[96m{TASK_ENV.suc}/{TASK_ENV.test_num}\033[0m => \033[95m{round(TASK_ENV.suc/TASK_ENV.test_num*100, 1)}%\033[0m\n"
        )

    return next_seed, TASK_ENV.suc


def parse_args_and_config():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=str, required=True)
    parser.add_argument("--overrides", nargs=argparse.REMAINDER)
    args = parser.parse_args()

    with open(args.config, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    pairs = args.overrides or []
    if len(pairs) % 2:
        parser.error("--overrides expects key/value pairs")
    for key, value in zip(pairs[::2], pairs[1::2]):
        try:
            parsed = ast.literal_eval(value)
        except (ValueError, SyntaxError):
            parsed = value
        config[key.removeprefix("--")] = parsed
    return config


def run_cli(*, probe=None):
    from test_render import Sapien_TEST

    Sapien_TEST()
    main(parse_args_and_config(), probe=probe)


if __name__ == "__main__":
    run_cli()
