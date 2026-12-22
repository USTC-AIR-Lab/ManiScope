from ._base_task import Base_Task
from ._placement_judge import supported_placement, touches
from ._robot_state import grippers_open, stapler_pressed
from .utils import *
import sapien
import os

from description.utils.generate_episode_instructions import stage_instructions


class stapler_pad_press(Base_Task):
    """Place the stapler on the pad before pressing it."""

    # Oracle prompts are opt-in. "same" uses the second prompt from the start.
    STAGED_INSTRUCTION = os.environ.get("STAPLER_STAGED_INSTRUCTION", "0") == "1"
    STAGE1_TEMPLATE = os.environ.get("STAPLER_STAGE1_TEMPLATE", "move")
    INSTRUCTION_TYPE = os.environ.get("STAPLER_INSTRUCTION_TYPE", "unseen")
    INSTRUCTION_PIN = os.environ.get("STAPLER_INSTRUCTION_PIN", "0") == "1"

    def setup_demo(self, **kwags):
        self._instruction_seed = kwags.get("seed", 0)
        # Retain the source table bias and stapler spawn region. The stapler must be dynamic because stage 1 lifts it.
        super()._init_task_env_(**kwags)

    def load_actors(self):
        def sample_stapler():
            return rand_pose(
                xlim=[-0.25, 0.25],
                ylim=[-0.2, 0.0],
                qpos=[0.5, 0.5, 0.5, 0.5],
                rotate_rand=True,
                rotate_lim=[0, np.pi, 0],
            )

        rand_pos = sample_stapler()
        for _ in range(100):
            if abs(rand_pos.p[0]) >= 0.05:
                break
            rand_pos = sample_stapler()

        self.stapler_id = np.random.choice([0, 1, 2, 3, 4, 5, 6], 1)[0]

        self.stapler = create_actor(
            scene=self,
            pose=rand_pos,
            modelname="048_stapler",
            convex=True,
            model_id=self.stapler_id,
        )

        # Restrict the pad to the stapler side and the press-task region. Bound rejection sampling and fall back to the far end of the x interval.
        xlim = [0.05, 0.2] if rand_pos.p[0] > 0 else [-0.2, -0.05]

        def sample_pad():
            return rand_pose(xlim=xlim, ylim=[-0.1, 0.0], qpos=[1, 0, 0, 0], rotate_rand=False)

        target_rand_pose = sample_pad()

        for _ in range(200):
            d = np.sqrt((target_rand_pose.p[0] - rand_pos.p[0])**2 + (target_rand_pose.p[1] - rand_pos.p[1])**2)
            if d >= 0.1:
                break
            target_rand_pose = sample_pad()
        else:
            far_x = xlim[1] if abs(xlim[1] - rand_pos.p[0]) > abs(xlim[0] - rand_pos.p[0]) else xlim[0]
            target_rand_pose = sapien.Pose([far_x, -0.05, target_rand_pose.p[2]], [1, 0, 0, 0])

        colors = {
            "Red": (1, 0, 0),
            "Green": (0, 1, 0),
            "Blue": (0, 0, 1),
            "Yellow": (1, 1, 0),
            "Cyan": (0, 1, 1),
            "Magenta": (1, 0, 1),
            "Black": (0, 0, 0),
            "Gray": (0.5, 0.5, 0.5),
        }
        color_items = list(colors.items())
        self.color_name, self.color_value = color_items[np.random.choice(len(color_items))]

        self.pad = create_box(
            scene=self.scene,
            pose=target_rand_pose,
            half_size=[0.055, 0.03, 0.0005],
            color=self.color_value,
            name="box",
        )
        self.add_prohibit_area(self.stapler, padding=0.1)
        self.add_prohibit_area(self.pad, padding=0.15)

        self.pad_pose = self.pad.get_pose().p.tolist() + [0.707, 0, 0, 0.707]
        # Both stages use the same arm. Initialize placeholders during actor loading, not only play_once.
        self.arm_tag = ArmTag("right" if rand_pos.p[0] > 0 else "left")
        self.stage = 0

        self._stapler_asset = f"048_stapler/base{self.stapler_id}"
        self._stage_instructions = None

    # ------------------------------------------------------------------ #
    # Expert feasibility rollout.
    # ------------------------------------------------------------------ #
    def play_once(self):
        arm_tag = self.arm_tag

        # Stage 1: move_stapler_pad sequence, then retreat so press planning can start and placement can settle.
        self.move(self.grasp_actor(self.stapler, arm_tag=arm_tag, pre_grasp_dis=0.1))
        self.move(self.move_by_displacement(arm_tag, z=0.1, move_axis="arm"))
        self.move(
            self.place_actor(
                self.stapler,
                target_pose=self.pad_pose,
                arm_tag=arm_tag,
                pre_dis=0.1,
                dis=0.0,
                constrain="align",
            ))

        self.move(self.move_by_displacement(arm_tag, z=0.1))

        # Record a released, supported placement before closing the hand again.
        self.stage_reward()
        self.delay(4)
        self.stage_reward()

        # Stage 2: press the stapler. Placement uses the actual pad footprint; orientation is not a placement prerequisite here.
        self.move(
            self.grasp_actor(self.stapler, arm_tag=arm_tag, pre_grasp_dis=0.1, grasp_dis=0.1, contact_point_id=2))
        self.move(self.close_gripper(arm_tag=arm_tag))
        self.move(
            self.grasp_actor(self.stapler, arm_tag=arm_tag, pre_grasp_dis=0.02, grasp_dis=0.02, contact_point_id=2),
            on_step=self.check_success)

        self.info["info"] = {
            "{A}": self._stapler_asset,
            "{B}": self.color_name,
            "{a}": str(arm_tag),
        }
        return self.info

    # ------------------------------------------------------------------ #
    # Success predicates and staged instructions.
    # ------------------------------------------------------------------ #
    def _over_pad(self):
        delta = self.stapler.get_pose().p - self.pad.get_pose().p
        return bool(np.all(np.abs(delta) < [0.055, 0.035, 0.02]))

    def _on_pad(self):
        return (self._over_pad() and grippers_open(self.robot)
                and supported_placement(self.scene, self.stapler, self.pad, "on"))

    def _pressed(self):
        return stapler_pressed(self, self.stapler)

    def stage_reward(self):
        if self.stage == 0 and self._on_pad() and not self._pressed():
            self.stage = 1
        # A press can move the stapler briefly. It still has to touch the pad.
        elif (self.stage == 1 and self._over_pad() and self._pressed()
              and touches(self.scene, self.stapler, self.pad)):
            self.stage = 2
        return self.stage / 2.0

    def check_success(self):
        self.stage_reward()
        return self.stage >= 2

    def set_instruction(self, instruction=None):
        super().set_instruction(instruction=instruction)
        self._stage_instructions = None
        if not self.STAGED_INSTRUCTION:
            return
        fields = {"{A}": self._stapler_asset, "{a}": str(self.arm_tag)}
        first = ("move_stapler_pad", {**fields, "{B}": self.color_name})
        second = ("press_stapler", fields)
        if self.STAGE1_TEMPLATE == "same":
            first = second
        self._stage_instructions = stage_instructions(
            first, second, split=self.INSTRUCTION_TYPE, seed=self._instruction_seed, pin=self.INSTRUCTION_PIN
        )

    def get_instruction(self, instruction=None):
        if not self.STAGED_INSTRUCTION or not self._stage_instructions:
            return super().get_instruction(instruction=instruction)
        return self._stage_instructions[0 if self.stage < 1 else 1]
