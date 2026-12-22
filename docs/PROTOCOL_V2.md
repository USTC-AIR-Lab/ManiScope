# Scene and evaluator corrections in formal48-v2-rc1

This branch is a candidate for organizer review. It keeps the 48 scene identifiers, six
families and step limits from [82760d7](https://github.com/USTC-AIR-Lab/ManiScope/tree/82760d7).
Use that revision and its matching private inputs to reproduce **formal48-v1**. The two
protocols have different instructions, physical criteria and initial states. Report them
separately. This change does not update or re-score any published result.

## Instructions and scenes

- [Issue 1](https://github.com/USTC-AIR-Lab/ManiScope/issues/1) identified a stale name in
  `move_can_coaster`. All three `071_can` variants keep their original models and are called
  a can. The two `card_right_of_scanner` scenes use the payment sign visible in the scene.
  Their historical task identifiers stay valid.
- The placement and sequence templates describe the required side, orientation, order and
  object. Generated candidates are checked against the reviewed environments and both
  instruction pools. The manifest is authoritative for membership. Legacy dependency graphs
  and smoke columns contain historical observations.
- The middle-sized block can occupy any of the three slots. The two mugs have a unique
  nearest referent after settling. In `ref_block_on_plate_mix`, the new spacing keeps the
  car clear of the initial stack. In `attr_teabox_basket_then_ring`, the apple starts in a row
  separate from the bell. The distractor bottle in `attr_category_can_plasticbox` starts
  upright. Motion tracking begins after the simulator completes its final 2,500 settling
  steps, so motion during setup cannot count as a choice or invalidate a later action.
- In `ref_block_behind_can`, the static can rests on the table. The block behind it
  keeps its spawn height. The other block starts farther away for the rotated instruction.
- Instruction selection uses local random generators and a fixed pool size of 100, as in
  a full v1 policy run. With the same fields and templates, a shorter prefix or diagnostic
  chunk now chooses the same text. Literal object names and asset identifiers have separate
  handling.
- Each ordinary episode keeps one instruction. Staged hints for `stapler_pad_press` and
  `adjust_bottle_dustbin` and the optional stage bridge are diagnostic interventions.
  Leave `STAPLER_STAGED_INSTRUCTION`, `COMBO_STAGED_INSTRUCTION` and
  `COMBO_STAGE2_BRIDGE` unset for standard runs.

## Physical criteria

- A bell press requires a real contact near the designated button by a finger on the
  pressing side. The close command must be active and all calibrated fingers must be at or
  below 0.205 normalized aperture. The 0.005 margin allows for solver error at the Piper
  mechanical stop. The existing contact window and displacement limits still apply.
  A missing sensor raises an error. The expert checks the press during descent and
  withdrawal so a valid brief touch survives the retreat.
- This affects `attr_category_press_bell`, `attr_teabox_basket_then_ring`,
  `pack_toycar_then_ring` and `serve_teabox_then_ring`. Earlier placements must still
  hold when the sequence finishes. The standalone bell and alarm clock use the same sensor
  rule. In `click_bell_press_stapler`, holding the stapler down while ringing the bell
  cannot satisfy the second stage. Staplers keep the source task's contact-only criterion.
- Contact checks ignore separated, zero-impulse points reported by PhysX. They accept
  separation up to 0.1 mm or impulse magnitude above 1e-8. Presses, tool hits and contact
  diagnostics match the actual entities. Diagnostics version 4 also distinguishes arms
  with identical finger names.
- In the standalone RoboTwin task `handover_mic`, only the receiving hand touching
  the designated microphone counts. Contact by the original hand or by a different
  microphone with the same name cannot complete the transfer. This source task is
  outside the 48-scene suite.
- A release requires open commands and measured apertures above 0.8. Cup, stapler and
  pot placements require support and low velocity. Disposal requires release inside the
  original bin volume. Lifting the soap requires gripper contact at clearance.
- The pot must rise more than 6 cm with both hands touching it at the same time. Each
  tool center point must be within 3 cm of its assigned handle and the pot's vertical
  axis must have a world z component above 0.8, matching the source lift task. The
  expert lowers the pot near the pad before release.
  Spatial relations, such as left and right, retain their positional tolerances. Both
  handwritten left and right placement tasks use the same release check. The upright
  can in `place_can_right_of_plasticbox` must stand base down, with its lid up.
- Both skillet scenes use the pan origin for expert placement. Their assets have a single
  functional point. The expert no longer relies on a missing second point raising an
  exception. The placement criterion is unchanged.

## Episode selection and reporting

Private candidate lists retain the v1 entries that pass a new expert rollout in file
order. The remaining slots are filled by testing successive unused candidates after the
original search range. Each accepted entry has a successful plan, a completed physical
goal and renderable seen and unseen instructions. Initial poses are recorded for the
generated scenes. Handwritten scenes retain their task-specific initialization. The
motion planner can yield different trajectories on replay. During frozen evaluation a
planner failure never substitutes another episode. An exception aborts the run.

The lock includes the evaluator, episode loader, expert checks, diagnostic criteria,
scene and geometry helpers, robot and camera code, configurations, instruction resources
and private file digests. The `candidate` marker prevents formal submission labeling
even with all 48 files present.
The exporter also checks the runtime lock, split, actual episode counts and seed-file
digests. Frozen diagnostic records use a file fingerprint and row index for pairing.
Keep private lists, poses and the corresponding logs out of Git.

## Validation

From a clean checkout, run the CPU checks without assets or organizer files.

```bash
python3 -m pip install -r requirements/dev.txt
python3 tools/validate_repo.py
python3 -m pytest -q tests
DRY_RUN=1 bash suite/run_dev_check.sh dm05
```

With the simulator and assets installed, exercise both issue cases and the three ordered
presses. The smoke script uses local development states.

```bash
python suite/diag/expert_smoke.py move_can_coaster attr_category_press_bell \
  attr_teabox_basket_then_ring pack_toycar_then_ring serve_teabox_then_ring \
  --target 2 --max_tries 15
```

These checks test feasibility and evaluator behavior. A model score requires a separate
policy run with the matching protocol, inputs and declared inference budget.

### Candidate checks

All 131 CPU tests passed under Python 3.10 and 3.12. The development smoke
command above reached its two successes per scene in 12 attempts overall.

In SAPIEN with cuRobo, the expert ran once on each of the 4,800 original inputs
using the corrected criteria. Of those, 4,586 passed. Filling the other 214 slots
brought the total to 5,237 attempts. Both instruction splits rendered for every
accepted input. After freezing the list, a fresh process replayed the first entry
of each scene once. It completed 46/48 plans and goals without resampling.

For the five scenes in issue 1, we also replayed the other 99 entries of each list.
Including the first entries, 470/500 expert trajectories succeeded. In the first
`attr_teabox_basket_then_ring` replay, the bell moved about 19 cm and exceeded
the 5 cm reference limit. In eight additional trials of that same input, the basket
moved too far six times and the bell once. One trial passed. These diagnostic
retries do not contribute to either replay count. The episode list stayed fixed.

In a separate test, 12 of 16 open-gripper attempts across the four affected bell
scenes made contact within the position and displacement tolerances. On those same
physics frames, the v1 press predicate accepted all 12 and the corrected predicate
accepted none. Both predicates accepted all eight closed-gripper control contacts.
These counts refer to individual presses. A full sequence also requires its earlier
placement to be complete.
