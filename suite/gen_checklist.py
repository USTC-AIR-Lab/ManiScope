# -*- coding: utf-8 -*-
"""Generate a scene-goal checklist from the frozen manifest. Generated GOAL descriptions supplement the manifest; handwritten scenes refer to their own implementations."""
import os, sys, yaml
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from scene_set import SCENES
from scenes import BASE

AXIS = [("skill_x_object", "D1 Skill x object", "Reuse skills with new objects"),
        ("skill_x_spatial", "D2 Skill x spatial", "Apply spatial relations to new object pairs"),
        ("attribute_binding", "D3 Attribute binding", "Select the target by its requested attributes"),
        ("instruction_structure", "D4 Referring expressions", "Resolve the referring expression to identify the target"),
        ("skill_x_skill_temporal", "D5 Skill sequences", "Compose two source skills in an ordered sequence"),
        ("mixture", "D7 Mixture", "Combine multiple task requirements")]


def role_labels(scene):
    labels = {p["role"]: p.get("desc") or p.get("model", "block").split("_", 1)[-1] for p in scene["spec"]}
    labels["target"] = scene.get("desc") or labels["target"]
    return labels


def describe_goal(goal, labels):
    kind = goal["type"]
    who = labels[goal.get("who", "target")]
    ref = labels.get(goal.get("ref"), who)
    if kind == "lift":
        return f"Lift the {who} with gripper contact and more than {goal.get('dz', 0.10):g} m of clearance"
    if kind == "moved":
        return f"Move the {who} by more than {goal.get('eps', 0.05):g} m"
    if kind in ("on", "stack"):
        eps = goal.get("eps", [0.03, 0.03] if kind == "stack" else [0.035, 0.035])
        return (f"Settle the {who} on the {ref} with both grippers open "
                f"(x and y errors below {eps[0]:g} and {eps[1]:g} m)")
    if kind == "in":
        return (f"Release the {who} inside the {ref} with support and both grippers open "
                f"(horizontal distance below {goal.get('r', 0.07):g} m)")
    if kind == "rel":
        direction = {"left": "left of", "right": "right of", "front": "in front of", "behind": "behind"}
        lo, hi = goal.get("gap", (0.04, 0.30))
        upright = " upright" if goal.get("upright") else ""
        return (f"Place the {who}{upright} {direction[goal.get('dir', 'left')]} the {ref} "
                f"(gap {lo:g}–{hi:g} m) with both grippers open")
    if kind == "between":
        a, b = (labels[r] for r in goal["refs"])
        return f"Release the {who} within {goal.get('lat', 0.09):g} m of the midpoint of {a} and {b}"
    if kind == "press":
        return (f"Contact the {ref} button with the closed gripper on its side "
                f"before displacement reaches {goal.get('max_move', 0.04):g} m")
    if kind == "beat":
        return f"Touch the selected {who} with the aligned {labels[goal['tool']]} head"
    if kind == "dual_carry_to":
        return f"Lift the {who} by both handles more than {goal.get('dz', 0.06):g} m and release it at rest on the {ref}"
    if kind == "seq":
        return " **→** ".join(describe_goal(stage, labels) for stage in goal["stages"])
    raise ValueError(f"Unknown goal type {kind!r}")


def main():
    y = yaml.safe_load(open(os.path.join(HERE, "scenes_v2.yaml"), encoding="utf-8"))
    by_name = {s["name"]: s for s in SCENES}
    out = ["# Scene goal checklist", "",
           "Task identifiers correspond to the scene overview.", "",
           "**Inspect both selection and physical-goal predicates:**",
           "1. Target-selection guards depend on the task implementation.",
           "2. The physical goal specifies the required end state or ordered sequence.", "",
           "The expert column contains historical v1 feasibility observations.", ""]
    n = 0
    for key, title, desc in AXIS:
        scs = (y["axes"].get(key) or {}).get("scenes") or []
        if not scs:
            continue
        out += ["", "## %s" % title, "", "> %s" % desc, "",
                "| # | Scene | Context | Level | Instruction | Goal | RoboTwin links | Expert |",
                "|---|---|---|---|---|---|---|---|"]
        for sc in scs:
            n += 1
            name = sc["name"]
            deps = ", ".join("%d %s" % (d, BASE[d - 1]) for d in (sc.get("deps") or []))
            t = by_name.get(name)
            if sc.get("source") == "handwritten" or t is None:
                instr = "See `envs/%s.py`" % name
                cond = sc.get("note") or "Handwritten predicate"
            else:
                labels = role_labels(t)
                instr = t["instr"].replace("{A}", labels["target"]).replace("{a}", "specified arm")
                cond = describe_goal(t["goal"], labels)
            out.append("| %d | `%s` | %s | L%s | %s | %s | %s | %s |" % (
                n, name, sc.get("context", ""), sc.get("tier", "?"), instr, cond, deps, sc.get("smoke", "")))

    pend = (y.get("pending") or {}).get("scenes") or []
    if pend:
        out += ["", "---", "", "## Development candidates outside formal membership", "",
                "Review candidate objects, spawn regions and predicates in suite/table.py before rerunning smoke checks.",
                "The frozen manifest is not automatically changed by candidate generation.", "",
                "| Scene | Family | Level | Expert | Diagnostic |", "|---|---|---|---|---|"]
        for s in sorted(pend, key=lambda x: (x.get("dim", ""), x["name"])):
            err = s.get("smoke_err", "")
            err = "No reachable grasp plan" if "target_pose cannot be None" in err else (err or "Trajectory completed without meeting the predicate")
            out.append("| `%s` | %s | L%s | %s | %s |" % (
                s["name"], s.get("dim", ""), s.get("tier", "?"), s.get("smoke", ""), err))

    open(os.path.join(HERE, "SCENE_GOALS.md"), "w", encoding="utf-8").write("\n".join(out) + "\n")
    print("Wrote %d formal scenes and %d candidates -> SCENE_GOALS.md" % (n, len(pend)))


if __name__ == "__main__":
    main()
