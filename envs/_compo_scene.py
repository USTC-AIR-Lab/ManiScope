"""Declarative evaluation-scene engine. SPEC defines actor roles and geometry; GOAL defines physical predicates and expert actions. Success combines target-selection guards, the physical goal, and reference stability. Moved targets must exceed the configured displacement threshold and distractor motion; press/beat goals use their contact-location conditions. Sequence stages advance monotonically. Lifting, placement, containment, relations, tool use and articulated states have task-specific predicates. Tools are neither distractors nor fixed references. See each predicate implementation for exact thresholds and exceptions."""
from ._base_task import Base_Task
from ._placement_judge import both_handles_held, grasped_clearance, supported_placement, touches, world_bounds
from ._robot_state import grippers_open, press_side, valid_press
from .utils import *
from .utils.create_actor import UnStableError
import json
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
import numpy as np
import sapien


@lru_cache(maxsize=256)
def _model_radius(model, mid):
    """Use the longest extent for overlap checks, including objects lying flat."""
    path = Path("assets/objects") / model / f"model_data{int(mid)}.json"
    if not path.is_file():
        return 0.06
    data = json.loads(path.read_text(encoding="utf-8"))
    if not data.get("extents") or not data.get("scale"):
        return 0.06
    extents = np.asarray(data["extents"], dtype=float) * np.asarray(data["scale"], dtype=float)
    return float(np.max(np.abs(extents))) / 2.0


class CompoScene(Base_Task):
    SPEC = []
    TARGET = "target"

    # Subclasses must declare their goal predicate explicitly; moved remains a supported option.
    GOAL = {"type": "moved"}
    MIRROR = False             # Optional 50% left/right mirroring prevents fixed-side shortcuts. Disable it where spatial or ordinal wording would change its answer.

    EXCLUSIVE = True           # Require target displacement to exceed distractor displacement. Infer distractors from roles other than targets and GOAL references unless explicitly overridden.
    MOVED_EPS = 0.05
    DISTRACTORS = None

    A_DESC = None
    NOUN = {"021_cup": "cup", "039_mug": "mug", "002_bowl": "bowl", "071_can": "can",
            "070_paymentsign": "payment sign",
            "001_bottle": "bottle", "035_apple": "apple", "043_book": "book", "057_toycar": "toy car",
            "058_markpen": "marker", "110_basket": "basket", "024_scanner": "barcode scanner", "081_playingcards": "card",
            "050_bell": "bell", "003_plate": "plate", "019_coaster": "coaster", "059_pencup": "pen holder",
            "011_dustbin": "trash", "040_rack": "rack", "088_wineglass": "wine glass", "092_notebook": "notebook",
            "080_pillbottle": "pill bottle", "112_tea-box": "tea box", "107_soap": "soap", "047_mouse": "mouse",
            "048_stapler": "stapler", "072_electronicscale": "scale", "074_displaystand": "display stand",
            "062_plasticbox": "plastic box", "066_vinegar": "vinegar bottle", "052_dumbbell": "dumbbell",
            "102_roller": "roller", "018_microphone": "microphone", "015_laptop": "laptop", "041_shoe": "shoe",
            "007_shoe-box": "shoe box", "060_kitchenpot": "pot", "067_steamer": "steamer", "008_tray": "tray",
            "105_sauce-can": "sauce can", "075_bread": "bread", "076_breadbasket": "bread basket",
            "106_skillet": "skillet", "077_phone": "phone", "078_phonestand": "phone stand", "099_fan": "fan",
            "056_switch": "switch", "100_seal": "seal", "046_alarm-clock": "alarm clock", "020_hammer": "hammer",
            "084_woodenmallet": "wooden mallet", "073_rubikscube": "cube", "063_tabletrashbin": "desk bin",
            "022_cup-with-liquid": "cup of water", "036_cabinet": "cabinet", "044_microwave": "microwave"}

    # Descriptions.
    def _desc_of(self, role):
        for s in self.SPEC:
            if s["role"] == role:
                if s.get("desc"):
                    return s["desc"]
                if s["kind"] == "box":
                    return "block"
                return self.NOUN.get(s["model"], "object")
        return "object"

    def _target_desc(self):
        return self.A_DESC or self._desc_of(self.TARGET)

    # Actor placement: lying bottle/can orientation depends on side (left and right use opposite quaternion signs).
    def setup_demo(self, **kwags):
        super()._init_task_env_(**kwags)
        # Base_Task runs a further 2,500 physics steps after load_actors.
        # Motion during that stability check is never an action by the policy.
        self._reset_tracking()
        if not self._valid_start():
            raise UnStableError("The goal became satisfied during settling")

    def _mx(self, region):
        if not getattr(self, "_flip", False):
            return region
        x = region[0]
        return [[-x[1], -x[0]], region[1]]

    def _my_radius(self, s, mid=None):
        if s["kind"] == "box":
            hs = s.get("half_size")
            if hs:
                return max(float(hs[0]), float(hs[1]))
            return float(s.get("half", 0.02))
        if s["kind"] == "urdf":
            return float(s.get("radius", 0.12))
        return _model_radius(s["model"], mid if mid is not None else s["ids"][0])

    def _overlaps(self, xy, r):
        """Check the sampled radius against placed footprints with a 1 cm margin."""
        for (oxy, orad) in getattr(self, "_placed", []):
            if float(np.hypot(xy[0] - oxy[0], xy[1] - oxy[1])) < (r + orad * 0.8 + 0.01):
                return True
        return False

    def _place(self, s):
        qpos = s.get("qpos", [1, 0, 0, 0])

        if s.get("qpos_lr") and "rel" not in s:
            reg = self._mx(s.get("region", [[-0.2, 0.2], [-0.15, -0.05]]))
            qpos = s["qpos_lr"][1 if (reg[0][0] + reg[0][1]) / 2.0 > 0 else 0]
        if "rel" in s:
            base = self._actors[s["rel"]].get_pose().p
            dx, dy, dz = s.get("offset", [0, 0, 0])
            pose = sapien.Pose(base + [-dx if self._flip else dx, dy, dz], qpos)
        else:
            region = self._mx(s.get("region", [[-0.22, 0.22], [-0.15, -0.02]]))
            # Resample to avoid overlap with actors already placed.
            # Relax footprint separation progressively to 0.75, 0.5, and 0.35 when full separation cannot fit the reachable workspace.
            rad = self._my_radius(s)
            pose = cand = None
            for shrink in (1.0, 0.75, 0.5, 0.35):
                for _ in range(s.get("place_tries", 40)):
                    cand = rand_pose(xlim=region[0], ylim=region[1], zlim=s.get("zlim", [0.79]),
                                     qpos=qpos, rotate_rand=s.get("rot", True),
                                     rotate_lim=s.get("rotlim", [0, 0, 0.4]))
                    if not self._overlaps((float(cand.p[0]), float(cand.p[1])), rad * shrink):
                        pose = cand
                        break
                if pose is not None:
                    break
            if pose is None:
                # If all attempts fail, use the spawn-region center rather than a rejected candidate outside the intended workspace.
                cx = (region[0][0] + region[0][1]) / 2.0
                cy = (region[1][0] + region[1][1]) / 2.0
                pose = rand_pose(xlim=[cx, cx], ylim=[cy, cy], zlim=s.get("zlim", [0.79]),
                                 qpos=qpos, rotate_rand=False)
        if s["kind"] == "urdf":
            # Load articulated objects through URDF rather than model_data JSON.
            region = self._mx(s.get("region", [[-0.05, 0.05], [-0.1, 0.05]]))
            a = rand_create_sapien_urdf_obj(
                scene=self, modelname=s["model"], modelid=int(np.random.choice(s["ids"])),
                xlim=region[0], ylim=region[1], zlim=s.get("zlim", [0.741]),
                rotate_rand=s.get("rot", True), rotate_lim=s.get("rotlim", [0, 0, 0.4]),
                qpos=s.get("qpos", [0.7, 0, 0, 0.7]), fix_root_link=s.get("fix_root", True))
            if s.get("qpos_init") is not None:
                lim = a.get_qlimits()[0]
                a.set_qpos([lim[0] + (lim[1] - lim[0]) * float(s["qpos_init"])])
            a.set_mass(s.get("mass", 0.01))
            a.set_properties(1, 0)
            self._model_of[s["role"]] = s["model"]
            self._half_of[s["role"]] = s.get("half", 0.02)
            return a
        if s["kind"] == "box":
            h = s.get("half", 0.02)
            hs = s.get("half_size", [h, h, h])
            a = create_box(scene=self, pose=pose, half_size=hs, color=s.get("color", (0.5, 0.5, 0.5)),
                           name="box", is_static=s.get("static", False))
        else:
            mid = int(np.random.choice(s["ids"]))
            a = create_actor(scene=self, pose=pose, modelname=s["model"], convex=True,
                             model_id=mid, is_static=s.get("static", False))
            if s["model"] == "110_basket":
                a.config['_placement_asset'] = s["model"]
                a.config['_placement_model_id'] = mid
            a.set_mass(s.get("mass", 0.05))
        self._model_of[s["role"]] = s.get("model") if s["kind"] == "model" else "box"
        self._half_of[s["role"]] = s.get("half", 0.02)
        return a

    # Distractor displacement tolerance defaults to MOVED_EPS; scenes may override it. Incidental contact is not itself a selection error.
    WRONG_EPS = 0.05
    PLACEMENTS = ("on", "stack", "in", "rel", "between")

    NEAREST = None
    REPLACE_TRIES = 25
    SHUFFLE_SLOTS = None

    def _shuffle_regions(self):
        """Permute complete spawn regions while keeping semantic roles fixed."""
        roles = self.SHUFFLE_SLOTS
        if not roles:
            return
        slots = {s["role"]: s for s in self.SPEC if "region" in s}
        if len(set(roles)) != len(roles) or len(roles) < 2 or not set(roles) <= slots.keys():
            raise ValueError(f"Invalid SHUFFLE_SLOTS for {type(self).__name__}: {roles}")
        regions = [slots[r]["region"] for r in roles]
        for role, index in zip(roles, np.random.permutation(len(roles))):
            slots[role]["region"] = regions[index]

    def _resample(self, spec):
        """Move an existing actor, then let it settle before checking its position."""
        xlim, ylim = self._mx(spec["region"])
        pose = rand_pose(xlim=xlim, ylim=ylim, zlim=spec.get("zlim", [0.79]),
                         qpos=spec.get("qpos", [1, 0, 0, 0]),
                         rotate_rand=spec.get("rot", True),
                         rotate_lim=spec.get("rotlim", [0, 0, 0.4]))
        self._actors[spec["role"]].actor.set_pose(pose)
        self.delay(1)

    def _enforce_nearest(self):
        rule = self.NEAREST
        if not rule:
            return
        target = rule.get("who", self.TARGET)
        ratio = rule.get("ratio", 1.6)
        specs = {s["role"]: s for s in self.SPEC}
        for rival in rule["rivals"]:
            for attempt in range(self.REPLACE_TRIES + 1):
                origin = self._p(rule["ref"])[:2]
                distance = np.linalg.norm(self._p(target)[:2] - origin)
                if np.linalg.norm(self._p(rival)[:2] - origin) > ratio * distance:
                    break
                if attempt == self.REPLACE_TRIES:
                    raise UnStableError(f"Ambiguous nearest object: {target} and {rival}")
                self._resample(specs[rival])

    def _reset_tracking(self):
        """Measure motion from the final settled layout, including any resampled rivals."""
        self._p0 = {role: self._p(role).copy() for role in self._actors}
        self._maxdisp = dict.fromkeys(self._actors, 0.0)
        self._maxz = {role: float(p[2]) for role, p in self._p0.items()}
        self._bottom0 = {role: float(world_bounds(a)[0][2]) for role, a in self._actors.items()}
        self._first_moved = None
        self._min_contact_d = 1e9
        self._contact_thr = None
        self.stage = 0
        self._pressed_roles = set()
        self._held_lift = False
        self.arm_tag = ArmTag("right" if self._p0[self.TARGET][0] > 0 else "left")

    def _valid_start(self):
        minimum = self.GOAL.get("min_start")
        if minimum:
            delta = self._p(self.TARGET) - self._p(self.GOAL["ref"])
            if np.linalg.norm(delta[:2]) < minimum:
                return False
        return not self._goal_ok(self.GOAL)

    def load_actors(self):
        self._load_actors_once()
        target = next(s for s in self.SPEC if s["role"] == self.TARGET)
        for attempt in range(self.REPLACE_TRIES + 1):
            self._enforce_nearest()
            self._reset_tracking()
            if self._valid_start():
                return
            if "rel" in target or attempt == self.REPLACE_TRIES:
                raise UnStableError("Unable to sample an initially unsatisfied goal")
            self._resample(target)

    def _load_actors_once(self):
        self.SPEC = deepcopy(type(self).SPEC)
        self._flip = bool(self.MIRROR and np.random.rand() < 0.5)
        self._shuffle_regions()
        self._actors, self._model_of, self._half_of = {}, {}, {}
        self._placed = []          # Already placed (xy, radius) footprints for overlap checks.
        for s in self.SPEC:
            a = self._place(s)
            self._actors[s["role"]] = a
            xy = a.get_pose().p[:2]
            self._placed.append((tuple(xy), self._my_radius(s)))
            if not s.get("static", False):
                self.add_prohibit_area(a, padding=s.get("pad", 0.08))
        self.delay(2)

    # Compose expert actions from GOAL so expert feasibility and final success refer to the same physical requirement.
    def _ref_pose(self, role, fp=None):
        """Use a reference functional point when available, otherwise its pose."""
        a = self._actors[role]
        point = a.get_functional_point(fp) if fp is not None else None
        return np.asarray(a.get_pose().p if point is None else point[:3], dtype=float)

    def _place_target(self, g):
        """Convert GOAL to a seven-component placement pose; return None for non-placement actions."""
        t = g.get("type", "moved")
        if t in ("moved", "lift", "press", "seq", "qpos"):
            return None
        if t in ("on", "stack"):
            q = self._ref_pose(g["ref"])
            # Expert placement height and final predicate offset are distinct quantities; place_actor computes object parking height.
            # Prefer place_dz, otherwise use the goal dz as the placement offset.
            dz = g.get("place_dz")
            if dz is None:
                dz = g.get("dz")
            if dz is None:
                dz = 0.05 if t == "stack" else 0.03
            # Default to a free placement orientation; stapler-specific alignment constraints need not be feasible for other objects.
            return [float(q[0]), float(q[1]), float(q[2] + dz)] + g.get("quat", [1, 0, 0, 0])
        if t == "in":
            q = self._ref_pose(g["ref"], fp=g.get("fp", 0))
            return [float(q[0]), float(q[1]), float(q[2] + g.get("dz", 0.04))] + g.get("quat", [1, 0, 0, 0])
        half = self._half_of.get(g.get("who", self.TARGET), 0.02)
        if t == "rel":
            q = self._ref_pose(g["ref"])
            lo, hi = g.get("gap", [0.04, 0.30])
            d = g.get("dir", "left")
            off = g.get("place_gap", (lo + min(hi, lo + 0.10)) / 2.0)
            dx = {"left": -off, "right": off}.get(d, 0.0)
            dy = {"behind": off, "front": -off}.get(d, 0.0)
            # For upright goals, derive the standing orientation from the asset SPEC rather than a universal quaternion.
            # Retain the tested target pose; evaluate uprightness from the asset axis instead of inferring it from the placement quaternion alone.
            dq = [1, 0, 0, 0]
            return [float(q[0] + dx), float(q[1] + dy), float(q[2] + half + 0.005)] + g.get("quat", dq)
        if t == "between":
            a, b = [self._ref_pose(r) for r in g["refs"]]
            m = (a + b) / 2.0
            return [float(m[0]), float(m[1]), float(max(a[2], b[2]) + half + 0.005)] + g.get("quat", [1, 0, 0, 0])
        return None

    def _do_press(self, g):
        """Press at the contact point with the gripper, then retreat, following click_bell."""
        ref = g.get("ref", self.TARGET)
        arm = ArmTag(press_side(self._actors[ref]))
        self.move(self.grasp_actor(self._actors[ref], arm_tag=arm,
                                   pre_grasp_dis=g.get("pre", 0.1), grasp_dis=g.get("pre", 0.1),
                                   contact_point_id=g.get("cp", 0)))
        self.press_and_retreat(arm, g.get("push", 0.045))
        return arm

    def _do_stack(self, g, a, arm):
        """Stack by aligning actor functional point 0 to reference point 1, as in stack_blocks_two."""
        tp = self._actors[g["ref"]].get_functional_point(1)
        if tp is None:
            q = self._ref_pose(g["ref"])
            tp = [float(q[0]), float(q[1]), float(q[2] + g.get("dz", 0.05)), 0, 1, 0, 0]
            self.move(self.place_actor(a, target_pose=tp, arm_tag=arm, pre_dis=0.05, dis=0.0))
        else:
            self.move(self.place_actor(a, target_pose=tp, arm_tag=arm, functional_point_id=0,
                                       pre_dis=0.05, dis=0.0, pre_dis_axis="fp"))
        self.move(self.move_by_displacement(arm_tag=arm, z=0.07))

    def _insertion_position(self, goal):
        """Honor an explicit point (None means the origin), else use the nearest available slot."""
        if "fp" in goal:
            return np.asarray(self._place_target(goal)[:3], dtype=float)
        ref = goal["ref"]
        container = self._actors[ref]
        points = (container.get_functional_point(i) for i in (0, 1))
        choices = [np.asarray(p[:3], dtype=float) for p in points if p is not None]
        if len(choices) < 2:
            center = choices[0] if choices else self._p(ref)
            return center + [0, 0, goal.get("dz", 0.04)]
        source = self._p(goal.get("who", self.TARGET))[:2]
        return min(choices, key=lambda p: np.linalg.norm(p[:2] - source))

    def _do_in(self, g, a, arm):
        orientation = (-1, 0, 0, 0) if arm == "left" else (0.05, 0, 0, 0.99)
        place = np.array([*self._insertion_position(g), *orientation])
        self.move(self.place_actor(a, arm_tag=arm, target_pose=place.tolist(),
                                   dis=g.get("dis", 0.02), is_open=False))
        if not self.plan_success:
            # Fallback: raise above the container rim, descend, then release.
            self.plan_success = True
            place[0] += -0.15 if arm == "left" else 0.15
            place[2] += 0.15
            self.move(self.move_to_pose(arm_tag=arm, target_pose=place.tolist()))
            place[2] -= 0.05
            self.move(self.move_to_pose(arm_tag=arm, target_pose=place.tolist()))
        self.move(self.open_gripper(arm_tag=arm))
        self.move(self.move_by_displacement(arm_tag=arm, z=0.08))

    def _do_beat(self, g):
        """Execute the beat_block_hammer sequence. Align hammer point 0 with target point 1. The stationary target is checked by contact, not displacement."""
        who = g.get("who", self.TARGET)
        tool = self._actors[g.get("tool", "hammer")]
        blk = self._actors[who]
        arm = ArmTag("left" if self._p(who)[0] < 0 else "right")
        self.move(self.grasp_actor(tool, arm_tag=arm, pre_grasp_dis=0.12, grasp_dis=0.01))
        self.move(self.move_by_displacement(arm, z=0.07, move_axis="arm"))
        self.move(self.place_actor(tool, target_pose=blk.get_functional_point(1, "pose"),
                                   arm_tag=arm, functional_point_id=0,
                                   pre_dis=0.06, dis=0, is_open=False))
        return arm

    def _do_dual_lift(self, g):
        """Lift two objects concurrently, one per arm, using move(a, b)."""
        who, w2 = g.get("who", self.TARGET), g["who2"]
        a, b = self._actors[who], self._actors[w2]
        # Use the left arm for the left object and the right arm for the right object.
        if self._p(who)[0] > self._p(w2)[0]:
            a, b = b, a
        self.move(self.grasp_actor(a, arm_tag=ArmTag("left"), pre_grasp_dis=g.get("pre_grasp", 0.08)),
                  self.grasp_actor(b, arm_tag=ArmTag("right"), pre_grasp_dis=g.get("pre_grasp", 0.08)))
        self.move(self.move_by_displacement(arm_tag=ArmTag("left"), z=g.get("lift", 0.12)),
                  self.move_by_displacement(arm_tag=ArmTag("right"), z=g.get("lift", 0.12)))
        return ArmTag("left")

    def _do_dual_carry(self, g):
        """Lift one handled object with both arms, following lift_pot."""
        who = g.get("who", self.TARGET)
        a = self._actors[who]
        l, r = ArmTag("left"), ArmTag("right")
        self.move(self.close_gripper(l, pos=0.5), self.close_gripper(r, pos=0.5))
        self.move(self.grasp_actor(a, l, pre_grasp_dis=g.get("pre_grasp", 0.035), contact_point_id=0),
                  self.grasp_actor(a, r, pre_grasp_dis=g.get("pre_grasp", 0.035), contact_point_id=1))
        dz = g.get("lift", 0.12)
        self.move(self.move_by_displacement(l, z=dz), self.move_by_displacement(r, z=dz),
                  on_step=self._track)
        return l

    def _do_dual_carry_to(self, g):
        """Carry the pot with both hands, then lower it close to the pad for release."""
        self._do_dual_carry(g)
        l, r = ArmTag("left"), ArmTag("right")
        who = g.get("who", self.TARGET)
        self._track()
        if not self._held_lift:
            return l

        # Two shorter moves keep both handles within the planner's reach.
        dx, dy = (self._p(g["ref"]) - self._p(who))[:2] / 2
        for _ in range(2):
            self.move(self.move_by_displacement(l, x=dx, y=dy),
                      self.move_by_displacement(r, x=dx, y=dy))

        bottom = world_bounds(self._actors[who])[0][2]
        pad_top = world_bounds(self._actors[g["ref"]])[1][2]
        dz = pad_top + 0.015 - bottom
        if dz < 0:
            self.move(self.move_by_displacement(l, z=dz), self.move_by_displacement(r, z=dz))
        self.move(self.open_gripper(l), self.open_gripper(r))
        return l

    def _do_goal(self, g):
        """Execute expert actions for one GOAL and return the selected arm tag."""
        t = g.get("type", "moved")
        if t == "press":
            return self._do_press(g)
        if t == "dual_lift":
            return self._do_dual_lift(g)
        if t == "dual_carry":
            return self._do_dual_carry(g)
        if t == "beat":
            return self._do_beat(g)
        if t == "dual_carry_to":
            return self._do_dual_carry_to(g)
        who = g.get("who", self.TARGET)
        a = self._actors[who]
        if t in ("lift", "moved"):
            g = {"lift": 0.15, **g}
        tp = self._place_target(g)
        # Choose the arm by destination, which is the tighter constraint. Source and destination must remain in a compatible half-workspace.
        anchor = tp[0] if tp is not None else self._p(who)[0]
        arm = ArmTag("right" if anchor > 0 else "left")
        self.move(self.grasp_actor(a, arm_tag=arm, pre_grasp_dis=g.get("pre_grasp", 0.1)))
        self.move(self.move_by_displacement(arm_tag=arm, z=g.get("lift", 0.10), move_axis="arm"))
        if t == "stack":
            self._do_stack(g, a, arm)
            return arm
        if t == "in":
            self._do_in(g, a, arm)
            return arm
        if tp is not None:
            tp = self._place_target(g)   # Recompute the destination if grasping displaced the reference.
            constraint = "auto" if g.get("upright") else g.get("constrain") or "free"
            self.move(self.place_actor(a, target_pose=tp, arm_tag=arm,
                                       pre_dis=g.get("pre_dis", 0.1), dis=g.get("dis", 0.0),
                                       constrain=constraint))
            self.move(self.move_by_displacement(arm_tag=arm, z=0.06, move_axis="arm"))
        return arm

    def play_once(self):
        goal = self.GOAL
        if goal.get("type") == "seq":
            arms = []
            for g in goal["stages"]:
                arms.append(self._do_goal(g))
                # Observe placement after physical settling before the next stage.
                self.delay(1)
                # Latch each expert stage explicitly; runtime stage checks advance only one stage at a time and must preserve ordering.
                self.check_success()
            arm = arms[0] if arms else self.arm_tag
        else:
            arm = self._do_goal(goal)
        self.arm_tag = arm
        # If recovery reaches the actual goal, restore plan_success so successful recovered expert trajectories are not rejected solely by a prior planning failure.
        if not self.plan_success and self.check_success():
            self.plan_success = True
        self.info["info"] = {"{A}": self._target_desc(), "{a}": str(arm)}
        return self.info

    # Predicate helpers: permit small incidental reference motion, but not moving the container to the target.
    def _p(self, role):
        return np.asarray(self._actors[role].get_pose().p, dtype=float)

    def _tools_of(self, g):
        """Return tool roles used by GOAL. Tools are excluded from both distractor selection guards and fixed-reference constraints because they must move."""
        out = set()
        if not isinstance(g, dict):
            return out
        if g.get("tool"):
            out.add(g["tool"])
        for sub in (g.get("stages") or []):
            out |= self._tools_of(sub)
        return out

    def _is_upright(self, role, thr=0.75):
        """The positive long axis points from base to lid on the 071_can variants."""
        actor = self._actors[role]
        cfg = actor.config
        ext = np.asarray(cfg["extents"], dtype=float) * np.asarray(cfg.get("scale", 1), dtype=float)
        axis = int(np.argmax(ext))
        rotation = actor.get_pose().to_transformation_matrix()[:3, :3]
        return bool(rotation[2, axis] >= thr)

    def wants_contact_log(self):
        """Identify contact tasks so each episode records distance, including trajectories with no contact."""
        def has(g):
            if not isinstance(g, dict):
                return False
            if g.get("type") in ("press", "beat"):
                return True
            return any(has(x) for x in (g.get("stages") or []))
        return has(self.GOAL)

    def _refs_of(self, g):
        """Recursively collect GOAL roles excluded from distractors."""
        out = set()
        if not isinstance(g, dict):
            return out
        if g.get("ref"):
            out.add(g["ref"])
        for r in (g.get("refs") or []):
            out.add(r)
        for sub in (g.get("stages") or []):
            out |= self._refs_of(sub)
        return out

    REF_MOVE_EPS = 0.05

    def _refs_stayed_put(self):
        """Require reference/container displacement below the configured tolerance. Moving a container toward a displaced target must not satisfy a placement task."""
        for r in self._refs_of(self.GOAL):
            if r not in self._maxdisp:
                continue
            if self._maxdisp[r] > self.REF_MOVE_EPS:
                return False
        return True

    def _distractor_roles(self):
        if self.DISTRACTORS is not None:
            return list(self.DISTRACTORS)
        skip = {self.TARGET} | self._refs_of(self.GOAL) | self._tools_of(self.GOAL)
        return [k for k in self._actors if k not in skip]

    def _press_ok(self, goal, ref):
        """Latch one valid press, so moving the hand away does not undo it."""
        if ref in self._pressed_roles:
            return True
        actor = self._actors[ref]
        pressed = valid_press(self, actor, cp=goal.get("cp", 0),
                              eps=goal.get("eps", (0.03, 0.03)), epsz=goal.get("epsz", 0.03))
        if pressed and self._maxdisp[ref] < goal.get("max_move", 0.04):
            self._pressed_roles.add(ref)
        return ref in self._pressed_roles

    def _nearer_than_rivals(self, goal, who):
        """Require a margin when two copies of the reference model are present."""
        ref = goal["ref"]
        p = self._p(who)[:2]
        limit = np.linalg.norm(p - self._p(ref)[:2]) + goal.get("margin", 0.05)
        return all(np.linalg.norm(p - self._p(role)[:2]) > limit
                   for role, model in self._model_of.items()
                   if role not in (who, ref) and model == self._model_of[ref])

    def _on_support(self, goal, who):
        ref = goal["ref"]
        kind = goal["type"]
        dx, dy, dz = self._p(who) - self._p(ref)
        default = (0.03, 0.03, 0.02) if kind == "stack" else (0.035, 0.035, 0.03)
        eps = goal.get("eps", default)
        if abs(dx) >= eps[0] or abs(dy) >= eps[1]:
            return False
        height = goal.get("dz")
        if height is None and kind == "stack":
            height = 0.05
        height_ok = (0 <= dz <= goal.get("zmax", 0.12) if height is None
                     else abs(dz - height) < eps[2])
        return height_ok and supported_placement(self.scene, self._actors[who], self._actors[ref], kind)

    def _inside(self, goal, who):
        ref = goal["ref"]
        p, q = self._p(who), self._p(ref)
        return (np.linalg.norm(p[:2] - q[:2]) < goal.get("r", 0.07)
                and p[2] > q[2] + goal.get("zmin", 0.0)
                and np.linalg.norm(p - self._p0[who]) > goal.get("min_move", 0.05)
                and self._nearer_than_rivals(goal, who)
                and supported_placement(self.scene, self._actors[who], self._actors[ref], "in"))

    def _relative(self, goal, who):
        if goal.get("upright") and not self._is_upright(who, goal.get("up_cos", 0.75)):
            return False
        dx, dy, dz = self._p(who) - self._p(goal["ref"])
        direction = goal.get("dir", "left")
        gap = {"left": -dx, "right": dx, "behind": dy, "front": -dy}[direction]
        lateral = dy if direction in ("left", "right") else dx
        lo, hi = goal.get("gap", (0.04, 0.30))
        return (lo < gap < hi and abs(lateral) < goal.get("lat", 0.12)
                and abs(dz) < goal.get("dzmax", 0.10) and self._nearer_than_rivals(goal, who))

    def _between(self, goal, who):
        a, b = (self._p(role) for role in goal["refs"])
        offset = self._p(who) - (a + b) / 2
        return (np.linalg.norm(offset[:2]) < goal.get("lat", 0.09)
                and np.linalg.norm(a[:2] - b[:2]) > goal.get("min_span", 0.12)
                and abs(offset[2]) <= goal.get("dzmax", 0.12))

    def _carry_to(self, goal, who):
        if not self._held_lift:
            return False
        ref = goal["ref"]
        dx, dy, dz = self._p(who) - self._p(ref)
        ex, ey = goal.get("eps", (0.09, 0.09))
        return (abs(dx) < ex and abs(dy) < ey and dz > 0 and grippers_open(self.robot)
                and supported_placement(self.scene, self._actors[who], self._actors[ref], "on"))

    def _beat_ok(self, goal, who):
        tool = self._actors[goal.get("tool", "hammer")]
        block = self._actors[who]
        head = np.asarray(tool.get_functional_point(0, "pose").p, dtype=float)
        target = np.asarray(block.get_functional_point(1, "pose").p, dtype=float)
        dx, dy = np.abs(head[:2] - target[:2])
        ex, ey = goal.get("eps", (0.02, 0.02))
        if max(dx, dy) < getattr(self, "_min_contact_d", np.inf):
            self._min_contact_d = float(max(dx, dy))
            self._contact_thr = float(min(ex, ey))
        return dx < ex and dy < ey and touches(self.scene, tool, block)

    def _sequence_ok(self, stages):
        if self.stage < len(stages):
            return False
        # A later press may close a gripper. The preceding placement must still hold.
        last = {g.get("who", self.TARGET): g for g in stages if g["type"] not in ("press", "qpos")}
        return all(self._goal_ok(g, retained=True) for g in last.values() if g["type"] in self.PLACEMENTS)

    def _goal_ok(self, g, *, retained=False):
        """Evaluate a single physical goal. Invalid scene definitions must surface."""
        kind = g.get("type", "moved")
        who = g.get("who", self.TARGET)
        if kind in self.PLACEMENTS and not retained and not grippers_open(self.robot):
            return False
        if kind == "moved":
            return self._maxdisp[who] > g.get("eps", self.MOVED_EPS)
        if kind == "lift":
            return grasped_clearance(self, self._actors[who], self._bottom0[who], g.get("dz", 0.10))
        if kind in ("on", "stack"):
            return self._on_support(g, who)
        if kind == "in":
            return self._inside(g, who)
        if kind == "rel":
            return self._relative(g, who)
        if kind == "between":
            return self._between(g, who)
        if kind == "press":
            return self._press_ok(g, g.get("ref", who))
        if kind == "beat":
            return self._beat_ok(g, who)
        if kind == "dual_carry_to":
            return self._carry_to(g, who)
        if kind == "dual_carry":
            return self._maxz[who] - self._p0[who][2] > g.get("dz", 0.08)
        if kind == "dual_lift":
            return all(self._maxz[k] - self._p0[k][2] > g.get("dz", 0.06) for k in (who, g["who2"]))
        if kind == "qpos":
            actor = self._actors[g["ref"]]
            joint = g.get("joint", 0)
            lo, hi = actor.get_qlimits()[joint]
            return (actor.get_qpos()[joint] - lo) / max(1e-6, hi - lo) > g.get("thr", 0.7)
        if kind == "seq":
            return self._sequence_ok(g["stages"])
        raise ValueError(f"Unknown GOAL type: {kind!r}")

    # Success entry: latch the first role with substantive displacement; break same-frame ties by greatest displacement.
    def _track(self):
        for k, v in self._actors.items():
            p = np.asarray(v.get_pose().p, dtype=float)
            self._maxdisp[k] = max(self._maxdisp[k], float(np.linalg.norm(p - self._p0[k])))
            self._maxz[k] = max(self._maxz[k], float(p[2]))

        # Latch the two-handed lift while the pot is up. Placement needs open hands later.
        if self.GOAL["type"] == "dual_carry_to" and not self._held_lift:
            who = self.GOAL.get("who", self.TARGET)
            rise = self._p(who)[2] - self._p0[who][2]
            if rise > self.GOAL.get("dz", 0.06):
                self._held_lift = both_handles_held(self, self._actors[who])

        if getattr(self, "_first_moved", None) is None:
            movers = [k for k, d in self._maxdisp.items() if d > self.MOVED_EPS]
            if movers:
                self._first_moved = max(movers, key=lambda k: self._maxdisp[k])

    def stage_reward(self):
        """Advance sequence stages monotonically; stage n must occur after stage n-1."""
        if self.GOAL.get("type") != "seq":
            self.stage = 1 if self._goal_ok(self.GOAL) else 0
            return float(self.stage)
        stages = self.GOAL["stages"]
        if self.stage < len(stages) and self._goal_ok(stages[self.stage]):
            self.stage += 1
        return self.stage / float(len(stages))

    def _needs_move(self, g):
        """Return whether this GOAL requires target displacement; pressing does not."""
        t = g.get("type")
        if t == "seq":
            return any(self._needs_move(s) for s in g["stages"])
        return t not in ("press", "qpos", "beat")

    def _selected_right(self):
        """Evaluate target-selection guards."""
        if not self.EXCLUSIVE:
            return True
        others = [self._maxdisp[k] for k in self._distractor_roles()]
        omax = max(others) if others else 0.0
        if not self._needs_move(self.GOAL):
            # Press-only goals do not require target displacement; the press geometry identifies the target while distractor displacement stays bounded.
            return omax < self.MOVED_EPS
        # The first substantively displaced role must be the target. Use displacement order, not a ban on incidental distractor contact.
        fm = getattr(self, "_first_moved", None)
        if fm is not None and fm != self.TARGET and fm in self._distractor_roles():
            return False
        return self._maxdisp[self.TARGET] > self.MOVED_EPS and self._maxdisp[self.TARGET] > omax

    def check_success(self):
        self._track()
        if self.stage_reward() < 1 or not self._selected_right() or not self._refs_stayed_put():
            return False
        if self.GOAL.get("type") == "seq":
            return self._sequence_ok(self.GOAL["stages"])
        return True
