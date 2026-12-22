# Evaluation

This checkout implements [formal48-v2-rc1](PROTOCOL_V2.md). Keep its runs separate from
published formal48-v1 results. The manifest is `suite/scenes_v2.yaml`: 48 scenes and 100 saved seeds each.
Defaults are 50 episodes, `demo_clean`, and unseen instructions. `ROBOTWIN_FROZEN_SEEDS=0`
is an exploratory mode and must not be reported as the same frozen protocol.

```bash
EPISODES=50 RUN_NAME=dm05_candidate bash suite/run_suite.sh dm05
# Reuse a service only with explicit opt-in:
AUTO_LAUNCH=0 PORT=7891 EPISODES=1 bash suite/run_suite.sh dm05 move_can_coaster
# Multiple GPUs; each lane launches a separate inference service:
bash suite/run_parallel.sh dm05 0,1 50
python3 suite/collect.py --stages
```

`GPU` selects model inference; `SIM_GPU` selects simulation. A two-card host can use one for each.
The parallel wrapper instead colocates each lane's model and simulation on its assigned card;
ensure memory is sufficient. Use a distinct `PORT_BASE` for simultaneous campaigns.

Results live under `eval_result/<run>/<task>/<plugin>/<task-config>/<checkpoint>/<timestamp>/`.
Each task records `_run_metadata.json` with commit, dirty state, selected controls and protocol
hashes. Overrides of scene layouts and acceptance thresholds are recorded by name and
exclude the run from organizer labeling. The evaluator writes results, instructions and videos. Model filenames and secrets
are not copied into metadata. Record model revision, backend revision, hardware and sampling
settings in your experiment report; these are external to the frozen scene contract.

A frozen episode is identified in logs by its seed-file digest prefix and row number. File order
determines the selected prefix. Changing the requested episode count preserves the instruction
for a given episode. An unexpected error during a frozen replay stops the evaluation. For local
searches, ROBOTWIN_MAX_EXPERT_SEED_ATTEMPTS limits retries per episode (default 100).

Video eligibility is the first `ROBOTWIN_VIDEO_FIRST_N` seeds (default 10), independent of success.
Optional success/failure caps can further reduce saved video count. The existing post-success
window allows up to 12 additional actions before the rollout ends. These calls count towards
the recorded time and step count, even when saving video is disabled. Images and raw outputs
are gitignored. See `RESULTS_PROVENANCE.md` for the scope of historical and new results.

For generated scenes, `CompoScene.check_success` combines target selection, reference stability,
and the declared goal. Handwritten scenes have individual criteria. Model action horizons,
action spaces and inference budgets can differ. Compare runs with matching task/seed/instruction
settings and explicitly disclose these remaining differences.

A task failure makes the runner return nonzero after processing its remaining tasks. Existing
services are not silently reused, and launcher cleanup targets only its own process group.
