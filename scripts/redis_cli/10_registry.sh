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


# --- Q1: Model metadata ----------------------------------------------------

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


# --- Q2: Version metadata --------------------------------------------------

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
    context_window 4096 \
    created_at_ms "$VERSION_CREATED_AT_MS" \
    status active

run SADD versions:cli-scratch cli-scratch-v1
run HGETALL version:cli-scratch-v1

note "Create a second version for the archive demonstration."

VERSION_CREATED_AT_MS=$(now_ms)

if [ "$VERSION_CREATED_AT_MS" -lt "$MODEL_CREATED_AT_MS" ]; then
    echo "Version cannot be created before its model" >&2
    exit 1
fi

run HSET version:cli-scratch-v2 \
    version_id cli-scratch-v2 \
    model_id cli-scratch \
    version_label v2.0 \
    context_window 8192 \
    created_at_ms "$VERSION_CREATED_AT_MS" \
    status active

run SADD versions:cli-scratch cli-scratch-v2
run HGETALL version:cli-scratch-v2

note "List all versions of the scratch model."
run SMEMBERS versions:cli-scratch


# --- Q3: Update, archive and delete metadata -------------------------------

section "Q3 — Update, archive, or delete model/version metadata"


# Update model and version metadata.

note "Update editable fields (name/description) on the scratch model."

run HSET model:cli-scratch \
    name "Renamed scratch" \
    description "Updated by Q3"

run HGETALL model:cli-scratch

note "Update the editable version label."

run HSET version:cli-scratch-v1 version_label v1.1
run HGETALL version:cli-scratch-v1


# Archive an individual version.

note "Archiving is a status change, not a deletion — history is preserved."

note "Archive one version without affecting its model or other versions."

run HSET version:cli-scratch-v1 status archived

run HGET version:cli-scratch-v1 status
run HGET version:cli-scratch-v2 status
run HGET model:cli-scratch status


# Archive a model and cascade to its versions.

note "Archive the model and all its versions atomically."

$REDIS_CLI -e <<EOF
MULTI
HSET model:cli-scratch status archived
HSET version:cli-scratch-v1 status archived
HSET version:cli-scratch-v2 status archived
EXEC
EOF

if [ "$?" -ne 0 ]; then
    echo "Model archive transaction failed" >&2
    exit 1
fi

run HGET model:cli-scratch status
run HGET version:cli-scratch-v1 status
run HGET version:cli-scratch-v2 status


# Demonstrate deletion restrictions.

note "Deletion is refused when a record is still in use."

note "A model cannot be deleted while it has versions."
run SCARD "versions:$MODEL"

note "A model cannot be deleted if it has inference history."
run EXISTS "model-used:$MODEL"

note "A version cannot be deleted if it has inference history."
run EXISTS "version-used:$V1"

note "The seeded records must not be deleted."


# Delete the scratch versions.

note "Delete the scratch versions if they have no history."

for v in cli-scratch-v1 cli-scratch-v2; do

    run EXISTS "version-used:$v"

    VERSION_USED=$($REDIS_CLI -e --raw EXISTS "version-used:$v") || exit 1

    if [ "$VERSION_USED" != "0" ]; then
        echo "Cannot delete version with history: $v" >&2
        exit 1
    fi

    run DEL "version:$v"
    run SREM versions:cli-scratch "$v"

done


# Delete the scratch model.

note "Delete the scratch model if it has no versions or history."

run SCARD versions:cli-scratch
run EXISTS model-used:cli-scratch

VERSION_COUNT=$($REDIS_CLI -e --raw SCARD versions:cli-scratch) || exit 1
MODEL_USED=$($REDIS_CLI -e --raw EXISTS model-used:cli-scratch) || exit 1

if [ "$VERSION_COUNT" != "0" ] || [ "$MODEL_USED" != "0" ]; then
    echo "Cannot delete scratch model" >&2
    exit 1
fi

run DEL model:cli-scratch versions:cli-scratch
run SREM models cli-scratch

note "Q1-Q3 done; the seeded cli-demo data is untouched."