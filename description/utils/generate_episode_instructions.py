import json
import re
from typing import List, Dict, Any
import os
import argparse
import random
from functools import lru_cache
from itertools import cycle, islice
from pathlib import Path
import yaml

current_file_path = os.path.abspath(__file__)
parent_directory = os.path.dirname(current_file_path)


def extract_placeholders(instruction: str) -> List[str]:
    """Extract all placeholders of the form {X} from an instruction."""
    return re.findall(r"{([^}]+)}", instruction)


def _is_arm(field):
    return len(field) == 1 and "a" <= field <= "z"


def filter_instructions(instructions, episode_params, *, rng=random):
    """Match every object field. Arm hints can be omitted as a group."""
    fields = {key.strip("{}") for key in episode_params}
    objects = {key for key in fields if not _is_arm(key)}
    rng.shuffle(instructions)
    return [text for text in instructions if set(extract_placeholders(text)) in (fields, objects)]


@lru_cache(maxsize=256)
def _object_pool(value):
    path = Path(parent_directory).parent / "objects_description" / (value + ".json")
    if "/" not in value and "\\" not in value and not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _object_description(value, split, rng):
    """Expand an asset ID or preserve a literal description from the scene."""
    data = _object_pool(value)
    if data is None:
        return value
    pool = data.get(split) or data["seen"]
    return "the " + rng.choice(pool)


def _render(instruction, episode_params, split, rng):
    for field, value in episode_params.items():
        key = field.strip("{}")
        if _is_arm(key):
            value = f"the {value} arm"
        else:
            value = _object_description(value, split, rng)
        instruction = instruction.replace("{" + key + "}", value)
    return instruction


def replace_placeholders(instruction: str, episode_params: Dict[str, str]) -> str:
    return _render(instruction, episode_params, "seen", random)


def replace_placeholders_unseen(instruction: str, episode_params: Dict[str, str]) -> str:
    return _render(instruction, episode_params, "unseen", random)


def load_task_instructions(task_name: str) -> Dict[str, Any]:
    """Load the task instructions from the JSON file."""
    file_path = os.path.join(parent_directory, f"../task_instruction/{task_name}.json")
    with open(file_path, "r") as f:
        task_data = json.load(f)
    return task_data


def load_scene_info(task_name: str, setting: str, scene_info_path: str) -> Dict[str, Dict]:
    """Load the scene info from the JSON file in the data directory."""
    file_path = os.path.join(parent_directory, f"../../{scene_info_path}/{task_name}/{setting}/scene_info.json")
    try:
        with open(file_path, "r") as f:
            scene_data = json.load(f)
        return scene_data
    except FileNotFoundError:
        print(f"\033[1mERROR: Scene info file '{file_path}' not found.\033[0m")
        exit(1)
    except json.JSONDecodeError:
        print(f"\033[1mERROR: Scene info file '{file_path}' contains invalid JSON.\033[0m")
        exit(1)


def extract_episodes_from_scene_info(scene_info: Dict) -> List[Dict[str, str]]:
    """Extract episode parameters from scene_info."""
    episodes = []
    for episode_key, episode_data in scene_info.items():
        if "info" in episode_data:
            episodes.append(episode_data["info"])
        else:
            episodes.append(dict())
    return episodes


def save_episode_descriptions(task_name: str, setting: str, generated_descriptions: List[Dict]):
    """Save generated descriptions to output files."""
    output_dir = os.path.join(parent_directory, f"../../data/{task_name}/{setting}/instructions")
    os.makedirs(output_dir, exist_ok=True)

    for episode_desc in generated_descriptions:
        episode_index = episode_desc["episode_index"]
        output_file = os.path.join(output_dir, f"episode{episode_index}.json")

        with open(output_file, "w") as f:
            json.dump(
                {
                    "seen": episode_desc.get("seen", []),
                    "unseen": episode_desc.get("unseen", []),
                },
                f,
                indent=2,
            )

def generate_episode_descriptions(task_name: str, episodes: List[Dict[str, str]],
                                  max_descriptions: int = 1000000, *, rng=random):
    """Expand valid templates in shuffled order, resampling asset descriptions each pass."""
    templates = load_task_instructions(task_name)
    results = []
    for index, episode in enumerate(episodes):
        pools = {split: filter_instructions(templates.get(split, []), episode, rng=rng)
                 for split in ("seen", "unseen")}
        if not any(pools.values()):
            continue
        result = {"episode_index": index}
        for split, pool in pools.items():
            sampled = islice(cycle(pool), max_descriptions)
            result[split] = [_render(text, episode, split, rng) for text in sampled]
        results.append(result)
    return results


def sample_episode_instruction(task_name, episode, split, seed):
    """Keep the full-run pool size fixed, even for a single episode or a diagnostic chunk."""
    from numpy.random import RandomState

    seed = int(seed)
    results = generate_episode_descriptions(task_name, [episode], 100, rng=random.Random(seed))
    if not results or not results[0].get(split):
        raise ValueError(f"{task_name}: no {split} template matches the episode fields")
    return str(RandomState(seed).choice(results[0][split]))


def stage_instructions(first, second, *, split, seed, pin=False):
    """Choose diagnostic stage prompts once, with the same object names in both stages."""
    rng = random.Random(0 if pin else int(seed))
    names = {}
    prompts = []
    for task, fields in (first, second):
        bound = {}
        for key, value in fields.items():
            if value not in names:
                names[value] = _object_description(value, split, rng)
            bound[key] = names[value]
        templates = load_task_instructions(task)
        pool = filter_instructions(templates.get(split) or templates["seen"], bound, rng=rng)
        if not pool:
            raise ValueError(f"{task}: no matching diagnostic stage instruction")
        prompts.append(_render(pool[0], bound, split, rng))
        if first == second:
            return prompts[0], prompts[0]
    return tuple(prompts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate episode descriptions by replacing placeholders")
    parser.add_argument(
        "task_name",
        type=str,
        help="Name of the task (JSON file name without extension)",
    )
    parser.add_argument(
        "setting",
        type=str,
        help="Setting name used to construct the data directory path",
    )
    parser.add_argument(
        "max_num",
        type=int,
        default=100,
        help="Maximum number of descriptions per episode",
    )

    args = parser.parse_args()
    setting_file = os.path.join(
        parent_directory, f"../../task_config/{args.setting}.yml"
    )
    with open(setting_file, "r", encoding="utf-8") as f:
        args_dict = yaml.load(f.read(), Loader=yaml.FullLoader)

    # Load scene info and extract episode parameters
    scene_info = load_scene_info(args.task_name, args.setting, args_dict['save_path'])
    episodes = extract_episodes_from_scene_info(scene_info)

    # Generate descriptions
    results = generate_episode_descriptions(args.task_name, episodes, args.max_num)

    # Save results to output files
    save_episode_descriptions(args.task_name, args.setting, results)
    print("Successfully Saved Instructions")
