# Seed files

The organizers hold the private lists for the published formal48-v1 protocol at revision
82760d7. This [formal48-v2-rc1 candidate](../../docs/PROTOCOL_V2.md) has its own list of
100 expert-checked entries per scene. The lock records SHA-256 digests. Its candidate status
excludes these inputs from official leaderboard scoring. Keep the two versions in separate
checkouts and generate development files only in a checkout without organizer inputs.

For local development and for running the diagnostics on your own policy, generate seed files of
the same format under the configured simulator environment:

```bash
python suite/gen_seeds.py <scene> 100            # default search start 300000
python suite/gen_seeds.py <scene> 100 400000     # another development range
```

The runner and `script/eval_policy.py` read `suite/seeds/<scene>.json` in file order and refuse to
run a formal scene when the file is absent. Results on development seeds are not leaderboard
results and must be reported as such. Seed files placed here are ignored by git.
