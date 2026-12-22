"""Optional per-episode observations for the diagnostic entry point.

PROBE_INSTRUCTION may be empty. PROBE_SEED_OFFSET selects a frozen prefix offset.
PROBE_SWAP exchanges two poses and PROBE_TARGET_ROLE chooses the scored actor.
PROBE_ROLES maps roles to attributes of a handwritten task. PROBE_GRIP enables
contact tracking. PROBE_FIRST_CHUNK collects whole decisions until at least N
commands have run. PROBE_LOG receives JSONL with the optional PROBE_CONDITION,
PROBE_EXP and PROBE_CFG_W labels.
"""
from contextlib import ExitStack, contextmanager
import json
import os

import numpy as np

from .grip_tracker import GripTracker


def seed_offset():
    return int(os.environ.get("PROBE_SEED_OFFSET", "0"))


def forced_instruction(env):
    text = os.environ.get("PROBE_INSTRUCTION")
    if text is not None and getattr(env, "STAGED_INSTRUCTION", False):
        raise ValueError("PROBE_INSTRUCTION conflicts with staged instructions")
    return text


def _swap(env, pair):
    a, b = (env._actors[name.strip()] for name in pair.split(","))
    first, second = a.get_pose(), b.get_pose()
    a.actor.set_pose(second)
    b.actor.set_pose(first)
    env._reset_tracking()


class Displacement:
    """Track handwritten scenes after every action, including actions within one decision."""

    def __init__(self, actors):
        self.actors = actors
        self.start = {role: np.array(actor.get_pose().p, dtype=float) for role, actor in actors.items()}
        self.maxdisp = dict.fromkeys(actors, 0.)
        self.rise = dict.fromkeys(actors, 0.)
        self.first = self.step = None

    def sample(self, step):
        for role, actor in self.actors.items():
            delta = actor.get_pose().p - self.start[role]
            self.maxdisp[role] = max(self.maxdisp[role], float(np.linalg.norm(delta)))
            self.rise[role] = max(self.rise[role], float(delta[2]))
        if self.first is None:
            role = max(self.maxdisp, key=self.maxdisp.get)
            if self.maxdisp[role] > 0.05:
                self.first, self.step = role, step


class Episode:
    def __init__(self, env):
        self.env = env
        self.motion = None
        actors = getattr(env, "_actors", None)
        mapping = os.environ.get("PROBE_ROLES")
        if mapping or not actors:
            actors = ({r: getattr(env, attr) for r, attr in json.loads(mapping).items()}
                      if mapping else getattr(env, "objects", {}))
            if actors and isinstance(actors, dict):
                self.motion = Displacement(actors)
        self.grip = GripTracker(env, actors) if os.environ.get("PROBE_GRIP") else None
        self.chunk = None
        if os.environ.get("PROBE_FIRST_CHUNK"):
            minimum = int(os.environ["PROBE_FIRST_CHUNK"])
            if minimum < 1:
                raise ValueError("PROBE_FIRST_CHUNK must be positive")
            self.chunk = dict(commands=[], joints=[], action_type=None, min=minimum)

    def take_action(self, action, action_type="qpos"):
        before = self.env.take_action_cnt
        result = self.original_action(action, action_type)
        if self.env.take_action_cnt <= before:
            return result
        if self.motion:
            self.motion.sample(self.env.take_action_cnt)
        if self.grip:
            self.grip.sample()
        if self.chunk:
            from envs._robot_state import measured_joint_vector

            self.chunk["commands"].append(np.asarray(action, dtype=float).tolist())
            self.chunk["joints"].append(list(map(float, measured_joint_vector(self.env.robot))))
            self.chunk["action_type"] = action_type
        return result

    def complete(self):
        return self.chunk is not None and len(self.chunk["commands"]) >= self.chunk["min"]

    def movement(self):
        if self.motion:
            m = self.motion
            return dict(maxdisp=m.maxdisp, rise=m.rise, first_moved=m.first, first_moved_step=m.step)
        # Generated scenes already track every physical step, which is more precise.
        start = getattr(self.env, "_p0", {})
        maxima = getattr(self.env, "_maxz", {})
        return dict(maxdisp={k: float(v) for k, v in getattr(self.env, "_maxdisp", {}).items()},
                    rise={k: float(z - start[k][2]) for k, z in maxima.items() if k in start},
                    first_moved=getattr(self.env, "_first_moved", None), first_moved_step=None)

    def _add_grip(self, row):
        row["grip"] = self.grip.summary()
        objects = row["grip"]["objects"]
        roles = getattr(self.env, "_distractor_roles", None)
        if callable(roles):
            row["distractor_roles"] = sorted(roles())
        elif "target" in objects:
            row["target_role"] = row["target_role"] or "target"
            row["distractor_roles"] = sorted(set(objects) - {row["target_role"]})
        else:
            row["distractor_roles"] = None

    def write(self, args, model, index, key, instruction, success, wall):
        path = os.environ.get("PROBE_LOG")
        if not path:
            return
        row = dict(task=args["task_name"], policy=args["policy_name"], ckpt=args["ckpt_setting"],
                   episode=index, seed=key, condition=os.environ.get("PROBE_CONDITION", ""),
                   target_role=getattr(self.env, "TARGET", None), instruction=instruction,
                   success=bool(success), steps=int(self.env.take_action_cnt),
                   step_lim=int(self.env.step_lim), wall=wall, **self.movement())
        if os.environ.get("PROBE_EXP"):
            row["exp"] = os.environ["PROBE_EXP"]
        if os.environ.get("PROBE_CFG_W"):
            row["w"] = float(os.environ["PROBE_CFG_W"])
        if getattr(model, "relay", None) is not None:
            row["relay"] = model.relay
        if self.chunk:
            row["first_chunk"] = self.chunk
        if self.grip:
            self._add_grip(row)
        with open(path, "a", encoding="utf-8") as stream:
            print(json.dumps(row), file=stream)


@contextmanager
def observe(env):
    """Limit role overrides and the action wrapper to this policy episode."""
    if os.environ.get("PROBE_SWAP"):
        _swap(env, os.environ["PROBE_SWAP"])
    with ExitStack() as restore:
        role = os.environ.get("PROBE_TARGET_ROLE")
        if role:
            if role not in getattr(env, "_actors", {}):
                raise ValueError(f"PROBE_TARGET_ROLE {role!r} not in scene roles")
            restore.callback(setattr, env, "TARGET", env.TARGET)
            env.TARGET = role
        episode = Episode(env)
        if episode.motion or episode.grip or episode.chunk:
            episode.original_action = env.take_action
            restore.callback(setattr, env, "take_action", env.take_action)
            env.take_action = episode.take_action
        yield episode
