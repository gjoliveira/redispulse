#!/usr/bin/env bash
#
# Q1-Q3 — model and version metadata, using native Redis commands.
#
# Models and versions are stored as Hashes; the set of model IDs and the set
# of versions per model are Sets. Reads use the seeded cli-demo data; writes
# (create/update/archive/delete) use a throwaway cli-scratch model so the demo
# data is never disturbed, and the scratch model is removed at the end.

set -u
cd "$(dirname "$0")"
. ./lib.sh

section "Q1 — Create a model or retrieve metadata by model ID"

note "Retrieve the seeded model (Hash)."
run HGETALL "model:$MODEL"

note "List all model IDs (Set), then read one."
run SMEMBERS models

note "Create a new model: one Hash plus membership in the models Set."

MODEL_CREATED_AT_MS=$(now_ms)

run HSET model:cli-scratch \
    model_id cli-scratch \
    name "Scratch model" \
    description "Created by the Q1 demo" \
    created_at_ms "$MODEL_CREATED_AT_MS" \
    status active

run SADD models cli-scratch
run HGETALL model:cli-scratch

section "Q2 — Create a version or list versions of a model"

note "List the versions of the seeded model (Set), then read one."
run SMEMBERS "versions:$MODEL"
run HGETALL "version:$V1"

note "Create a version under the scratch model."

VERSION_CREATED_AT_MS=$(now_ms)

if [ "$VERSION_CREATED_AT_MS" -lt "$MODEL_CREATED_AT_MS" ]; then
    echo "Version cannot be created before its model" >&2
    exit 1
fi

run HSET version:cli-scratch-v1 \
    version_id cli-scratch-v1 \
    model_id cli-scratch \
    version_label v1.0 \
    created_at_ms "$VERSION_CREATED_AT_MS" \
    status active
run SADD versions:cli-scratch cli-scratch-v1

section "Q3 — Update, archive, or delete model/version metadata"

note "Update editable fields (name/description) on the scratch model."
run HSET model:cli-scratch name "Renamed scratch" description "Updated by Q3"
run HGETALL model:cli-scratch

note "Archiving is a status change, not a deletion — history is preserved."
run HSET version:cli-scratch-v1 status archived
run HGET version:cli-scratch-v1 status

note "Deletion is refused when a record is still in use. The checks are:"
note "  a model with versions  -> SCARD versions:<model> > 0"
run SCARD "versions:$MODEL"
note "  a version with history -> EXISTS version-used:<version> = 1"
run EXISTS "version-used:$V1"
note "Both are true for the seeded data, so those records would NOT be deleted."

note "The scratch version has no history, so it can be safely deleted."
run EXISTS version-used:cli-scratch-v1
run DEL version:cli-scratch-v1
run SREM versions:cli-scratch cli-scratch-v1

note "The scratch model now has no versions and no history, so delete it too."
run SCARD versions:cli-scratch
run EXISTS model-used:cli-scratch
run DEL model:cli-scratch versions:cli-scratch
run SREM models cli-scratch

note "Q1-Q3 done; the seeded cli-demo data is untouched."
