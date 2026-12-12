
# RedisPulse

**Real-Time LLM Inference Monitoring with Redis**

RedisPulse is an academic project developed for the
Non-Relational Databases (BDNR) course at FEUP.

The goal is to design and implement a Redis-based system
for monitoring LLM inference workloads, including latency,
throughput, error rates, token usage, and model-version
comparisons.

## Dataset

RedisPulse uses the Microsoft Azure LLM Inference Trace 2023:

- Conversation workload
- Code-generation workload

Each trace contains:
- `TIMESTAMP`
- `ContextTokens`
- `GeneratedTokens`

The dataset does not contain inference latency, errors,
generated responses, or ground-truth labels.

We therefore simulate latency, failures, and deployment
versions while preserving the trace's request timing
patterns and token counts.

Dataset:
https://github.com/Azure/AzurePublicDataset/blob/master/AzureLLMInferenceDataset2023.md

## Simulated models

| Model ID | Version ID | Label | Azure workload |
|---|---|---|---|
| `llm-conversation` | `conv-v1` | v1.0 | Conversation |
| `llm-conversation` | `conv-v2` | v1.1 | Conversation |
| `llm-code` | `code-v1` | v1.0 | Code |
| `llm-code` | `code-v2` | v1.1 | Code |

These are simulated LLM deployments, not executable
machine-learning models. They are defined in
`config/models.json`.

## Simulation

The generator (`simulator/generator.py`) reads Azure requests
and assigns them alternately to the two versions of the model.

Latency is simulated as:

```text
latency_ms = (100 + 0.02 * input_tokens + 6 * output_tokens)
             * version_factor
             * random_variation
```

| Parameter | v1.0 | v1.1 |
|---|---|---|
| Version factor | 1.0 | 0.8 |
| Failure probability | 8% | 2% |

The random variation is uniform between 0.9 and 1.1.

Failed requests receive, in turn, one of four fixed error
types and messages (`timeout`, `rate_limit`,
`context_length`, `server_error`; see `ERRORS` in the
generator), so error keyword search has text to match.

Request IDs have the form `<run_id>-<workload>-<n>`
(e.g. `3f9a1c2e-code-00001`). The run ID is optional in the
generator and always set by the ingestion script.

Timestamps are shifted so that the last request of a
generated batch is close to the current time, while the
gaps between requests from the trace are preserved.

These parameters are illustrative assumptions, not
measured Azure service characteristics.

### Data provenance

| Attribute | Source |
|---|---|
| Request timing pattern | Azure trace |
| Input and output tokens | Azure trace |
| Model/version assignment | Simulator |
| Latency | Simulator |
| Success/failure, error type and message | Simulator |
| Request ID | Simulator |

Metrics computed from these events must not be presented
as measured Azure latency or reliability results. Accuracy
and other ML-quality metrics are out of scope, because the
trace has no predictions or labels.

### Sample data

`data/sample/events.jsonl` holds a fixed baseline of 200
generated events (100 conversation, 100 code-generation),
shared by both project members for design examples and
early testing. It was produced by an earlier generator
version (no run ID, no error messages).

### Known limitations

- Redis only accepts events whose timestamps fall within the
  last 24 hours. The fixed sample file therefore serves as
  a reference, not as live ingestion input.
- Every ingestion run places its events in the period just
  before it starts (about an hour for the full traces).
  Runs made close together therefore overlap in time, and
  their requests add up in the same metric minutes.
- Both workloads use the same default random seed, so their
  random patterns are correlated.
- Versions receive alternating requests rather than identical
  workloads, so token-count differences can influence
  version comparisons.
- Failed requests keep the original output token counts.

## Current functionality

- Load Azure LLM inference traces from CSV
- Validate model, version, and inference event schemas
- Generate simulated inference events
- Initialize Redis (models, versions, search index) and
  ingest simulated events with two scripts
- Store models, versions and inference events in Redis
- Search and filter events with Redis Search
- Aggregate monitoring metrics, including latency percentiles
  (p50/p95/p99), and compare versions
- Apply event and metrics retention
- Run automated tests against an isolated Redis
- Run Redis and FastAPI with Docker Compose
- Check API and Redis connectivity
- Expose models, versions, events, search, metrics and
  version comparison through a REST API
- Serve a web dashboard for monitoring (metrics, latency
  timeline, version comparison, error search)

The dashboard is an initial version and may still change.

## Project structure

```text
redispulse/
├── app/
│   ├── main.py            # FastAPI REST API + dashboard mount
│   ├── schemas.py
│   ├── redis_registry.py  # models and versions
│   ├── redis_events.py    # events, search, metrics, retention
│   └── static/            # web dashboard (HTML/CSS/JS, no build)
├── config/
│   └── models.json        # simulated models and versions
├── data/
│   ├── raw/               # Azure CSV traces (not in Git)
│   └── sample/
│       └── events.jsonl   # shared baseline of 200 events
├── docs/                  # M1/M2 documentation
├── experiments/           # Redis trade-off benchmarks (+ RESULTS.md)
├── scripts/
│   ├── init_db.py         # register models/versions, create index
│   ├── ingest_events.py   # generate and ingest simulated events
│   └── redis_cli/         # native Redis CLI scripts for Q1–Q11
├── simulator/
│   ├── generator.py
│   └── trace_loader.py
├── tests/
├── compose.yaml
├── compose.test.yaml      # isolated Redis for tests
├── Dockerfile
└── requirements.txt
```

## Setup

### Requirements

- Git
- Python 3.12 or newer
- Docker and Docker Compose

### Get the code

```bash
git clone https://github.com/gjoliveira/redispulse.git
cd redispulse
```

### Python environment

The scripts and tests run on the host, so they need a local
Python environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Prepare the Azure datasets

The trace CSV files are excluded from Git. Download them from
the official dataset repository (see [Dataset](#dataset)) into
`data/raw/`:

```bash
mkdir -p data/raw
curl -L -o data/raw/AzureLLMInferenceTrace_conv.csv \
  https://raw.githubusercontent.com/Azure/AzurePublicDataset/master/data/AzureLLMInferenceTrace_conv.csv
curl -L -o data/raw/AzureLLMInferenceTrace_code.csv \
  https://raw.githubusercontent.com/Azure/AzurePublicDataset/master/data/AzureLLMInferenceTrace_code.csv
ls data/raw
```

Expected filenames:

- `AzureLLMInferenceTrace_conv.csv`
- `AzureLLMInferenceTrace_code.csv`

### Start Redis and FastAPI

```bash
docker compose up --build -d
docker compose ps
```

Check the API:

```bash
curl localhost:8001/health
# {"api":"ok","redis":"connected"}
```

### Initialize and populate Redis

From the project root, with the Python environment active
and Redis running. The scripts connect to `REDIS_URL`
(default `redis://localhost:6379`) and never delete existing
data.

```bash
# Register the models and versions from config/models.json
# and create the Redis Search index. Safe to run repeatedly.
python -m scripts.init_db

# Generate events from the Azure traces and ingest them.
# The default live mode replays the trace in real time:
# 1000 requests per workload, about 10 minutes. Leave it
# running and open the dashboard (see Dashboard).
python -m scripts.ingest_events
python -m scripts.ingest_events --speed 2              # twice as fast
python -m scripts.ingest_events --mode batch           # all at once
python -m scripts.ingest_events --limit 20000          # full traces
python -m scripts.ingest_events --workload code --run-id demo1
```

Each ingestion run uses a new random run ID as the
request-ID prefix, so it can be repeated against the same
Redis. Re-using a `--run-id` is safe: Redis rejects those
events as duplicates, and the script reports them.

To only print a few generated events without Redis:

```bash
python -m simulator.generator
```

### Inspect Redis directly

```bash
docker compose exec redis redis-cli
```

### Stop

Stop a running ingestion with `Ctrl+C`, then:

```bash
docker compose down
```

The Redis container has no volume, so `down` deletes all
Redis data; run `init_db` and `ingest_events` again after the
next `up`.

## API

With Docker Compose running, the API is at
`http://localhost:8001`. Interactive documentation is at
http://localhost:8001/docs. The API creates the search index
at startup if it is missing.

| Method | Path | Purpose | Query |
|---|---|---|---|
| GET | `/health` | API and Redis status | |
| GET | `/models` | List models | Q1 |
| POST | `/models` | Register a model | Q1 |
| GET | `/models/{model_id}` | Get a model | Q1 |
| PATCH | `/models/{model_id}` | Update `name` / `description` | Q3 |
| POST | `/models/{model_id}/archive` | Archive a model | Q3 |
| DELETE | `/models/{model_id}` | Delete an unused model | Q3 |
| GET | `/models/{model_id}/versions` | List a model's versions | Q2 |
| POST | `/versions` | Register a version | Q2 |
| GET | `/versions/{version_id}` | Get a version | Q2 |
| PATCH | `/versions/{version_id}` | Update `version_label` | Q3 |
| POST | `/versions/{version_id}/archive` | Archive a version | Q3 |
| DELETE | `/versions/{version_id}` | Delete an unused version | Q3 |
| POST | `/events` | Ingest one inference event | Q4 |
| GET | `/events/{request_id}` | Get an event | Q5 |
| GET | `/versions/{version_id}/events?limit=10` | Latest events of a version | Q6 |
| GET | `/events?version_id=&start_ms=&end_ms=[&status=&min_latency_ms=&limit=]` | Filter events | Q7 |
| GET | `/errors?keyword=[&version_id=&start_ms=&end_ms=&limit=]` | Search error messages | Q8 |
| GET | `/versions/{version_id}/metrics?window=5` | Metrics for 5, 15 or 60 minutes | Q9 |
| GET | `/compare?version_a=&version_b=&window=5` | Compare two versions | Q10 |

Errors: `404` for unknown models, versions or events; `409`
for duplicates and for deleting records that are still in
use (versions or inference history); `422` for invalid
input, including events for unknown or archived versions
and timestamps outside the last 24 hours.

Examples (after `init_db` and `ingest_events`):

```bash
curl localhost:8001/models
curl localhost:8001/models/llm-conversation/versions
curl "localhost:8001/versions/conv-v1/events?limit=5"
curl "localhost:8001/versions/conv-v1/metrics?window=15"
curl "localhost:8001/compare?version_a=conv-v1&version_b=conv-v2&window=60"
curl "localhost:8001/errors?keyword=timeout&version_id=conv-v1&limit=5"

NOW=$(date +%s000)
curl "localhost:8001/events?version_id=conv-v1&start_ms=$((NOW-3600000))&end_ms=$NOW&status=error&min_latency_ms=1000"

curl -X POST localhost:8001/events -H 'content-type: application/json' -d "{
  \"request_id\": \"manual-1\", \"model_id\": \"llm-conversation\",
  \"version_id\": \"conv-v2\", \"timestamp_ms\": $NOW,
  \"input_tokens\": 120, \"output_tokens\": 40, \"latency_ms\": 512.5,
  \"status\": \"error\", \"error_type\": \"timeout\",
  \"error_message\": \"Upstream timeout after 30 seconds\"}"
curl localhost:8001/events/manual-1
```

Models are listed from the `models` Set, which is
maintained when models are created or deleted. Re-running
`python -m scripts.init_db` adds configured models that
already exist but are missing from the Set (it only adds Set
members and never changes model data). Other models created
before the Set was introduced are not listed, although they
remain accessible by ID.

## Dashboard

RedisPulse ships a small web dashboard, served by the same
FastAPI app (no separate frontend build). It shows per-version
monitoring metrics (request count, error rate, throughput,
average latency and p50/p95/p99), a latency timeline of recent
events, a side-by-side version comparison, recent events, and
error-message search. **Auto-refresh** updates it every 5
seconds.

With Docker Compose running, open:

http://localhost:8001/

(`/` redirects to `/dashboard/`.) It calls the REST endpoints
above from the same origin, so no extra configuration is needed.

The dashboard only shows **recent** activity, because Redis keeps
events for 24 hours and the windows are 5/15/60 minutes. If the
charts are empty, ingest fresh events and reload:

```bash
python -m scripts.ingest_events
```

**Developer view** (checkbox in the header) adds a `{ }` button
to each panel. It opens the Redis queries behind that panel and,
for each value shown, its formula and the query it comes from.
Each query can be copied and run in `redis-cli`.

This is an initial version and may change.

### Run tests

The Redis tests use a separate Redis container on port 6380, so
they never affect the development data in the main Redis (port 6379).

```bash
docker compose -f compose.test.yaml up -d
python -m pytest tests/ -q
docker compose -f compose.test.yaml down
```

## Documentation

- [Project plan](docs/PLAN.md)
- [Requirements coverage](docs/requirements-coverage.md)
- M2: [requirements](docs/m2/a1-requirements.md),
  [queries](docs/m2/a2-queries.md),
  [conceptual model](docs/m2/a3-conceptual-model.md),
  [Redis design](docs/m2/a4-redis-design.md)
- [Benchmark results](experiments/RESULTS.md) and
  [native Redis queries](scripts/redis_cli/README.md)

## Project status

The data simulator, the Redis database design (M2),
the Redis data layer, the initialization and ingestion
scripts, the REST API, and an initial monitoring dashboard
are implemented.

Native Redis CLI scripts (`scripts/redis_cli/`) and trade-off
benchmarks (`experiments/`) document and measure the design.
