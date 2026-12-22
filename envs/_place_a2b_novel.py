"""Shared placement mechanics for the two held-out left/right object tasks."""
import numpy as np

from ._base_task import Base_Task
from ._robot_state import grippers_open
from .utils import ArmTag, create_actor, rand_pose
from .utils.create_actor import UnStableError


# The order of both models and variants is part of the seeded scene layout.
VARIANTS = {
    "039_mug": [0, 1, 10, 11, 12, 2, 3, 4, 5, 6, 7, 8, 9],
    "021_cup": [0, 1, 2, 3, 4, 5],
    "002_bowl": [1, 2, 3, 4, 5, 6, 7],
}


def _pose(xlim):
    return rand_pose(xlim=xlim, ylim=[-0.2, 0.0], qpos=[0.5] * 4,
                     rotate_rand=True, rotate_lim=[0, 3.14, 0])


def _reference_pose(source, xlim):
    # At the middle of the y interval, no draw can have a 10 cm gap. Bound
    # retries so even this case returns control to the source sampler.
    for _ in range(1000):
        ref = _pose(xlim)
        if abs(ref.p[1] - source.p[1]) >= 0.1:
            return ref
    return None


def _sample_pair(direction):
    xlim = [0.10, 0.20] if direction < 0 else [-0.20, -0.10]
    for _ in range(100):
        source = _pose([-0.22, 0.22])
        ref = _reference_pose(source, xlim)
        if ref is None:
            continue
        # Preserve the original asymmetric source filter shared by both tasks.
        if np.linalg.norm(source.p[:2] - ref.p[:2]) > 0.19 or source.p[0] > ref.p[0]:
            return source, ref
    raise UnStableError("Unable to sample a separated object pair")


class PlaceA2BNovel(Base_Task):
    DIRECTION: int  # -1 for left, +1 for right

    def setup_demo(self, **kwargs):
        super()._init_task_env_(**kwargs)

    def _spawn(self, pose, exclude=None):
        models = list(VARIANTS)
        for _ in range(100):
            model = np.random.choice(models)
            if model != exclude:
                break
        else:
            raise UnStableError("Unable to sample distinct object categories")
        variant = np.random.choice(VARIANTS[model])
        actor = create_actor(scene=self, pose=pose, modelname=model, convex=True, model_id=variant)
        actor.set_mass(0.05)
        return actor, model, variant

    def load_actors(self):
        source, reference = _sample_pair(self.DIRECTION)
        self.object, self.selected_modelname_A, self.selected_model_id_A = self._spawn(source)
        self.target_object, self.selected_modelname_B, self.selected_model_id_B = self._spawn(
            reference, exclude=self.selected_modelname_A)
        self.add_prohibit_area(self.object, padding=0.05)
        self.add_prohibit_area(self.target_object, padding=0.1)
        self._reference_start = self.target_object.get_pose().p.copy()

    def play_once(self):
        arm = ArmTag("right" if self.object.get_pose().p[0] > 0 else "left")
        self.move(self.grasp_actor(self.object, arm_tag=arm, pre_grasp_dis=0.1))
        self.move(self.move_by_displacement(arm_tag=arm, z=0.1, move_axis="arm"))
        destination = self.target_object.get_pose().p.tolist()
        destination[0] += self.DIRECTION * 0.13
        self.move(self.place_actor(self.object, arm_tag=arm, target_pose=destination))
        self.info["info"] = {
            "{A}": f"{self.selected_modelname_A}/base{self.selected_model_id_A}",
            "{B}": f"{self.selected_modelname_B}/base{self.selected_model_id_B}",
            "{a}": str(arm),
        }
        return self.info

    def check_success(self):
        reference = self.target_object.get_pose().p
        dx, dy, dz = self.object.get_pose().p - reference
        return bool(0.08 < np.hypot(dx, dy) < 0.20 and self.DIRECTION * dx > 0
                    and abs(dy) < 0.09 and abs(dz) <= 0.10
                    and np.linalg.norm(reference - self._reference_start) <= 0.05
                    and grippers_open(self.robot))
