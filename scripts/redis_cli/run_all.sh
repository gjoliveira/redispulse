#!/usr/bin/env bash
#
# Run the whole native-query demonstration in order: seed the fixed dataset,
# then Q1-Q11. Each step prints the Redis commands it runs, so the combined
# output is a complete, reproducible transcript.
#
#   bash scripts/redis_cli/run_all.sh

set -u
cd "$(dirname "$0")"

for step in 00_seed 10_registry 20_events 30_search 40_metrics 50_retention; do
    bash "./$step.sh"
done

printf '\n============================================================\n'
printf 'Done. Q1-Q11 demonstrated against the seeded cli-demo data.\n'
printf '============================================================\n'
