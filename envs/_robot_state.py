"""Physical joint sensors. RoboTwin's get_*_gripper_val returns a command."""
import math

import numpy as np

from ._contacts import finger_contacts


def _finger_apertures(robot, side):
    """Calibrate the driven joint and each mimic joint into the same [0, 1] range."""
    entity = getattr(robot, side + "_entity")
    joints = entity.get_active_joints()
    qpos = entity.get_qpos()
    closed, opened = map(float, getattr(robot, side + "_gripper_scale"))
    for joint, multiplier, offset in getattr(robot, side + "_gripper"):
        position = float(qpos[joints.index(joint)])
        if (not all(map(math.isfinite, (position, closed, opened, multiplier, offset)))
                or abs(opened - closed) < 1e-12 or abs(multiplier) < 1e-12):
            raise ValueError("Invalid physical gripper sensor or calibration")
        position = (position - offset) / multiplier
        yield max(0., min(1., (position - closed) / (opened - closed)))


def gripper_aperture(robot, side):
    """Preserve the primary joint reading used for observations."""
    return next(_finger_apertures(robot, side))


def grippers_open(robot):
    """Require both commands and all measured fingers to indicate release."""
    return bool(robot.is_left_gripper_open() and robot.is_right_gripper_open()
                and min(_finger_apertures(robot, "left")) > 0.8
                and min(_finger_apertures(robot, "right")) > 0.8)


def measured_joint_vector(robot):
    result = []
    for side in ('left', 'right'):
        result.extend(float(x) for x in getattr(robot, 'get_' + side + '_arm_real_jointState')()[:-1])
        result.append(gripper_aperture(robot, side))
    return result


def press_side(actor):
    """Use the same arm for the expert action and the contact check."""
    return "right" if actor.get_pose().p[0] > 0 else "left"


def valid_press(env, actor, *, cp=0, eps=(0.025, 0.025), epsz=0.03):
    """Record actual touches, then require a closed hand at the intended button."""
    side = press_side(actor)
    center = np.asarray(actor.get_contact_point(cp)[:3], dtype=float)
    hit = False
    for point in finger_contacts(env, actor, side):
        dx, dy, dz = np.abs(point.position - center)
        distance = max(dx, dy)
        if distance < getattr(env, "_min_contact_d", math.inf):
            env._min_contact_d = float(distance)
            env._contact_thr = float(min(eps))
        if dx < eps[0] and dy < eps[1] and dz < epsz:
            hit = True
    if not hit:
        return False

    # A close command can precede finger motion. Piper reaches its mechanical
    # stop at 0.20 normalized aperture with up to 0.005 of solver tolerance.
    robot = env.robot
    commanded = robot.is_left_gripper_close if side == "left" else robot.is_right_gripper_close
    return bool(commanded() and max(_finger_apertures(robot, side)) <= 0.205)


def stapler_pressed(env, stapler):
    """The source stapler task accepts either hand at contact point 2."""
    center = np.asarray(stapler.get_contact_point(2)[:3], dtype=float)
    return any(np.all(np.abs(p.position - center) < 0.03) for p in finger_contacts(env, stapler))
