"""Geometry/contact guards for placement predicates; no model or control access."""
import itertools
import numpy as np

from ._contacts import finger_contacts, finger_ids, is_physical_contact


# 110_basket collision meshes: body/rim maxima along local +Y, excluding handles.
# Coordinates are unscaled asset units, model IDs 0..3. See basket_rim_audit.json.
BASKET_BODY_RIM_Y = (1.0333, 1.0416, 0.9880, 1.1079)


def container_rim_world_height(reference):
    cfg = reference.config
    if cfg.get('_placement_asset') != '110_basket':
        return None
    mid = int(cfg['_placement_model_id'])
    if mid not in range(len(BASKET_BODY_RIM_Y)):
        raise ValueError('Unannotated basket model')
    scale = np.broadcast_to(np.asarray(cfg.get('scale', 1), dtype=float), (3,))
    center = np.asarray(cfg['center'], dtype=float)
    half = np.asarray(cfg['extents'], dtype=float) / 2
    # A world-height upper bound on the whole rim tolerates small basket tilts.
    corners = np.array([[center[0] + x * half[0], BASKET_BODY_RIM_Y[mid],
                         center[2] + z * half[2]] for x, z in itertools.product((-1, 1), repeat=2)]) * scale
    pose = reference.get_pose().to_transformation_matrix()
    if pose[2, 1] < 0.9:
        raise ValueError('Basket opening is not upright')
    return float((corners @ pose[:3, :3].T + pose[:3, 3])[:, 2].max())


def world_bounds(actor):
    """Prefer collision geometry since the metadata origin can be displaced."""
    entity = actor.actor
    components = entity.get_links() if hasattr(entity, "get_links") else entity.get_components()
    boxes = []
    for component in components:
        if not hasattr(component, "compute_global_aabb_tight"):
            continue
        if hasattr(component, "get_collision_shapes") and not component.get_collision_shapes():
            continue
        boxes.append(np.asarray(component.compute_global_aabb_tight(), dtype=float))
    if boxes:
        return np.min([b[0] for b in boxes], axis=0), np.max([b[1] for b in boxes], axis=0)

    cfg = actor.config
    scale = np.asarray(cfg.get("scale", 1), dtype=float)
    half = np.asarray(cfg["extents"], dtype=float) * scale / 2
    center = np.asarray(cfg.get("center", [0, 0, 0]), dtype=float) * scale
    corners = center + np.array(list(itertools.product((-1, 1), repeat=3))) * half
    pose = actor.get_pose().to_transformation_matrix()
    points = corners @ pose[:3, :3].T + pose[:3, 3]
    return points.min(axis=0), points.max(axis=0)


def _collision_links(entity):
    # An articulation may include an empty root link without any geometry.
    return (link for link in entity.get_links() if link.get_collision_shapes())


def _entity_ids(actor):
    entity = actor.actor
    if hasattr(entity, "get_links"):
        return {link.entity.global_id for link in _collision_links(entity)}
    return {entity.global_id}


def touches(scene, a, b):
    """Require a contact point between the requested entities or their links."""
    return _touching_ids(scene, _entity_ids(a), _entity_ids(b))


def _touching_ids(scene, ids_a, ids_b):
    for contact in scene.get_contacts():
        first, second = (body.entity.global_id for body in contact.bodies)
        pair = (first in ids_a and second in ids_b) or (second in ids_a and first in ids_b)
        if pair and any(is_physical_contact(point) for point in contact.points):
            return True
    return False


def both_handles_held(env, pot):
    """Match the source pot's upright and handle tolerances, with real finger contact."""
    if pot.get_pose().to_transformation_matrix()[2, 2] <= 0.8:
        return False
    pot_ids = _entity_ids(pot)
    for i, side in enumerate(("left", "right")):
        tcp = getattr(env.robot, f"get_{side}_tcp_pose")()
        handle = pot.get_contact_point(i)
        if not np.linalg.norm(np.asarray(tcp[:3]) - handle[:3]) < 0.03:
            return False
        if not _touching_ids(env.scene, pot_ids, finger_ids(env.robot, side)):
            return False
    return True


def slow(actor):
    """Check every moving collision link, including a pot's body and lid."""
    entity = actor.actor
    components = _collision_links(entity) if hasattr(entity, "get_links") else entity.get_components()
    for component in components:
        if not hasattr(component, "linear_velocity"):
            continue
        if not (np.linalg.norm(component.linear_velocity) < 0.08 and
                np.linalg.norm(component.angular_velocity) < 1.0):
            return False
    return True


def _inside_container(reference, lo, hi, tlo, thi):
    """Test the target center and rim height using the available outer bounds."""
    pose = reference.get_pose().to_transformation_matrix()
    rotation = pose[:3, :3]
    vertical = int(np.argmax(np.abs(rotation[2])))
    cfg = reference.config
    if abs(rotation[2, vertical]) < 0.9:
        return False
    if cfg.get("_placement_asset") == "110_basket" and rotation[2, 1] < 0.9:
        return False

    scale = np.asarray(cfg.get("scale", 1), dtype=float)
    center = np.asarray(cfg.get("center", [0, 0, 0])) * scale
    half = np.asarray(cfg["extents"]) * scale / 2
    local = rotation.T @ ((tlo + thi) / 2 - pose[:3, 3])
    horizontal = [i for i in range(3) if i != vertical]
    if any(abs(local[i] - center[i]) >= half[i] - 0.003 for i in horizontal):
        return False
    rim = container_rim_world_height(reference)
    top = hi[2] if rim is None else min(hi[2], rim)
    return bool(lo[2] - 0.015 <= tlo[2] < top - 0.003 and thi[2] > lo[2])


def supported_placement(scene, target, reference, kind):
    """Require physical support and rest. Container bounds approximate the cavity."""
    if not touches(scene, target, reference) or not slow(target):
        return False
    lo, hi = world_bounds(reference)
    tlo, thi = world_bounds(target)
    if kind == "in":
        return _inside_container(reference, lo, hi, tlo, thi)
    if kind in ("on", "stack"):
        return bool(lo[2] - 0.01 <= tlo[2] <= hi[2] + 0.015)
    raise ValueError(f"Unknown placement kind: {kind!r}")


def grasped_clearance(env, actor, initial_bottom, clearance):
    """Separate free object rise from clearance while touching a gripper."""
    gap = world_bounds(actor)[0][2] - initial_bottom
    if not np.isfinite(gap):
        return False
    if gap > getattr(env, "_max_clearance", -1e9):
        env._max_clearance = float(gap)
        env._clearance_thr = float(clearance)
    if next(finger_contacts(env, actor), None) is None:
        return False
    env._max_clearance_held = max(getattr(env, "_max_clearance_held", -1e9), float(gap))
    return bool(gap > clearance)
