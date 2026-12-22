"""Regenerate the diagnostic launcher for older setup scripts.

The evaluation loop lives in script/eval_policy.py. Observations are implemented
in diagnostics/episode_probe.py without rewriting the evaluator source.
"""
from pathlib import Path
import sys

LAUNCHER = '''"""Run the shared policy evaluator with explicit diagnostic observations."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from diagnostics import episode_probe
from script.eval_policy import run_cli


if __name__ == "__main__":
    run_cli(probe=episode_probe)
'''


if __name__ == "__main__":
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    path = root / "script/eval_diagnostic.py"
    if not path.exists() or path.read_text() != LAUNCHER:
        path.write_text(LAUNCHER)
    print("Ready", path)
