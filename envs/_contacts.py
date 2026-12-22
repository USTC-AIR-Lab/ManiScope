"""Contact evidence shared by scene predicates and diagnostics."""
import numpy as np


def is_physical_contact(point):
    """PhysX also reports separated, zero-impulse points within its contact offset."""
    if not np.isfinite(point.separation):
        return False
    if point.separation <= 1e-4:
        return True
    impulse = np.linalg.norm(point.impulse)
    return bool(np.isfinite(impulse) and impulse > 1e-8)


def finger_ids(robot, side):
    """Identify the driven, mimic and fixed fingers of a single arm."""
    joints = getattr(robot, side + "_gripper")
    ids = {joint.child_link.entity.global_id for joint, _, _ in joints}
    fixed = getattr(robot, side + "_fix_gripper_name", ())
    if fixed:
        links = getattr(robot, side + "_entity").get_links()
        ids.update(link.entity.global_id for link in links if link.get_name() in fixed)
    return ids


def finger_contacts(env, actor, side=None):
    """Yield actual contact points between this actor and the requested fingers."""
    sides = (side,) if side is not None else ("left", "right")
    fingers = set().union(*(finger_ids(env.robot, s) for s in sides))
    target = actor.actor.global_id
    for contact in env.scene.get_contacts():
        a, b = (body.entity.global_id for body in contact.bodies)
        if (a == target and b in fingers) or (b == target and a in fingers):
            yield from (point for point in contact.points if is_physical_contact(point))
