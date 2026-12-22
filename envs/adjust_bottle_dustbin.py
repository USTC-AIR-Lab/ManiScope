from ._base_task import Base_Task
from ._robot_state import grippers_open
from .utils import *
import sapien
import os

from description.utils.generate_episode_instructions import stage_instructions


class adjust_bottle_dustbin(Base_Task):
    """Stand the bottle upright before moving it to the bin."""

    RELEASE_AFTER_ADJUST = os.environ.get("COMBO_RELEASE_AFTER_ADJUST", "0") == "1"
    BOTTLE_MODEL = os.environ.get("COMBO_BOTTLE", "001_bottle")
    BOTTLE_ID = os.environ.get("COMBO_BOTTLE_ID", "13")  # "random" samples variants 13 and 16.
    DUSTBIN_PREFILL = int(os.environ.get("COMBO_DUSTBIN_PREFILL", "2"))

    # Oracle prompts are opt-in. "same" uses the second prompt from the start.
    STAGED_INSTRUCTION = os.environ.get("COMBO_STAGED_INSTRUCTION", "0") == "1"
    INSTRUCTION_TYPE = os.environ.get("COMBO_INSTRUCTION_TYPE", "unseen")
    INSTRUCTION_PIN = os.environ.get("COMBO_INSTRUCTION_PIN", "0") == "1"
    STAGE1_TEMPLATE = os.environ.get("COMBO_STAGE1_TEMPLATE", "adjust")
    STAGE2_TEMPLATE = os.environ.get("COMBO_STAGE2_TEMPLATE", "hold")
    _STAGE2_TASKS = {
        "hold": "_combo_stage_dustbin_hold",
        "throw": "_combo_stage_dustbin_throw",
        "grasp": "_combo_stage_dustbin",
    }

    # Optional scripted lowering of the hand before stage 2.
    STAGE2_BRIDGE = os.environ.get("COMBO_STAGE2_BRIDGE", "0") == "1"
    BRIDGE_Z = float(os.environ.get("COMBO_BRIDGE_Z", "0.93"))

    def setup_demo(self, **kwags):
        self._instruction_seed = kwags.get("seed", 0)
        # Shift the table in +x to leave clearance above the bin. Actor positions use world coordinates and do not shift with the table.

        super()._init_task_env_(table_xy_bias=[float(os.environ.get("COMBO_TABLE_BIAS", "0.38")), 0], **kwags)

    def load_actors(self):
        # Use the left-side lying pose from adjust_bottle; bin-prefill objects are background scenery.
        self.qpose_tag = 0
        self.model_id = (int(np.random.choice([13, 16]))
                         if self.BOTTLE_ID == "random" else int(self.BOTTLE_ID))
        self.bottle = rand_create_actor(
            self,
            xlim=[-0.12, -0.08],
            ylim=[-0.13, -0.08],
            zlim=[0.752],
            rotate_rand=True,
            qpos=[0.707, 0.0, 0.0, -0.707],
            modelname=self.BOTTLE_MODEL,
            convex=True,
            rotate_lim=(0, 0, 0.4),
            model_id=self.model_id,
        )
        self.delay(4)
        self.add_prohibit_area(self.bottle, padding=0.15)

        self.dustbin = create_actor(
            self.scene,
            pose=sapien.Pose([-0.45, 0, 0], [0.5, 0.5, 0.5, 0.5]),
            modelname="011_dustbin",
            convex=True,
            is_static=True,
        )
        self.delay(2)

        # Prefill bottles must be static to avoid failing scene stability checks. Their resting heights approximate disposed bottles; scaled length is 0.216 m and diameter 0.069 m.

        self.prefill_bottles = []
        for i in range(max(0, self.DUSTBIN_PREFILL)):
            b = create_actor(
                self.scene,
                pose=sapien.Pose([-0.45 + 0.05 * i, 0.07 - 0.14 * i, 0.22 + 0.05 * i],
                                 [0.707, 0.0, 0.707, 0.0]),   # Use a lying pose and the source task variant IDs.
                modelname="114_bottle",
                convex=True,
                model_id=i + 1,
                is_static=True,
            )
            self.prefill_bottles.append(b)

        # This upright-placement target affects play_once and expert feasibility, not the evaluated policy rollout. Changing it can change accepted seeds; the optional bridge separately addresses handover height.

        self.left_target_pose = [-0.22, 0.10, 0.95, 0, 1, 0, 0]
        # Release pose above the bin follows put_bottles_dustbin.left_end_action.
        self.dustbin_drop_action = [-0.35, -0.1, 0.93, 0.65, -0.25, 0.25, 0.65]
        self.stage = 0

        # Initialize staged-instruction placeholders in load_actors, which runs on every reset. Stage 1 uses {A} and optional {a}; stage 2 uses {A}{B}. Placeholder sets must match exactly.

        self._bottle_asset = f"{self.BOTTLE_MODEL}/base{self.model_id}"
        self._dustbin_asset = "011_dustbin/base0"
        self._stage_instructions = None
        self._bridged = False

    # ------------------------------------------------------------------ #
    # Expert feasibility rollout.
    # ------------------------------------------------------------------ #
    def play_once(self):
        arm_tag = ArmTag("left")

        self.move(self.grasp_actor(self.bottle, arm_tag=arm_tag, pre_grasp_dis=0.1))
        self.move(self.move_by_displacement(arm_tag=arm_tag, z=0.1, move_axis="arm"))
        self.move(
            self.place_actor(
                self.bottle,
                target_pose=self.left_target_pose,
                arm_tag=arm_tag,
                functional_point_id=0,
                pre_dis=0.0,
                is_open=False,
            ))

        # Expert mode does not poll check_success at every physics step.
        # Observe the completed first stage before starting the second.
        self.stage_reward()

        if self.RELEASE_AFTER_ADJUST:
            # Optional release, retreat, and regrasp before disposal.
            self.move(self.open_gripper(arm_tag))
            self.move(self.move_by_displacement(arm_tag=arm_tag, z=0.1))
            self.move(self.grasp_actor(self.bottle, arm_tag=arm_tag, pre_grasp_dis=0.1))
            self.move(self.move_by_displacement(arm_tag=arm_tag, z=0.1))

        # Stage 2 follows the left-arm put_bottles_dustbin sequence.
        self.move((arm_tag, [Action("left", "move", self.dustbin_drop_action)]))
        self.move(self.open_gripper(arm_tag))

        self.info["info"] = {
            "{A}": f"{self.BOTTLE_MODEL}/base{self.model_id}",
            "{B}": "011_dustbin/base0",
            "{a}": str(arm_tag),
        }
        return self.info

    # ------------------------------------------------------------------ #
    # Success predicates and staged instructions.
    # ------------------------------------------------------------------ #
    def _is_upright_on_left(self):
        """Check the left-side position requirement and upward alignment of the bottle long axis."""
        pose = self.bottle.get_functional_point(0)
        # Bottle asset geometry is elongated along its local neck axis.
        # Functional point 0 is near the grasp center, not the bottle cap.
        cfg = self.bottle.config
        axis = int(np.argmax(np.asarray(cfg["extents"]) * np.asarray(cfg.get("scale", 1))))
        rotation = self.bottle.get_pose().to_transformation_matrix()
        return bool(pose[0] < -0.15 and pose[2] > 0.9 and rotation[2, axis] > 0.85)

    def _is_in_dustbin(self):
        """Require release inside the source disposal volume."""
        target_pose = [-0.45, 0]
        eps = np.array([0.221, 0.325])
        p = self.bottle.get_pose().p
        return bool(np.all(np.abs(p[:2] - target_pose) < eps) and 0.2 < p[2] < 0.7
                    and grippers_open(self.robot))

    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    def set_instruction(self, instruction=None):
        super().set_instruction(instruction=instruction)
        self._stage_instructions = None
        if not self.STAGED_INSTRUCTION:
            return
        second = (self._STAGE2_TASKS[self.STAGE2_TEMPLATE],
                  {"{A}": self._bottle_asset, "{B}": self._dustbin_asset})
        first = ("adjust_bottle", {"{A}": self._bottle_asset, "{a}": "left"})
        if self.STAGE1_TEMPLATE == "same":
            first = second
        self._stage_instructions = stage_instructions(
            first, second, split=self.INSTRUCTION_TYPE, seed=self._instruction_seed, pin=self.INSTRUCTION_PIN
        )

    def maybe_bridge_to_stage2(self):
        """Optionally lower end-effector z once before stage-2 policy control, retaining xy and orientation. This is a scripted oracle intervention."""
        if not self.STAGE2_BRIDGE or self._bridged:
            return False
        self.stage_reward()
        if self.stage < 1:
            return False
        self._bridged = True
        try:
            pose = list(np.asarray(self.get_arm_pose(ArmTag("left")), dtype=float)[:7])
            if pose[2] <= self.BRIDGE_Z:
                return False
            pose[2] = self.BRIDGE_Z
            self.move((ArmTag("left"), [Action("left", "move", pose)]))
            return True
        except Exception as e:
            print(f"[adjust_bottle_dustbin] Stage-2 bridge failed; returning control unchanged: {e}")
            return False

    def get_instruction(self, instruction=None):
        if not self.STAGED_INSTRUCTION or not self._stage_instructions:
            return super().get_instruction(instruction=instruction)
        return self._stage_instructions[0 if self.stage < 1 else 1]

    def stage_reward(self):
        if self.stage >= 1 and self._is_in_dustbin():
            self.stage = 2
        elif self.stage < 1 and self._is_upright_on_left():
            self.stage = 1
        return self.stage / 2.0

    def check_success(self):
        self.stage_reward()
        return self.stage >= 2 and self._is_in_dustbin()
