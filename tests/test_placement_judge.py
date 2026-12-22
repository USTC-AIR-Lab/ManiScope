"""Exercise placement checks with the SAPIEN entity and articulation interfaces."""
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


# Import the judge alone so CPU-only checks do not load the simulator via envs.
path = Path(__file__).resolve().parents[1] / "envs" / "_placement_judge.py"
spec = importlib.util.spec_from_file_location("_judge_tests", path, submodule_search_locations=[str(path.parent)])
judge = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = judge
spec.loader.exec_module(judge)


def body(uid, bottom=0.01, collides=True):
    return SimpleNamespace(
        entity=SimpleNamespace(global_id=uid, name="box"),
        get_collision_shapes=lambda: [object()] if collides else [],
        compute_global_aabb_tight=lambda: [[0, 0, bottom], [0.1, 0.1, bottom + 0.01]],
        linear_velocity=[0, 0, 0],
        angular_velocity=[0, 0, 0],
    )


def rigid(component):
    return SimpleNamespace(actor=SimpleNamespace(
        global_id=component.entity.global_id, get_components=lambda: [component]
    ))


def articulation(*links):
    # There is no global_id or get_components() on an articulation itself.
    return SimpleNamespace(actor=SimpleNamespace(get_links=lambda: links))


def scene_with_contact(first, second, points=True):
    contact = SimpleNamespace(bodies=[first, second], points=[SimpleNamespace(separation=0.)] if points else [])
    return SimpleNamespace(get_contacts=lambda: [contact])


@pytest.mark.parametrize("articulated", [False, True])
def test_supported_placement_requires_target_contact_and_rest(articulated):
    pad, base, other = body(1, bottom=0), body(2), body(3)
    target = articulation(base) if articulated else rigid(base)
    support = rigid(pad)

    def placed(scene):
        return judge.supported_placement(scene, target, support, "on")

    assert placed(scene_with_contact(pad, base))
    assert placed(scene_with_contact(base, pad))
    assert not placed(SimpleNamespace(get_contacts=lambda: []))
    assert not placed(scene_with_contact(pad, base, points=False))
    assert not placed(scene_with_contact(pad, other))  # Identical name, different entity.
    assert not placed(scene_with_contact(other, base))
    base.linear_velocity = [0, 0, -0.2]
    assert not placed(scene_with_contact(base, pad))


def test_multi_link_placement_checks_all_collision_links():
    pad = body(1, bottom=0)
    root = body(2, bottom=-1, collides=False)
    root.linear_velocity = [0, 0, 1]
    lid, pot = body(3, bottom=0.10), body(4)
    target = articulation(root, lid, pot)
    support = rigid(pad)
    scene = scene_with_contact(pot, pad)
    assert judge.supported_placement(scene, target, support, "on")
    assert not judge.touches(scene_with_contact(root, pad), target, support)
    assert not judge.touches(scene_with_contact(lid, pot), target, support)
    pot.angular_velocity = [0, 1.5, 0]
    assert not judge.supported_placement(scene, target, support, "on")
    pot.angular_velocity = [0, 0, 0]
    lid.linear_velocity = [0, 0, 0.2]
    assert not judge.supported_placement(scene, target, support, "on")


def test_speculative_contacts_require_an_impulse():
    pad, target = body(1, bottom=0), body(2)
    scene = scene_with_contact(pad, target)
    point = scene.get_contacts()[0].points[0]
    point.separation, point.impulse = .014, [0., 0., 0.]
    assert not judge.touches(scene, rigid(pad), rigid(target))
    point.impulse = [0., 0., .01]
    assert judge.touches(scene, rigid(pad), rigid(target))
