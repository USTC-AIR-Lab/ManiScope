from ._base_task import Base_Task
from ._robot_state import press_side, valid_press
from .utils import *


class click_bell(Base_Task):

    def setup_demo(self, **kwags):
        super()._init_task_env_(**kwags)

    def load_actors(self):
        rand_pos = rand_pose(
            xlim=[-0.25, 0.25],
            ylim=[-0.2, 0.0],
            qpos=[0.5, 0.5, 0.5, 0.5],
        )
        while abs(rand_pos.p[0]) < 0.05:
            rand_pos = rand_pose(
                xlim=[-0.25, 0.25],
                ylim=[-0.2, 0.0],
                qpos=[0.5, 0.5, 0.5, 0.5],
            )

        self.bell_id = np.random.choice([0, 1], 1)[0]
        self.bell = create_actor(
            scene=self,
            pose=rand_pos,
            modelname="050_bell",
            convex=True,
            model_id=self.bell_id,
            is_static=True,
        )

        self.add_prohibit_area(self.bell, padding=0.07)

    def play_once(self):
        # Choose the arm to use: right arm if the bell is on the right side (positive x), left otherwise
        arm_tag = ArmTag(press_side(self.bell))

        # Move the gripper above the top center of the bell and close the gripper to simulate a click
        # Note: grasp_actor here is not used to grasp the bell, but to simulate a touch/click action
        # You must use the same pre_grasp_dis and grasp_dis values as in the click_bell task
        self.move(self.grasp_actor(
            self.bell,
            arm_tag=arm_tag,
            pre_grasp_dis=0.1,
            grasp_dis=0.1,
            contact_point_id=0,  # Targeting the bell's top center
        ))

        self.press_and_retreat(arm_tag, 0.045)

        self.info["info"] = {"{A}": f"050_bell/base{self.bell_id}", "{a}": str(arm_tag)}
        return self.info

    def check_success(self):
        if not self.stage_success_tag:
            self.stage_success_tag = valid_press(self, self.bell)
        return self.stage_success_tag
