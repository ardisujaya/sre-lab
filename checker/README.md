# Domain checker

Type a domain and see its DNS records, when its certificate expires, and whether its site answers. This is the service that the rest of `sre-lab` runs and monitors.

## Run it

```bash
brew install uv
uv run uvicorn app.main:app --port 8080 --reload
```

Open http://localhost:8080. `uv` installs the right Python and packages on the first run.

If you see `address already in use`, the k3d cluster has port 8080. Use `--port 8081`, or run `k3d cluster stop sre-lab` first.

With Docker:

```bash
docker build -t checker .
docker run --rm -p 8080:8080 checker
```

Run the tests, which need no internet:

```bash
uv run pytest
```

## Images

Every push runs the tests and builds the image for ARM and x86. Pushes to `main` publish it as `ghcr.io/ardisujaya/checker:<commit>`.

## Addresses

| Path | Use |
|---|---|
| `/` | The page |
| `/api/check?domain=example.com` | The same results as JSON |
| `/metrics` | Prometheus metrics |
| `/healthz` | Kubernetes health check |

## Metrics

- `checker_checks_total{check, outcome}` counts checks.
- `checker_check_duration_seconds{check}` is a histogram of how long they take.

`outcome` is one of:

- `ok`: the domain looks healthy.
- `problem`: the domain has a fault, such as an expired certificate. We did our job.
- `error`: we could not find out because our side failed. **Only this counts against the SLO.**

The share of checks that worked over the last hour:

```promql
1 - sum(rate(checker_checks_total{outcome="error"}[1h])) / sum(rate(checker_checks_total[1h]))
```

## Design decisions

- **Private addresses are refused.** Visitors choose where this server connects, so without a guard they could use it to reach private services (an attack called SSRF). We resolve the name once, refuse private addresses, and connect to that exact address. Redirects are shown but not followed.
- **The domain is never a metric label.** Every new domain would create new time series and eventually exhaust Prometheus.
- **The health check doesn't call other servers.** Otherwise someone else's outage would make Kubernetes restart our pods.

## Before it goes public

- Add rate limiting, so nobody can use it to flood other sites.
- Keep `/metrics` off the public ingress.
