#!/usr/bin/env bash
#
# Run the whole native-query demonstration in order: seed the fixed dataset,
# then Q1-Q11. Each step prints the Redis commands it runs, so the combined
# output is a complete, reproducible transcript.
#
#   bash scripts/redis_cli/run_all.sh
#
# Stop immediately if any step returns a non-zero exit status.

set -eu
cd "$(dirname "$0")"

for step in 00_seed 10_registry 20_events 30_search 40_metrics 50_retention; do

    printf '\n>>> Running %s.sh\n' "$step"

    if ! bash "./$step.sh"; then
        printf '\nERROR: %s.sh failed. Demo interrupted.\n' "$step" >&2
        exit 1
    fi

done

printf '\n============================================================\n'
printf 'Done. Q1-Q11 demonstrated against the seeded cli-demo data.\n'
printf '============================================================\n'