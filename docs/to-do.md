RedisPulse — To-do
Remaining work
- [x] Fix: Average latency -> P95/median/etc (added p50/p95/p99, on-demand from the Search index; see a4-redis-design.md §5.2.1 and §5.6)
- [x] Native Redis queries: Add reproducible Redis CLI scripts covering Q1–Q11, including search, projection, and aggregation.
- [-] Web UI: Build a minimal dashboard using the existing FastAPI endpoints (models, versions, events, metrics, comparisons).
- [ ] Continuous replay: Extend the simulator to ingest events progressively, with configurable rate and a clear stop mechanism.
- [x] Experiments: Benchmark selected Redis trade-offs (e.g., Streams vs Search for recent events; pre-aggregated metrics vs on-demand aggregation). Record methodology and results.
- [ ] Reproducibility: Verify Docker setup, initialization, ingestion, test commands, and README from a clean environment.
- [ ] Deliverables: Prepare the short report, demo video, and presentation.
Current state
- Redis data layer, FastAPI, batch ingestion, and projection implemented.
- Minimal automated test suite: 25 tests (29 cases) passing; edge-case fixes complete.
- Avoid changing Q10 comparison output unless requirements change.