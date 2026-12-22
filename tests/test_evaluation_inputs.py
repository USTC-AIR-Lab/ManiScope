"""Reproducibility and error handling shared by normal and diagnostic runs."""
from functools import partial
import importlib.util
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
from types import SimpleNamespace as NS

import numpy as np
import pytest

from description.utils.generate_episode_instructions import (
    generate_episode_descriptions, sample_episode_instruction, stage_instructions,
)
from tools.preflight import load_frozen_episodes

ROOT = Path(__file__).resolve().parents[1]


def test_instruction_is_independent_of_run_length_and_global_rng():
    task = "adjust_bottle_dustbin"
    fields = {"{A}": "001_bottle/base13", "{B}": "011_dustbin/base0", "{a}": "left"}
    state = random.getstate()
    for seed in (1, 12, 71):
        full = generate_episode_descriptions(task, [fields], 100, rng=random.Random(seed))[0]
        for split in ("seen", "unseen"):
            expected = np.random.RandomState(seed).choice(full[split])
            assert sample_episode_instruction(task, fields, split, seed) == expected
    assert random.getstate() == state
    with pytest.raises(ValueError, match="no unseen template"):
        sample_episode_instruction(task, {"{a}": "left"}, "unseen", 1)


@pytest.mark.parametrize("suffix", ["", "_hold", "_throw"])
def test_optional_stages_use_a_single_reproducible_object_name(suffix):
    bottle = "001_bottle/base13"
    first = ("adjust_bottle", {"{A}": bottle, "{a}": "left"})
    second = ("_combo_stage_dustbin" + suffix, {"{A}": bottle, "{B}": "011_dustbin/base0"})
    descriptions = json.loads((ROOT / f"description/objects_description/{bottle}.json").read_text())
    for split in ("seen", "unseen"):
        pair = stage_instructions(first, second, split=split, seed=43)
        assert pair == stage_instructions(first, second, split=split, seed=43)
        assert any(all(label in prompt for prompt in pair) for label in descriptions[split])
        assert all("{" not in text for text in pair)
        repeated = stage_instructions(second, second, split=split, seed=43)
        assert repeated[0] == repeated[1]


def test_missing_frozen_inputs_do_not_trigger_a_different_protocol(tmp_path):
    path = tmp_path / "suite/seeds/sample.json"
    lock = {"sha256": {"suite/seeds/sample.json": "dummy"}}
    (tmp_path / "protocol.lock.json").write_text(json.dumps(lock))
    with pytest.raises(RuntimeError, match="missing frozen seeds"):
        load_frozen_episodes("sample", 1, root=tmp_path)
    assert load_frozen_episodes("unlisted", 1, root=tmp_path) is None
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"seeds": [10, 20, 30]}))
    episodes = load_frozen_episodes("sample", 2, offset=1, root=tmp_path)
    assert [seed for seed, key in episodes] == [20, 30]
    assert episodes == load_frozen_episodes("sample", 3, root=tmp_path)[1:]
    assert len({key for seed, key in episodes}) == 2
    with pytest.raises(RuntimeError, match="fewer frozen seeds"):
        load_frozen_episodes("sample", 3, offset=1, root=tmp_path)


def test_diagnostic_launcher_matches_legacy_setup(tmp_path):
    (tmp_path / "script").mkdir()
    shutil.copy(ROOT / "script/eval_policy.py", tmp_path / "script")
    subprocess.run([sys.executable, str(ROOT / "diagnostics/make_eval_diagnostic.py"), str(tmp_path)],
                   check=True)
    output = Path("script/eval_diagnostic.py")
    assert (tmp_path / output).read_bytes() == (ROOT / output).read_bytes()


@pytest.mark.parametrize("change", [
    {"task": "different"}, {"count": 10}, {"seeds": [7, 7]},
    {"seeds": [True]}, {"seeds": [None]}, {"seeds": [2**32]}, {"seeds": "123"},
])
def test_invalid_seed_files_fail_before_replay(tmp_path, change):
    path = tmp_path / "suite/seeds/example.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"task": "example", "seeds": [1, 2], **change}))
    with pytest.raises(ValueError):
        load_frozen_episodes("example", 1, root=tmp_path)


@pytest.fixture
def probe(tmp_path, monkeypatch):
    """Drive the real diagnostic loop with a one-step policy and no renderer."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setitem(sys.modules, "envs", NS(CONFIGS_PATH=""))
    monkeypatch.setitem(sys.modules, "envs.utils.create_actor", NS(UnStableError=RuntimeError))
    for key in list(os.environ):
        if key.startswith("PROBE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("ROBOTWIN_FROZEN_SEEDS", "1")
    monkeypatch.setenv("ROBOTWIN_VIDEO_FIRST_N", "0")
    from diagnostics import episode_probe
    spec = importlib.util.spec_from_file_location("_probe", ROOT / "script/eval_policy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.eval_policy = partial(module.eval_policy, probe=episode_probe)

    env = NS(TARGET="target", _actors={"target": 1, "other": 2}, eval_video_path=None,
             close_env=lambda **kwargs: None, get_obs=lambda: {}, render_freq=0, step_lim=1)
    policy = NS(reset_model=lambda model: None)
    monkeypatch.setitem(sys.modules, "test_policy", policy)
    args = dict(task_name="move_can_coaster", policy_name="test_policy", clear_cache_freq=5,
                task_config="demo_clean", ckpt_setting="dev", eval_video_save_dir=str(tmp_path))

    def setup(**kwargs):
        assert env.TARGET == "target"
        env.take_action_cnt = 0
        env.eval_success = False

    def act(task, model, observation):
        model.append((task.TARGET, task.instruction))
        task.take_action_cnt += 1

    policy.eval = act
    env.setup_demo = setup
    env.set_instruction = lambda instruction: setattr(env, "instruction", instruction)
    module.load_frozen_episodes = lambda *args, **kwargs: [(17, "row.0"), (23, "row.1")]
    return module, env, args


def test_blank_probe_and_target_override_are_isolated_per_episode(probe, monkeypatch, tmp_path):
    module, env, args = probe
    monkeypatch.setenv("PROBE_INSTRUCTION", "")
    monkeypatch.setenv("PROBE_TARGET_ROLE", "other")
    seen = []
    module.eval_policy(args["task_name"], env, args, seen, 0, test_num=2, instruction_type="unseen")
    assert seen == [("other", ""), ("other", "")]
    assert env.TARGET == "target"
    log = (tmp_path / "_instructions.txt").read_text().splitlines()
    assert log == ["episode0\tseed=row.0\t", "episode1\tseed=row.1\t"]


def test_oracle_cannot_override_a_forced_instruction(probe, monkeypatch):
    module, env, args = probe
    env.STAGED_INSTRUCTION = True
    monkeypatch.setenv("PROBE_INSTRUCTION", "specific diagnostic prompt")
    with pytest.raises(ValueError, match="PROBE_INSTRUCTION"):
        module.eval_policy(args["task_name"], env, args, [], 0, test_num=1)


def test_diagnostic_never_mixes_protocols(tmp_path, monkeypatch):
    from diagnostics import run_diagnostic as runner

    monkeypatch.setattr(runner, "REPO", tmp_path)
    lock = tmp_path / "protocol.lock.json"
    lock.write_text('{"version": "before"}')
    old = tmp_path / "old"
    existing = old / "scene/job"
    existing.mkdir(parents=True)
    (existing / "job.json").write_text('{"records": 3}')
    with pytest.raises(SystemExit, match="separate --out"):
        runner.prepare_output(old)

    current = tmp_path / "current"
    runner.prepare_output(current)
    runner.prepare_output(current)
    lock.write_text('{"version": "after"}')
    with pytest.raises(SystemExit, match="separate --out"):
        runner.prepare_output(current)


def test_diagnostic_skips_only_complete_matching_jobs(tmp_path):
    from diagnostics.run_diagnostic import completed

    job = {"episodes": 1, "seed_file_sha256": "original", "instruction": ""}
    record = tmp_path / "probe.jsonl"
    manifest = tmp_path / "job.json"
    manifest.write_text(json.dumps(dict(job, rc=0, records=1)))
    assert not completed(tmp_path, job)
    record.write_text("{}\n")
    assert completed(tmp_path, job)
    assert not completed(tmp_path, dict(job, seed_file_sha256="new"))
    assert not completed(tmp_path, dict(job, instruction="lift"))
    manifest.write_text(json.dumps(dict(job, rc=1, records=1)))
    assert not completed(tmp_path, job)


def test_episode_logs_and_cache_intervals_do_not_depend_on_video(probe, monkeypatch, tmp_path):
    from tools.export_submission import read_latency

    module, env, args = probe
    args.update(eval_output_dir=str(tmp_path), eval_video_save_dir=None, clear_cache_freq=2)
    monkeypatch.setenv("PROBE_INSTRUCTION", "Move the can.")
    clears = []
    env.close_env = lambda clear_cache: clears.append(clear_cache)
    env._max_clearance = .12
    env._max_clearance_held = .08
    env._clearance_thr = .1
    env._maxdisp = {"target": .12, "other": .02}
    env.wants_contact_log = lambda: True
    env._min_contact_d = 1e9
    module.eval_policy(args["task_name"], env, args, [], 0, test_num=2)
    assert clears == [False, True]
    for name in ("instructions", "latency", "lift", "contact"):
        lines = (tmp_path / f"_{name}.txt").read_text().splitlines()
        assert [line.split("\t")[0] for line in lines] == ["episode0", "episode1"]
    assert "max_gripped_clearance=0.0800" in (tmp_path / "_lift.txt").read_text()
    assert "min_distance=never_contacted" in (tmp_path / "_contact.txt").read_text()
    assert read_latency(tmp_path / "_latency.txt")[0]["recorded_steps"] == 1


def test_video_prefix_and_caps_apply_to_both_cameras(probe, monkeypatch, tmp_path):
    module, env, args = probe
    monkeypatch.setenv("PROBE_INSTRUCTION", "Put the can on the coaster.")
    monkeypatch.setenv("ROBOTWIN_VIDEO_FIRST_N", "2")
    monkeypatch.setenv("EVAL_WRIST_VIDEO", "1")
    monkeypatch.setattr(module, "get_eval_wrist_video_size", lambda args: "320x240")
    module.load_frozen_episodes = lambda *a, **kw: [(1, "dev.0"), (2, "dev.1"), (3, "dev.2")]
    original_setup = env.setup_demo
    calls = []

    def setup(**kw):
        original_setup(**kw)
        env.eval_video_path = kw["eval_video_save_dir"]

    def ffmpeg(command, stdin):
        calls.append(command[0])
        Path(command[-1]).write_bytes(b"clip")
        return NS()

    env.setup_demo = setup
    env._set_eval_video_ffmpeg = lambda head, wrist: None
    env._del_eval_video_ffmpeg = lambda: None
    monkeypatch.setattr(module.subprocess, "Popen", ffmpeg)
    module.eval_policy(args["task_name"], env, args, [], 0, test_num=3,
                       video_size="320x240", max_failure_videos=1)
    assert calls == ["ffmpeg"] * 4
    assert sorted(p.name for p in tmp_path.rglob("*.mp4")) == ["episode0_clean.mp4", "episode0_clean_wrist.mp4"]
    assert len((tmp_path / "_instructions.txt").read_text().splitlines()) == 3


@pytest.mark.parametrize("explicit_roles", [False, True])
def test_first_chunk_records_each_action_and_measured_joints(probe, monkeypatch, tmp_path, explicit_roles):
    module, env, args = probe
    log = tmp_path / "selection.jsonl"
    monkeypatch.setenv("PROBE_LOG", str(log))
    monkeypatch.setenv("PROBE_INSTRUCTION", "")
    monkeypatch.setenv("PROBE_FIRST_CHUNK", "1")
    env.step_lim = 42
    env.robot = NS(get_left_arm_jointState=lambda: [.88] * 7, get_right_arm_jointState=lambda: [.88] * 7)
    monkeypatch.setitem(sys.modules, "envs._robot_state", NS(measured_joint_vector=lambda robot: [.31] * 14))
    del env._actors
    target, other = np.zeros(3), np.zeros(3)
    env.a, env.b = NS(get_pose=lambda: NS(p=target)), NS(get_pose=lambda: NS(p=other))
    if explicit_roles:
        monkeypatch.setenv("PROBE_ROLES", json.dumps({"target": "a", "other": "b"}))
    else:
        env.objects = {"target": env.a, "other": env.b}

    def take(action, action_type="qpos"):
        env.take_action_cnt += 1
        (target if env.take_action_cnt == 1 else other)[0] += action[0]

    def chunk(task, model, observation):
        task.take_action([.06] * 14, action_type="ee")
        task.take_action([.10] * 14, "ee")

    env.take_action = take
    monkeypatch.setattr(sys.modules["test_policy"], "eval", chunk)
    module.eval_policy(args["task_name"], env, args, [], 0, test_num=1)
    row = json.loads(log.read_text())
    assert (row["steps"], row["step_lim"]) == (2, 42)
    assert (row["first_moved"], row["first_moved_step"]) == ("target", 1)
    assert row["maxdisp"] == {"target": .06, "other": .10}
    assert row["first_chunk"]["action_type"] == "ee"
    assert row["first_chunk"]["joints"] == [[.31] * 14] * 2
    assert env.take_action is take


def test_failed_diagnostic_write_restores_target_and_surfaces(probe, monkeypatch, tmp_path):
    module, env, args = probe
    monkeypatch.setenv("PROBE_INSTRUCTION", "Use the other object.")
    monkeypatch.setenv("PROBE_TARGET_ROLE", "other")
    monkeypatch.setenv("PROBE_LOG", str(tmp_path))  # A directory cannot be a JSONL file.
    with pytest.raises(OSError):
        module.eval_policy(args["task_name"], env, args, [], 0, test_num=1)
    assert env.TARGET == "target"


def test_development_search_resets_the_attempt_limit_per_episode(probe, monkeypatch):
    module, env, args = probe
    monkeypatch.setenv("ROBOTWIN_FROZEN_SEEDS", "0")
    monkeypatch.setenv("ROBOTWIN_MAX_EXPERT_SEED_ATTEMPTS", "2")
    monkeypatch.setenv("PROBE_INSTRUCTION", "custom")
    attempts = []

    def expert(env, args, index, seed, *, frozen):
        assert not frozen
        attempts.append((index, seed))
        return {} if seed % 2 else None

    monkeypatch.setattr(module, "_expert_episode", expert)
    assert module.eval_policy(args["task_name"], env, args, [], 0, test_num=2) == (4, 0)
    assert attempts == [(0, 0), (0, 1), (1, 2), (1, 3)]
    monkeypatch.setenv("ROBOTWIN_MAX_EXPERT_SEED_ATTEMPTS", "1")
    with pytest.raises(RuntimeError, match="unscored"):
        module.eval_policy(args["task_name"], env, args, [], 0, test_num=1)


def test_normal_evaluator_ignores_probe_environment(probe, monkeypatch):
    module, env, args = probe
    monkeypatch.setenv("PROBE_INSTRUCTION", "wrong")
    monkeypatch.setenv("PROBE_SEED_OFFSET", "42")
    env.plan_success = False
    env.play_once = lambda: {"info": {"{A}": "can", "{a}": "left"}}
    seen = []
    # Frozen prompts still come from the requested row even if its plan fails on replay.
    module.eval_policy.func(args["task_name"], env, args, seen, 0, test_num=1, instruction_type="unseen")
    assert len(seen) == 1 and "the can " in seen[0][1]


def test_failed_episode_closes_environment_and_discards_video(probe, monkeypatch, tmp_path):
    module, env, args = probe
    monkeypatch.setenv("PROBE_INSTRUCTION", "test")
    closed = []
    clip = tmp_path / ".partial.mp4"
    clip.write_bytes(b"partial")
    env.eval_video_path = tmp_path
    env._del_eval_video_ffmpeg = lambda: closed.append("encoder")
    env.close_env = lambda **kw: closed.append("environment")
    monkeypatch.setattr(module, "_start_recording", lambda *a: [(clip, "failed.mp4")])

    def fail(*args):
        raise RuntimeError("policy failed")

    monkeypatch.setattr(sys.modules["test_policy"], "eval", fail)
    with pytest.raises(RuntimeError, match="policy failed"):
        module.eval_policy(args["task_name"], env, args, [], 0, test_num=1)
    assert closed == ["encoder", "environment"]
    assert not list(tmp_path.rglob("*.mp4"))
    assert env.test_num == env.suc == 0
