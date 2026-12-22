"""Per-object gripper-state tracking: what kind of contact each object received (grasp / push / brush).

Closure is read from the physical finger position (envs/_robot_state.gripper_aperture, 1 = fully open,
0 = fully closed; an object held between the fingers stops them part-way) and counts when the aperture is
<= 0.9: a gripper that has closed part of the way on an object already shows the intent to grasp it.
Alternative sensors and thresholds are recorded alongside, see VARIANTS.

Sampled once after every environment action. For each tracked object, arm and variant:
  pinch     the object is in contact with at least two distinct gripper links of that arm, and that arm's gripper
            is closed according to the variant's sensor and threshold
A pinch run is a maximal sequence of consecutive samples with pinch on the same arm.

Class of an object over the episode, most severe first:
  grasp   some pinch run lasts >= MIN_RUN samples and (if the variant requires carry) the object moves >= CARRY_M
          within that run
  push    not grasp, and its maximum displacement from the initial pose is >= PUSH_M
  brush   not grasp or push, and some robot link touched it at some sample
  none    never touched and never displaced >= PUSH_M

`grasp` requires all of the conditions, so counting non-target grasps gives a lower bound on wrong selections:
a policy that closes on a non-target and drops it within MIN_RUN samples, or holds it with one finger against
the table, is classed as push or brush.
"""
import numpy as np

VERSION = 4
MIN_RUN = 3
CARRY_M = 0.02
PUSH_M = 0.05
PRIMARY = "ap0.9"
# name: (sensor, closed if value <= threshold, carry required)
VARIANTS = {
    "ap0.9": ("aperture", 0.9, True),
    "ap0.8": ("aperture", 0.8, True),
    "ap0.95": ("aperture", 0.95, True),
    "ap0.9_nocarry": ("aperture", 0.9, False),
    "cmd0.8": ("command", 0.8, True),     # commanded gripper value instead of finger position
}
SEVERITY = {"none": 0, "brush": 1, "push": 2, "grasp": 3}


class GripTracker:
    def __init__(self, env, actors):
        """actors: {role: actor wrapper with get_pose(), get_name() and .actor (the sapien entity)}"""
        self.env = env
        self.actors = dict(actors)
        robot = env.robot
        from envs._contacts import finger_ids

        # Two arms may reuse link names. Match both fingers and objects by entity ID.
        self.side_links = {side: finger_ids(robot, side) for side in ("left", "right")}
        self.robot_links = {link.entity.global_id for arm in (robot.left_entity, robot.right_entity)
                            for link in arm.get_links()}
        self.names = {role: a.get_name() for role, a in self.actors.items()}
        self.by_id = {getattr(a, "actor", a).global_id: role for role, a in self.actors.items()}
        if len(self.by_id) != len(self.actors):
            raise ValueError("tracked objects do not have distinct entities")
        self.p0 = {r: self._pos(r) for r in self.actors}
        self.n = 0
        self.state = {}
        for r in self.actors:
            self.state[r] = dict(maxdisp=0.0, maxrise=0.0, touched=False, first_touch=None,
                                 min_cmd_two_fingers=1.0, min_ap_two_fingers=1.0,
                                 v={k: dict(grasp=False, first_grasp=None, grasp_arm=None, pinch_samples=0,
                                            best_run_len=0, best_run_move=0.0,
                                            run={s: None for s in ("left", "right")}) for k in VARIANTS})

    def _pos(self, role):
        return np.asarray(self.actors[role].get_pose().p, dtype=float).copy()

    def _cmd(self, side):
        return float(getattr(self.env.robot, side + "_gripper_val"))

    def _touching_links(self):
        from envs._contacts import is_physical_contact

        touching = {role: set() for role in self.actors}
        for contact in self.env.scene.get_contacts():
            if not any(is_physical_contact(point) for point in contact.points):
                continue
            a, b = (body.entity.global_id for body in contact.bodies)
            for obj, link in ((a, b), (b, a)):
                role = self.by_id.get(obj)
                if role is not None and link in self.robot_links:
                    touching[role].add(link)
        return touching

    def _pinch(self, state, side, position, carry):
        """Continue this arm's pinch and record the first qualifying grasp."""
        state["pinch_samples"] += 1
        run = state["run"][side]
        if run is None:
            run = dict(start=self.n, p=position, length=0, move=0.)
            state["run"][side] = run
        run["length"] += 1
        run["move"] = max(run["move"], float(np.linalg.norm(position - run["p"])))
        state["best_run_len"] = max(state["best_run_len"], run["length"])
        state["best_run_move"] = max(state["best_run_move"], run["move"])
        if state["grasp"] or run["length"] < MIN_RUN or (carry and run["move"] < CARRY_M):
            return
        state.update(grasp=True, first_grasp=run["start"], grasp_arm=side)

    def _sample_hand(self, state, side, sensor, links, position):
        two_fingers = len(links & self.side_links[side]) >= 2
        if two_fingers:
            state["min_cmd_two_fingers"] = min(state["min_cmd_two_fingers"], sensor["command"])
            state["min_ap_two_fingers"] = min(state["min_ap_two_fingers"], sensor["aperture"])
        for key, variant in state["v"].items():
            kind, threshold, carry = VARIANTS[key]
            if two_fingers and sensor[kind] <= threshold:
                self._pinch(variant, side, position, carry)
            else:
                variant["run"][side] = None

    def sample(self):
        from envs._robot_state import gripper_aperture

        self.n += 1
        touching = self._touching_links()
        sensors = {side: dict(command=self._cmd(side), aperture=gripper_aperture(self.env.robot, side))
                   for side in self.side_links}
        for role, state in self.state.items():
            position = self._pos(role)
            delta = position - self.p0[role]
            state["maxdisp"] = max(state["maxdisp"], float(np.linalg.norm(delta)))
            state["maxrise"] = max(state["maxrise"], float(delta[2]))
            if touching[role] and not state["touched"]:
                state.update(touched=True, first_touch=self.n)
            for side, sensor in sensors.items():
                self._sample_hand(state, side, sensor, touching[role], position)

    def _cls(self, st, k):
        if st["v"][k]["grasp"]:
            return "grasp"
        if st["maxdisp"] >= PUSH_M:
            return "push"
        return "brush" if st["touched"] else "none"

    def summary(self):
        out = {}
        for role, st in self.state.items():
            v = st["v"][PRIMARY]
            out[role] = dict(cls=self._cls(st, PRIMARY), cls_by_variant={k: self._cls(st, k) for k in VARIANTS},
                             maxdisp=round(st["maxdisp"], 4), maxrise=round(st["maxrise"], 4),
                             first_touch=st["first_touch"], first_grasp=v["first_grasp"], grasp_arm=v["grasp_arm"],
                             pinch_samples=v["pinch_samples"], best_run_len=v["best_run_len"],
                             best_run_move=round(v["best_run_move"], 4),
                             min_cmd_two_fingers=round(st["min_cmd_two_fingers"], 3),
                             min_ap_two_fingers=round(st["min_ap_two_fingers"], 3))
        return dict(samples=self.n, objects=out, names=self.names,
                    params=dict(VERSION=VERSION, MIN_RUN=MIN_RUN, CARRY_M=CARRY_M, PUSH_M=PUSH_M, PRIMARY=PRIMARY,
                                VARIANTS={k: list(v) for k, v in VARIANTS.items()}))
