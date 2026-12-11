# Private inference monitoring

`compose.monitoring.yaml` adds Prometheus, Grafana, Node Exporter, and cAdvisor to the existing Compose gateway. The overlay is opt-in. Grafana listens on `127.0.0.1:3000` and requires authentication. Prometheus and both exporters have no published ports and use an internal Docker network. The gateway metrics endpoint is disabled in base Compose and requires a separate bearer credential when enabled.

## Local configuration

Set `GATEWAY_METRICS_SECRET_FILE` and `GRAFANA_ADMIN_SECRET_FILE` to absolute paths outside the repository. Use two different, randomly generated secrets. The gateway token must have 32–256 printable ASCII bytes with no whitespace. The files need to be readable by the corresponding containers. Restrict access to them on the host. Grafana uses its file to initialize the admin password on a new Grafana data volume. For an existing Grafana database, manage the password inside Grafana.

With the gateway's usual database settings configured in a local environment, run:

```sh
docker compose -f compose.yaml -f compose.monitoring.yaml config -q
docker compose -f compose.yaml -f compose.monitoring.yaml up -d
```

In Grafana, open the **Inference Workbench** folder for **Gateway inference** and **Linux host and containers**. Prometheus defaults to seven days of retention, capped at 1 GB of TSDB blocks. Leave the Grafana binding on loopback. Keep the gateway's `/internal/metrics` path outside public ingress.

## Metric provenance

| Panels | Source and interpretation |
| --- | --- |
| HTTP requests | Gateway ASGI middleware counts completed HTTP handlers and measures time through response delivery. Labels use a fixed operation list and HTTP status classes. An SSE response can have HTTP 200 and a separate failed inference outcome. |
| Billable outcomes, latency, and TTFT | The worker observes finalized usage events after their database commit. Latency uses the gateway measurement from Milestone 5. TTFT exists only when a visible streamed delta was measured. Quantiles are histogram estimates. Recovery performed by the separate CLI appears in the usage ledger. |
| Reported tokens, reservations, and cache | Reservations are counted at billable admission. Reported input, output, and cached input come from validated successful provider usage. Reservations and provider measurements cover different populations. Use the usage ledger for charged totals and accounting. |
| Occupied slots | A PostgreSQL read counts unreleased slots, including uncertain requests. Dashboards take the maximum across gateway instances that query the same ledger. A failed capacity collection sets its health gauge to zero and omits the occupied-slot series. |
| Linux host | Node Exporter reads host CPU counters, available memory, and load averages. On Docker Desktop these are Linux VM metrics. [Node Exporter documentation](https://github.com/prometheus/node_exporter) |
| Containers | cAdvisor reads Linux Docker cgroups for CPU usage and memory working set. Prometheus retains the selected metric families and only Docker cgroup labels, without Docker socket access. IDs change when containers are recreated. [cAdvisor runtime options](https://github.com/google/cadvisor/blob/master/docs/runtime_options.md) |

Gateway counters are per worker and reset on process restart. The supplied gateway uses one Uvicorn worker. If you add replicas, scrape each worker instance separately. Identity, model IDs, URLs, payloads, and credentials are excluded from gateway metric labels. Host and container resource measurements aggregate workloads and cannot attribute CPU or memory to an individual inference request.
