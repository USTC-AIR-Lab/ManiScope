"""Exercise the checked-in predicates and scene specifications without a renderer."""
from importlib import import_module
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS
import runpy
import sys

import numpy as np
import pytest
import yaml

from description.utils.generate_episode_instructions import generate_episode_descriptions

ROOT = Path(__file__).resolve().parents[1]
RING_SEQUENCES = ["serve_teabox_then_ring", "pack_toycar_then_ring", "attr_teabox_basket_then_ring"]
RING = ["attr_category_press_bell", *RING_SEQUENCES]


class TaskStub:
    """The simulator supplies arms and contacts. Leave the scene code itself intact."""

    def set_instruction(self, instruction=None):
        self.instruction = instruction

    def get_instruction(self, instruction=None):
        return self.instruction


@pytest.fixture(scope="module")
def scene():
    # Load the real modules under a private package so envs/__init__.py does not start SAPIEN.
    with pytest.MonkeyPatch.context() as patch:
        def stub(name, **members):
            mod = ModuleType(name)
            vars(mod).update(members)
            patch.setitem(sys.modules, name, mod)

        stub("sapien", Pose=lambda p, q: NS(p=np.asarray(p), q=q))
        stub("_scenes", __path__=[str(ROOT / "envs")])
        stub("_scenes._base_task", Base_Task=TaskStub)
        stub("_scenes.utils", np=np, ArmTag=str, create_actor=None, rand_pose=None)
        stub("_scenes.utils.create_actor", UnStableError=RuntimeError)
        patch.delenv("STAPLER_STAGED_INSTRUCTION", raising=False)
        patch.delenv("COMBO_STAGED_INSTRUCTION", raising=False)
        yield lambda name: getattr(import_module(f"_scenes.{name}"), name)()
        for name in tuple(sys.modules):
            if name.startswith("_scenes."):
                sys.modules.pop(name)


@pytest.mark.parametrize("name,model,noun", [
    ("move_can_coaster", "071_can", "can"),
    ("card_right_of_scanner", "070_paymentsign", "payment sign"),
    ("card_right_of_scanner_mix", "070_paymentsign", "payment sign"),
])
def test_generated_object_names(scene, name, model, noun):
    task = scene(name)
    target = next(s for s in task.SPEC if s["role"] == task.TARGET)
    assert target["model"] == model
    assert task._target_desc() == task.NOUN[model] == noun
    info = {"{A}": task._target_desc(), "{a}": "left"}
    generated = generate_episode_descriptions(name, [info], 6)[0]
    for split in ("seen", "unseen"):
        assert generated[split] and all(f"the {noun} " in text for text in generated[split])
    if name.endswith("_mix"):
        return
    candidate = next(s for s in runpy.run_path(str(ROOT / "suite/table.py"))["SCENES"] if s["name"] == name)
    assert candidate["desc"] == noun


def contact(a, b, *positions):
    return NS(bodies=[NS(entity=a), NS(entity=b)],
              points=[NS(position=np.array(p), separation=0.) for p in positions])


def actor(uid, name, pos):
    pose = NS(p=np.array(pos, dtype=float))
    body = NS(compute_global_aabb_tight=lambda: [pose.p, pose.p + .01])
    return NS(actor=NS(global_id=uid, name=name, get_components=lambda: [body]), get_name=lambda: name,
              get_pose=lambda: pose, get_contact_point=lambda i: pose.p)


def set_arm(robot, side, uid, *, command=0., aperture=0.):
    finger = NS(global_id=uid, name="finger")  # Two separate arms can have identical link names.
    joint = NS(child_link=NS(entity=finger))
    setattr(robot, f"{side}_gripper", [(joint, 1., 0.)])
    setattr(robot, f"{side}_gripper_scale", [0., 1.])
    setattr(robot, f"{side}_entity", NS(get_active_joints=lambda: [joint], get_qpos=lambda: [aperture]))
    setattr(robot, f"is_{side}_gripper_close", lambda: command < 0.2)
    setattr(robot, f"is_{side}_gripper_open", lambda: command > 0.8)
    return finger


@pytest.mark.parametrize("receiver,sender,x", [("left", "right", -.06), ("right", "left", .06)])
def test_handover_needs_the_receiving_hand_on_the_actual_microphone(scene, receiver, sender, x):
    task = scene("handover_mic")
    task.robot = NS()
    task.grasp_arm_tag, task.handover_arm_tag = sender, receiver
    giving = set_arm(task.robot, sender, 1, command=1., aperture=1.)
    taking = set_arm(task.robot, receiver, 2, aperture=.35)
    mic = task.microphone = actor(3, "018_microphone", [x, 0., .96])
    mic.get_functional_point = mic.get_contact_point
    twin = actor(4, "018_microphone", mic.get_pose().p)
    p = mic.get_pose().p
    contacts = []
    task.scene = NS(get_contacts=lambda: contacts)

    contacts.append(contact(mic.actor, giving, p))
    assert not task.check_success()
    contacts.append(contact(taking, twin.actor, p))
    assert not task.check_success()
    contacts[:] = [contact(taking, mic.actor, p)]
    assert task.check_success()
    p[2] = .90
    assert not task.check_success()
    p[:] = [-x, 0., .96]
    assert not task.check_success()
    p[0] = x
    set_arm(task.robot, sender, 1)
    assert not task.check_success()


@pytest.mark.parametrize("name", RING)
@pytest.mark.parametrize("side,x", [("left", -.18), ("right", .18)])
def test_only_closed_pressing_fingers_latch(scene, name, side, x):
    task = scene(name)
    goal = task.GOAL.get("stages", [task.GOAL])[-1]
    ref = goal["ref"]
    cp = np.array([x, .05, .78])
    bell = actor(1, "050_bell", cp)
    task.robot = NS()
    task._actors = {ref: bell}
    task._model_of = {ref: "050_bell"}
    task._maxdisp = {ref: 0.}
    task._pressed_roles = set()
    task._min_contact_d = float("inf")
    contacts = []
    task.scene = NS(get_contacts=lambda: contacts)
    other = set_arm(task.robot, "left" if side == "right" else "right", 3)

    for command, aperture in [(1., 1.), (0., 1.), (1., 0.)]:
        finger = set_arm(task.robot, side, 2, command=command, aperture=aperture)
        contacts[:] = [contact(bell.actor, finger, cp)]
        assert not task._goal_ok(goal)

    finger = set_arm(task.robot, side, 2)
    twin = actor(4, "050_bell", cp)
    for invalid in [contact(bell.actor, other, cp), contact(twin.actor, finger, cp),
                    contact(bell.actor, finger), contact(bell.actor, finger, cp + [0, 0, .04])]:
        contacts[:] = [invalid]
        assert not task._goal_ok(goal)
    contacts[:] = [contact(finger, bell.actor, cp)]
    point = contacts[0].points[0]
    point.separation, point.impulse = .014, np.zeros(3)
    assert not task._goal_ok(goal)
    point.separation = 0.
    task._maxdisp[ref] = .04
    assert not task._goal_ok(goal)
    assert not task._pressed_roles
    task._maxdisp[ref] = .01
    assert task._goal_ok(goal)
    contacts.clear()
    assert task._goal_ok(goal)  # A valid press stays latched after the hand retreats.


@pytest.mark.parametrize("name", RING_SEQUENCES)
def test_latched_ring_still_requires_placement_and_stable_references(scene, monkeypatch, name):
    task = scene(name)
    container = task.GOAL["stages"][0]["ref"]
    target = actor(1, "object", [0., 0., .76])
    bell = actor(2, "bell", [.2, 0., .78])
    task._actors = {"target": target, "bell": bell, container: actor(3, "bin", [-.2, 0., .74])}
    task._model_of = {role: item.get_name() for role, item in task._actors.items()}
    task.robot = NS()
    contacts = []
    task.scene = NS(get_contacts=lambda: contacts)
    monkeypatch.setattr("_scenes._compo_scene.supported_placement", lambda *args: True)
    task._reset_tracking()

    for uid, side in enumerate(("left", "right"), start=4):
        set_arm(task.robot, side, uid, command=1., aperture=1.)
    target.get_pose().p[0] = -.2
    assert not task.check_success() and task.stage == 1

    finger = set_arm(task.robot, "right", 5)
    contacts.append(contact(finger, bell.actor, bell.get_pose().p))
    assert task.check_success() and task.stage == 2
    contacts.clear()
    assert task.check_success()

    target.get_pose().p[0] = 0.
    assert not task.check_success()
    target.get_pose().p[0] = -.2
    assert task.check_success()
    bell.get_pose().p[1] += .06
    assert not task.check_success()
    bell.get_pose().p[1] = 0.
    assert not task.check_success()  # The reference moved beyond the limit even if it returned.


@pytest.mark.parametrize("name", ["attr_color_beat_block", "attr_size_beat_smaller"])
def test_hammer_must_touch_the_selected_block(scene, name):
    task = scene(name)
    point = [0., 0., .78]
    hammer = actor(1, "020_hammer", point)
    target = actor(2, "box", point)
    wrong = actor(3, "box", [.17, 0., .78])
    hammer.get_functional_point = target.get_functional_point = lambda *args: NS(p=point)
    task._actors = {"hammer": hammer, "target": target, "d1": wrong}
    contacts = [contact(hammer.actor, wrong.actor, point)]
    task.scene = NS(get_contacts=lambda: contacts)
    assert not task._goal_ok(task.GOAL)
    contacts[:] = [contact(hammer.actor, target.actor)]
    assert not task._goal_ok(task.GOAL)
    contacts[:] = [contact(target.actor, hammer.actor, point)]
    assert task._goal_ok(task.GOAL)


def test_formal_slot_references(scene):
    manifest = yaml.safe_load((ROOT / "suite/scenes_v2.yaml").read_text())
    for axis in manifest["axes"].values():
        for item in axis["scenes"]:
            task = scene(item["name"])
            slots = getattr(task, "SHUFFLE_SLOTS", None)
            if slots:
                movable = {sp["role"] for sp in task.SPEC if "region" in sp}
                assert set(slots) <= movable, item["name"]
                assert len(set(slots)) == len(slots) >= 2


@pytest.mark.parametrize("name", ["adjust_bottle_dustbin", "stapler_pad_press"])
def test_compound_instruction_is_the_default(scene, name):
    task = scene(name)
    assert not task.STAGED_INSTRUCTION
    task.set_instruction("the logged compound instruction")
    for task.stage in (0, 1, 2):
        assert task.get_instruction() == "the logged compound instruction"



@pytest.mark.parametrize("name,field", [
    ("click_bell", "bell"), ("click_alarmclock", "alarm"),
    ("click_bell_press_stapler", "bell"),
])
def test_stuck_mimic_joint_blocks_a_press(scene, name, field):
    task = scene(name)
    cp = np.array([.16, 0., .78])
    button = actor(1, field, cp)
    setattr(task, field, button)
    task.stage_success_tag = False
    task.robot = NS()
    primary = set_arm(task.robot, "right", 2)
    other = NS(child_link=NS(entity=NS(global_id=3)))
    task.robot.right_gripper.append((other, -1., .5))
    readings = [0., -.5]  # Primary is shut, mimic has normalized aperture 1.
    joints = [j for j, _, _ in task.robot.right_gripper]
    task.robot.right_entity = NS(get_active_joints=lambda: joints, get_qpos=lambda: readings)
    pair = contact(button.actor, primary, cp + [.01, 0, 0], cp)
    task.scene = NS(get_contacts=lambda: [pair])
    pressed = task._bell_clicked if name == "click_bell_press_stapler" else task.check_success
    assert not pressed()
    assert task._min_contact_d == 0  # A real touch, even when the press is invalid.
    readings[1] = np.nan
    with pytest.raises(ValueError, match="sensor"):
        pressed()
    readings[1] = .5
    assert pressed()


@pytest.mark.parametrize("name", ["lift_pot_to_pad", "move_cup_pad", "stapler_pad_press"])
def test_placement_needs_a_released_and_supported_object(scene, name):
    task = scene(name)
    task.robot = NS()
    for side in ("left", "right"):
        set_arm(task.robot, side, 10, command=1., aperture=1.)
    pad = actor(1, "box", [0., 0., .74])
    target = actor(2, "object", [0., 0., .75])
    contacts = []
    task.scene = NS(get_contacts=lambda: contacts)
    if name == "lift_pot_to_pad":
        task._actors = {"target": target, "pad": pad}
        task._held_lift = True
        task._p0 = {"target": np.array([.1, 0., .75])}

        def placed():
            return task._goal_ok(task.GOAL)
    else:
        task.stapler, task.pad, task._logged = target, pad, True
        placed = task._on_pad if name == "stapler_pad_press" else task.check_success
    assert not placed()
    contacts.append(contact(pad.actor, target.actor, pad.get_pose().p))
    assert placed()
    set_arm(task.robot, "left", 10, command=1., aperture=.5)
    assert not placed()
    if name == "stapler_pad_press":
        task.stage = 1
        task._pressed = lambda: True
        contacts.clear()
        assert not task.check_success()
        contacts.append(contact(pad.actor, target.actor, pad.get_pose().p))
        assert task.check_success()


def test_lift_needs_a_grasp_and_rejects_prior_distractor_lift(scene):
    task = scene("attr_bind_soap_box")
    target, other = actor(1, "box", [.1, 0, .88]), actor(2, "box", [-.1, 0, .74])
    task.object = target
    task.objects = {"target": target, "other": other}
    task._bottom0, task._z0 = .74, {"target": .74, "other": .74}
    task._logged = True
    task.robot = NS(gripper_name=["finger"])
    finger = set_arm(task.robot, "left", 11)
    set_arm(task.robot, "right", 12)
    contacts = []
    task.scene = NS(get_contacts=lambda: contacts)
    assert not task.check_success()
    contacts.append(contact(NS(global_id=3, name="finger"), target.actor, target.get_pose().p))
    assert not task.check_success()
    contacts[0] = contact(finger, target.actor, target.get_pose().p)
    assert task.check_success()
    other.get_pose().p[2] = .86
    assert not task.check_success()
    other.get_pose().p[2] = .74
    assert not task.check_success()


def test_resampling_finishes_before_displacement_tracking(scene):
    task = scene("ref_mug_next_to_bowl")
    task.robot = NS(gripper_name=[])
    set_arm(task.robot, "left", 11)
    set_arm(task.robot, "right", 12)
    task.scene = NS(get_contacts=lambda: [])
    rival = actor(3, "mug", [.05, 0., .74])
    task._actors = {"target": actor(1, "mug", [-.1, 0, .74]),
                    "bowl": actor(2, "bowl", [0, 0, .74]), "distractor": rival}
    task._load_actors_once = lambda: None

    def resample(spec):
        assert spec["role"] == "distractor"
        rival.get_pose().p[0] = .21

    task._resample = resample
    task.load_actors()
    task._track()
    assert task._first_moved is None
    assert task._maxdisp["distractor"] == 0
    rival.get_pose().p[0] = .06
    task._resample = lambda spec: None
    with pytest.raises(RuntimeError, match="Ambiguous nearest"):
        task.load_actors()


def test_malformed_scene_settings_surface(scene):
    task = scene("attr_size_rank_middle")
    task.SHUFFLE_SLOTS = ["target", "d1", "d2"]
    with pytest.raises(ValueError, match="SHUFFLE_SLOTS"):
        task._shuffle_regions()
    with pytest.raises(ValueError, match="Unknown GOAL"):
        task._goal_ok({"type": "typo"})


@pytest.mark.parametrize("name", ["click_bell_press_stapler", "stapler_pad_press"])
def test_second_stage_requires_a_new_stapler_press(scene, name):
    task = scene(name)
    task.stage = 0
    task._bell_clicked = task._on_pad = task._over_pad = lambda: True
    task.stapler = actor(1, "stapler", [0., 0., .75])
    task.pad = actor(2, "box", [0., 0., .74])
    task.scene = NS(get_contacts=lambda: [contact(task.stapler.actor, task.pad.actor, [0., 0., .75])])
    down = True
    task._stapler_pressed = task._pressed = lambda: down
    assert not task.check_success()
    assert not task.check_success()
    down = False
    assert not task.check_success()
    assert task.stage == 1
    down = True
    assert task.check_success()


@pytest.mark.parametrize("mode,expected,arm", [
    ("mixed", "brush", None),
    ("open_left", "brush", None),
    ("pinch_right", "grasp", "right"),
    ("hover", "none", None),
])
def test_contact_classes_distinguish_equal_link_names(scene, monkeypatch, mode, expected, arm):
    from diagnostics.grip_tracker import GripTracker

    monkeypatch.setitem(sys.modules, "envs", sys.modules["_scenes"])
    robot = NS()
    fingers = {}
    for side, start in (("left", 1), ("right", 3)):
        links = [NS(entity=NS(name=name, global_id=i), get_name=lambda n=name: n)
                 for i, name in enumerate(("finger1", "finger2"), start)]
        fingers[side] = [link.entity for link in links]
        joints = [NS(child_link=link) for link in links]
        openings = [1., 1.] if side == "left" else [0., 0.]
        entity = NS(get_links=lambda ls=links: ls, get_active_joints=lambda js=joints: js,
                    get_qpos=lambda q=openings: q)
        setattr(robot, f"{side}_entity", entity)
        setattr(robot, f"{side}_gripper", [(j, 1., 0.) for j in joints])
        setattr(robot, f"{side}_gripper_scale", [0., 1.])
        setattr(robot, f"{side}_gripper_val", openings[0])

    target = actor(9, "block", [0., 0., .8])
    pair = fingers["right"]
    if mode == "mixed":
        pair = [fingers["left"][0], fingers["right"][1]]
    elif mode == "open_left":
        pair = fingers["left"]
    contacts = [contact(target.actor, f, target.get_pose().p) for f in pair]
    if mode == "hover":
        for c in contacts:
            c.points[0].separation = .012
            c.points[0].impulse = np.zeros(3)
    env = NS(robot=robot, scene=NS(get_contacts=lambda: contacts))
    tracker = GripTracker(env, {"target": target})
    for x in (0., .015, .03):
        target.get_pose().p[0] = x
        tracker.sample()
    row = tracker.summary()["objects"]["target"]
    assert (row["cls"], row["grasp_arm"]) == (expected, arm)


@pytest.mark.parametrize("name,method", [
    ("press_stapler", "check_success"),
    ("click_bell_press_stapler", "_stapler_pressed"),
    ("stapler_pad_press", "_pressed"),
])
def test_stapler_requires_contact_with_the_correct_entity(scene, name, method):
    task = scene(name)
    task.robot = NS()
    task.stage_success_tag = False
    fingers = [set_arm(task.robot, side, uid) for uid, side in enumerate(("left", "right"), 10)]
    position = [0., 0., .8]
    task.stapler = actor(20, "048_stapler", position)
    other = actor(21, "048_stapler", position)
    contacts = [contact(fingers[0], other.actor, position)]
    task.scene = NS(get_contacts=lambda: contacts)
    pressed = getattr(task, method)
    assert not pressed()
    contacts[0] = contact(fingers[0], task.stapler.actor, [0., 0., .85])
    assert not pressed()
    contacts[0] = contact(task.stapler.actor, fingers[1], position)
    assert pressed()


@pytest.mark.parametrize("others,target_x,expected_x", [
    (None, .1, .12),
    (.2, .18, .2),
    (.2, .1, .12),
])
def test_container_accepts_one_or_two_functional_points(scene, others, target_x, expected_x):
    task = scene("place_teabox_skillet")
    reference = actor(1, "skillet", [.02, .2, .75])
    points = [[.12, .2, .8, 1, 0, 0, 0],
              None if others is None else [others, .2, .8, 1, 0, 0, 0]]
    reference.get_functional_point = lambda i: points[i]
    target = actor(2, "tea box", [target_x, .2, .8])
    task._actors = {"target": target, "skillet": reference}
    task.plan_success = True
    moves = []
    task.move = moves.append
    task.place_actor = lambda obj, **kw: kw["target_pose"]
    task.move_by_displacement = task.open_gripper = lambda **kw: None
    task._do_in({"type": "in", "ref": "skillet"}, target, "left")
    assert moves[0][0] == pytest.approx(expected_x)
    assert moves[0][2] == pytest.approx(.84 if others is None else .8)



@pytest.mark.parametrize("name", ["place_teabox_skillet", "place_teabox_skillet_mix"])
def test_skillet_uses_its_reviewed_origin_without_querying_a_missing_slot(scene, name):
    task = scene(name)
    skillet = actor(1, "skillet", [.02, .2, .75])
    skillet.get_functional_point = lambda i: pytest.fail(f"unexpected query for point {i}")
    task._actors = {"skillet": skillet}
    np.testing.assert_allclose(task._insertion_position(task.GOAL), [.02, .2, .79])


def test_missing_press_sensor_is_not_silently_ignored(scene):
    task = scene("attr_category_press_bell")
    bell = actor(1, "050_bell", [.2, 0., .75])
    task.robot = NS()
    finger = set_arm(task.robot, "right", 2)
    del task.robot.is_right_gripper_close
    task._actors = {"target": bell}
    task._pressed_roles = set()
    task._maxdisp = {"target": 0.}
    task.scene = NS(get_contacts=lambda: [contact(finger, bell.actor, bell.get_pose().p)])
    with pytest.raises(AttributeError, match="is_right_gripper_close"):
        task._goal_ok(task.GOAL)
    assert not task._pressed_roles


def test_apple_and_bell_have_separate_spawn_rows(scene):
    task = scene("attr_teabox_basket_then_ring")
    regions = {actor["role"]: actor["region"] for actor in task.SPEC}
    apple_end = regions["distractor"][1][1]
    bell_start = regions["bell"][1][0]
    assert bell_start - apple_end >= .1


def test_pre_action_settling_cannot_select_a_distractor(scene, monkeypatch):
    task = scene("attr_category_can_plasticbox")
    task.robot = NS()
    set_arm(task.robot, "left", 10)
    set_arm(task.robot, "right", 11)
    task._actors = {"target": actor(1, "can", [0., 0., .76]),
                    "distractor": actor(2, "bottle", [-.2, 0., .76]),
                    "pbox": actor(3, "plastic box", [.2, 0., .74])}

    def settle(self, **kwargs):
        self._reset_tracking()
        self._actors["distractor"].get_pose().p[0] += .08

    monkeypatch.setattr(TaskStub, "_init_task_env_", settle, raising=False)
    task.setup_demo()
    task._track()
    assert task._first_moved is None
    task._actors["target"].get_pose().p[2] += .12
    task._track()
    assert task._first_moved == "target"
    assert task._selected_right()


@pytest.mark.parametrize("side,dx", [("left", -.13), ("right", .13)])
def test_relative_release_uses_measured_fingers_on_both_arms(scene, side, dx):
    task = scene(f"place_a2b_{side}_novel")
    task.object = actor(1, "cup", [dx, 0., .74])
    task.target_object = actor(2, "bowl", [0., 0., .74])
    task._reference_start = task.target_object.get_pose().p.copy()
    task.robot = NS()
    for arm in ("left", "right"):
        set_arm(task.robot, arm, 3, command=1., aperture=1.)
    assert task.check_success()
    for arm in ("left", "right"):
        set_arm(task.robot, arm, 3, command=1., aperture=.15)
        assert not task.check_success()
        set_arm(task.robot, arm, 3, command=1., aperture=1.)
    task.object.get_pose().p[0] = -dx
    assert not task.check_success()


@pytest.mark.parametrize("up,expected", [(1., True), (0., False), (-1., False)])
def test_upright_can_rejects_a_sideways_or_inverted_can(scene, up, expected):
    task = scene("place_can_right_of_plasticbox")
    can = actor(1, "can", [.13, 0., .741 + (.096 if up < 0 else 0.)])
    can.config = {"extents": [1.42, 1.93, 1.42], "scale": [.05] * 3}
    pose = can.get_pose()
    # The asset's local +Y axis points from base to lid.
    pose.to_transformation_matrix = lambda: np.array(
        [[1, 0, 0, 0], [0, 1 - abs(up), -up, 0], [0, up, 1 - abs(up), 0], [0, 0, 0, 1]])
    task._actors = {"target": can, "pbox": actor(2, "box", [0., 0., .741])}
    task._model_of = {"target": "071_can", "pbox": "062_plasticbox"}
    assert bool(task._relative(task.GOAL, "target")) is expected


def test_behind_can_reference_rests_on_table_and_is_nearer_the_target(scene):
    task = scene("ref_block_behind_can")
    spec = {s["role"]: s for s in task.SPEC}
    can, target, other = (spec[role] for role in ("can", "target", "distractor"))
    assert can["static"] and can["zlim"] == [0.741]
    dx, dy, dz = target["offset"]
    assert dx == 0 and dy > 0 and can["zlim"][0] + dz > 0.74 + target["half"]
    assert min(other["region"][0]) - max(can["region"][0]) > dy


def test_disposal_requires_the_bottle_to_be_released(scene):
    task = scene("adjust_bottle_dustbin")
    task.stage = 1
    task.robot = NS()
    task.bottle = actor(1, "bottle", [-.45, 0., .65])
    set_arm(task.robot, "right", 2, command=1., aperture=1.)
    set_arm(task.robot, "left", 3, command=0., aperture=.25)
    assert not task.check_success() and task.stage == 1
    set_arm(task.robot, "left", 3, command=1., aperture=.25)
    assert not task.check_success() and task.stage == 1
    set_arm(task.robot, "left", 3, command=1., aperture=1.)
    assert task.check_success() and task.stage == 2


@pytest.mark.parametrize("hands,expected", [("", False), ("left", False), ("both", True), ("swapped", False)])
def test_pot_lift_must_involve_both_handles_before_release(scene, hands, expected):
    task = scene("lift_pot_to_pad")
    task.robot = NS()
    left = set_arm(task.robot, "left", 10)
    right = set_arm(task.robot, "right", 11)
    pot = actor(1, "pot", [-.12, 0., .75])
    pad = actor(2, "pad", [0., 0., .74])
    pot.get_pose().to_transformation_matrix = lambda: np.eye(4)
    points = ([-.18, 0., .83], [-.06, 0., .83])
    pot.get_contact_point = lambda i: points[i]
    task.robot.get_left_tcp_pose = lambda: points[int(hands == "swapped")]
    task.robot.get_right_tcp_pose = lambda: points[int(hands != "swapped")]
    task._actors = {"target": pot, "pad": pad}
    contacts = []
    task.scene = NS(get_contacts=lambda: contacts)
    task._reset_tracking()
    pot.get_pose().p[2] += .08
    if hands:
        contacts.append(contact(left, pot.actor, points[0]))
    if hands in ("both", "swapped"):
        contacts.append(contact(right, pot.actor, points[1]))
    assert not task.check_success()
    pot.get_pose().p[0] = 0.
    pot.get_pose().p[2] = .75
    contacts[:] = [contact(pot.actor, pad.actor, pad.get_pose().p)]
    for side, uid in (("left", 10), ("right", 11)):
        set_arm(task.robot, side, uid, command=1., aperture=1.)
    assert bool(task.check_success()) is expected
