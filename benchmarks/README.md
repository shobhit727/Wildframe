# Benchmarks

One command, from the repository root (about 45 minutes):

```bash
BENCH_TOOLS=<venv with locust and py-spy>/bin benchmarks/run.sh
```

It starts its own PostgreSQL, Redis, Elasticsearch and Kafka containers (`speed-*`),
its own service processes on `127.20.0.N:8000` with the gateway on
`https://localhost:8743`, seeds them, measures, and writes
`benchmarks/results/<commit>.json`. It does not use or touch the dev stack.
`python benchmarks/stack.py down` removes everything it started.

| Script | Measures |
|---|---|
| `measure.py warm` / `cold` | per route: p50, p95, CPU ms, statements, Redis commands, service requests, bytes |
| `load.py capacity` | highest requests/s per route before p95 passes 300 ms (Locust) |
| `load.py flame` | py-spy recordings of the gateway and five services under the mix |
| `db.py` | EXPLAIN (ANALYZE, BUFFERS) of every statement, index use |
| `micro.py` | token sign/verify, revocation, logging, event publish, password check |
| `startup.py` | start-up time and idle memory per service |
| `web.mjs` | JS bytes, LCP, CLS, input delay in Chromium with a slow-phone profile |

Compare two commits in turns (A, B, A, B) on the same machine: `BENCH_REPO` names the
checkout to run. Prefer CPU ms and counts to latencies; latencies move with whatever
else the machine is doing. Method, noise and limits: [docs/PERFORMANCE.md](../docs/PERFORMANCE.md).
