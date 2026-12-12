# RedisPulse

**Real-Time LLM Inference Monitoring with Redis**

Academic project developed for the Non-Relational Databases (BDNR) course at FEUP. RedisPulse monitors simulated LLM inference workloads, including latency, throughput, errors, token counts and model-version comparisons.

The focus is Redis data modelling, query patterns, consistency and performance trade-offs, rather than training or serving actual LLMs.

## Redis architecture

| Redis feature | Purpose |
|---|---|
| Hashes | Model/version metadata, individual events and per-minute metric counters |
| Sets | Model registry and model–version associations |
| Streams | Recent events per version, ordered by ingestion |
| Redis Search | Attribute filtering, projection and full-text error search |
| t-digests | Approximate latency percentiles (p50/p95/p99) |
| Redis Functions | Server-side latency recording and windowed metric aggregation |
| WATCH / MULTI / EXEC | Optimistic concurrency control and grouped writes |
| TTL / XTRIM | Event and metric retention |

See the [Redis design](docs/m2/a4-redis-design.md) and [benchmark results](experiments/RESULTS.md) for the design rationale.

## Dataset and simulation

The [Microsoft Azure LLM Inference Trace 2023](https://github.com/Azure/AzurePublicDataset/blob/master/AzureLLMInferenceDataset2023.md) provides request timestamps, input token counts and output token counts for conversation and code-generation workloads. Latency, failures and model-version assignments are simulated, not measured Azure performance.

Initial deployments (registered from `config/models.json`):

| Model | Version | Label | Context window |
|---|---|---|---:|
| `llm-conversation` | `conv-v1` | v1.0 | 4096 |
| `llm-conversation` | `conv-v2` | v1.1 | 8192 |
| `llm-code` | `code-v1` | v1.0 | 8192 |
| `llm-code` | `code-v2` | v1.1 | 8192 |

Redis is the runtime source of truth. The simulator loads active versions at workload initialization and distributes requests using round-robin. Registration timestamps are generated automatically.

Successful generation latency is simulated as:

```text
(100 + 0.02 × input_tokens + 6 × output_tokens) × version_factor × random_variation
```

The version factor is 0.8 for label `v1.1` and 1.0 otherwise; random variation is uniform between 0.9 and 1.1. Failure rules are evaluated in order:

| Error | Condition |
|---|---|
| `rate_limit` | 10 requests have already passed the gateway for that version in the original trace second |
| `context_length` | Input tokens exceed the version's context window |
| `timeout` | Simulated generation latency exceeds 5000 ms |

`data/sample/events.jsonl` is a historical reference from an earlier simulator, not current ingestion input.

## Project structure

```text
app/                    # FastAPI, schemas, Redis data layer and dashboard
  redis_registry.py     # Model/version lifecycle
  redis_events.py       # Ingestion, search, metrics and retention
  redis_functions.lua   # Server-side metric functions
  static/               # HTML/CSS/JavaScript dashboard
config/models.json      # Initial registry configuration
data/raw/               # Azure CSV files (not tracked in Git)
data/sample/            # Historical example events
simulator/              # Trace loader, shared logic, batch/live generators
scripts/                # Initialization and ingestion
  redis_cli/            # Native Redis query demonstrations
experiments/            # Benchmarks, results and analysis notebook
tests/                  # Automated tests
docs/                   # Project documentation
compose.yaml            # Development Redis and API
compose.test.yaml       # Isolated test Redis
```

## Getting started

Requirements: Git, Python 3.12+, Docker and Docker Compose. Run commands from the repository root.

```bash
git clone https://github.com/gjoliveira/redispulse.git
cd redispulse
```

### 1. Install Python dependencies

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

### 2. Prepare the dataset

The CSV files are not in Git. Download them from the [official dataset page](https://github.com/Azure/AzurePublicDataset/blob/master/AzureLLMInferenceDataset2023.md) into `data/raw/`:

```bash
mkdir -p data/raw
curl -L -o data/raw/AzureLLMInferenceTrace_conv.csv \
  https://raw.githubusercontent.com/Azure/AzurePublicDataset/master/data/AzureLLMInferenceTrace_conv.csv
curl -L -o data/raw/AzureLLMInferenceTrace_code.csv \
  https://raw.githubusercontent.com/Azure/AzurePublicDataset/master/data/AzureLLMInferenceTrace_code.csv
ls data/raw
```

- `AzureLLMInferenceTrace_conv.csv`
- `AzureLLMInferenceTrace_code.csv`

### 3. Start Redis and the API

```bash
docker compose up -d --build
docker compose ps
curl -s http://localhost:8001/health
```

Redis listens on port 6379; the API listens on port 8001. Expected health response: `{"api":"ok","redis":"connected"}`.

### 4. Initialize Redis

```bash
export REDIS_URL=redis://localhost:6379/0
python -m scripts.init_db
```

Registers configured models and versions, creates the Search index and loads Redis Functions. Existing records are preserved; initialization does not reactivate archived entities.

### 5. Populate and monitor

```bash
python -m scripts.ingest_events --mode batch --limit 1000
```

Open the [dashboard](http://localhost:8001/) or [interactive API documentation](http://localhost:8001/docs).

## Workload simulator

| Mode | Behaviour |
|---|---|
| `live` (default) | Progressively ingests requests using trace inter-arrival times, scaled by replay speed. Preserves relative timing across selected workloads. |
| `batch` | Reconstructs historical timestamps ending near the current time for each workload and ingests without replay delays. |

### Command examples

```bash
# Live replay of both workloads at original speed
python -m scripts.ingest_events

# Accelerated live demo
python -m scripts.ingest_events --mode live --limit 100 --speed 10

# Only the code workload
python -m scripts.ingest_events --mode live --workload code --limit 100 --speed 10

# Populate historical events immediately
python -m scripts.ingest_events --mode batch --limit 1000

# Load the full available traces
python -m scripts.ingest_events --mode batch --limit 20000

# Explicit run identifier
python -m scripts.ingest_events --mode batch --workload conversation --limit 100 --run-id demo1

# Display all arguments
python -m scripts.ingest_events --help
```

| Argument | Description | Default |
|---|---|---|
| `--mode` | `live` or `batch` | `live` |
| `--limit` | Positive request limit per workload | `1000` |
| `--workload` | `conversation` or `code` | Both |
| `--speed` | Positive finite replay multiplier; non-unit values only in live mode | `1.0` |
| `--run-id` | Request-ID prefix | Random 8-character ID |

Request IDs follow `<run-id>-<workload>-<number>`. Reusing a run ID can produce duplicates; use a new ID for independent runs. The script reports accepted, duplicate and rejected events.

Archived models and models without active versions are skipped. Archiving a model archives all associated versions; archiving a version does not archive its model. Historical queries remain available within retention limits.

## REST API

Base URL: `http://localhost:8001`. Full request schemas and interactive examples: [Swagger UI](http://localhost:8001/docs).

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/health` | API/Redis connectivity |
| GET | `/models` | List models (Q1) |
| POST | `/models` | Register model (Q1) |
| GET | `/models/{model_id}` | Retrieve model (Q1) |
| PATCH | `/models/{model_id}` | Update name/description (Q3) |
| POST | `/models/{model_id}/archive` | Cascade archive (Q3) |
| DELETE | `/models/{model_id}` | Delete unused model (Q3) |
| GET | `/models/{model_id}/versions` | List versions (Q2) |
| POST | `/versions` | Register version (Q2) |
| GET | `/versions/{version_id}` | Retrieve version (Q2) |
| PATCH | `/versions/{version_id}` | Update version label (Q3) |
| POST | `/versions/{version_id}/archive` | Archive version (Q3) |
| DELETE | `/versions/{version_id}` | Delete unused version (Q3) |
| POST | `/events` | Ingest event (Q4) |
| GET | `/events/{request_id}` | Retrieve event (Q5) |
| GET | `/versions/{version_id}/events` | Latest events (Q6) |
| GET | `/events` | Filter/project events (Q7) |
| GET | `/errors` | Full-text error search (Q8) |
| GET | `/versions/{version_id}/metrics` | Windowed metrics (Q9) |
| GET | `/compare` | Compare versions (Q10) |

### Query examples

Run after initialization and ingestion. Metrics windows are 5, 15 or 60 minutes.

```bash
API=http://localhost:8001

# Registry
curl -s "$API/models"
curl -s "$API/models/llm-conversation/versions"

# Latest events
curl -s "$API/versions/conv-v1/events?limit=5"

# Metrics and comparison
curl -s "$API/versions/conv-v1/metrics?window=15"
curl -s "$API/compare?version_a=conv-v1&version_b=conv-v2&window=60"

# Error search
curl -s "$API/errors?keyword=timeout&version_id=conv-v1&limit=5"

# Filter events from the last hour, projecting selected fields
NOW=$(python -c 'import time; print(time.time_ns() // 1000000)')
curl -s "$API/events?version_id=conv-v1&start_ms=$((NOW-3600000))&end_ms=$NOW&status=error&fields=request_id,latency_ms&limit=10"
```

For formatted JSON, append `| python -m json.tool` to a query.

### Registry and ingestion examples

Use a separate demo model to avoid archiving the simulator's default deployments.

```bash
# Create model
curl -s -X POST "$API/models" -H 'Content-Type: application/json' \
  -d '{"model_id":"demo-model","name":"Demo","description":"API example"}'

# Create version
curl -s -X POST "$API/versions" -H 'Content-Type: application/json' \
  -d '{"version_id":"demo-v1","model_id":"demo-model","version_label":"v1.0","context_window":4096}'

# Update model metadata
curl -s -X PATCH "$API/models/demo-model" -H 'Content-Type: application/json' \
  -d '{"description":"Updated demo"}'

# Ingest an event with a current timestamp and unique ID
NOW=$(python -c 'import time; print(time.time_ns() // 1000000)')
curl -s -X POST "$API/events" -H 'Content-Type: application/json' \
  -d "{\"request_id\":\"manual-$NOW\",\"model_id\":\"demo-model\",\"version_id\":\"demo-v1\",\"timestamp_ms\":$NOW,\"input_tokens\":120,\"output_tokens\":40,\"latency_ms\":512.5,\"status\":\"success\"}"

# Retrieve the event
curl -s "$API/events/manual-$NOW"

# Archive a version, then its parent model
curl -s -X POST "$API/versions/demo-v1/archive"
curl -s -X POST "$API/models/demo-model/archive"
```

These demo records remain in Redis. Entities with inference history cannot be deleted; there is no reactivation endpoint. HTTP 404 indicates missing resources, 409 conflicts (including duplicates and forbidden registry operations), and 422 invalid input or rejected ingestion.

## Dashboard

Open http://localhost:8001/ (redirects to `/dashboard/`). No separate frontend build is required.

The dashboard provides per-version metrics, latency timelines, version comparison, recent events, error search and a Developer Mode showing the Redis operations behind panels. Live refresh runs every five seconds. If recent metrics are empty, ingest fresh events.

## Native Redis commands

```bash
# Open an interactive Redis CLI
docker compose exec redis redis-cli

# Inspect the registry, recent events and loaded functions
docker compose exec -T redis redis-cli SMEMBERS models
docker compose exec -T redis redis-cli HGETALL version:conv-v1
docker compose exec -T redis redis-cli XREVRANGE events:conv-v1 + - COUNT 5
docker compose exec -T redis redis-cli FT.INFO idx:events
docker compose exec -T redis redis-cli FUNCTION LIST
```

The native-query scripts demonstrate Q1–Q11 using a separate `cli-demo` dataset:

```bash
bash scripts/redis_cli/run_all.sh
```

| Script | Purpose |
|---|---|
| `00_seed.sh` | Prepare demo data |
| `10_registry.sh` | Registry operations (Q1–Q3) |
| `20_events.sh` | Ingestion and event retrieval (Q4–Q6) |
| `30_search.sh` | Filtering and search (Q7–Q8) |
| `40_metrics.sh` | Metric query examples (Q9–Q10) |
| `50_retention.sh` | Retention (Q11) |

**Current caveat:** the CLI scripts include legacy metric and seed examples and do not fully reproduce the final t-digest/Redis Functions implementation. See [CLI documentation](scripts/redis_cli/README.md).

## Testing

Use the isolated Redis instance on port 6380, not development Redis on 6379.

```bash
docker compose -f compose.test.yaml up -d
python -m pytest tests/ -q
docker compose -f compose.test.yaml down
```

## Experiments

The benchmarks compare Streams with Search for recent-event retrieval, and on-demand metric computation with pre-aggregated counters and t-digests. They measure latency, memory and percentile accuracy.

```bash
docker compose -f compose.test.yaml up -d
python -m experiments.benchmark_streams_vs_search
python -m experiments.benchmark_metrics
docker compose -f compose.test.yaml down
```

Benchmarks flush the isolated test database. Do not target development Redis or run tests concurrently with benchmarks. See [experiment instructions](experiments/README.md) for flags and [results](experiments/RESULTS.md) for conclusions.

To regenerate figures:

```bash
python -m pip install matplotlib jupyter
jupyter nbconvert --to notebook --execute --inplace experiments/analysis.ipynb
```

## Known limitations

- Latency and errors are synthetic; version comparisons are affected by different assigned requests. Failed events retain original trace output token counts.
- Routing is fixed when a workload is loaded. Mid-replay archiving causes subsequent events for that version to be rejected, not rerouted.
- Live replay uses synchronous ingestion; processing overhead may affect timing at high replay speeds.
- Events are accepted from the previous 24 hours up to 60 seconds in the future. Event Hash TTL and Stream retention use ingestion time; metric counters (7 days) and t-digests (24 hours) use event-minute buckets. Stream trimming occurs on ingestion or explicit trimming.
- Metrics use minute buckets rather than exact sliding windows, and percentiles are approximate. Usage markers are permanent.
- Redis transactions do not automatically roll back runtime command errors.

## Service management

```bash
# Rebuild the API after code changes
docker compose up -d --build api

# Inspect logs
docker compose logs -f api

# Stop services without removing containers
docker compose stop

# Remove development containers
docker compose down
```

Do not assume container removal preserves development data: the Compose file does not configure a named persistent volume.

## Documentation

- [Project plan](docs/PLAN.md)
- [Requirements coverage](docs/m2/requirements-coverage.md)
- [Requirements](docs/m2/a1-requirements.md)
- [Queries and access patterns](docs/m2/a2-queries.md)
- [Conceptual model](docs/m2/a3-conceptual-model.md)
- [Redis design](docs/m2/a4-redis-design.md)
- [Native Redis queries](scripts/redis_cli/README.md)
- [Experiments](experiments/README.md) and [results](experiments/RESULTS.md)
