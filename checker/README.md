# Domain tools

A full check of a domain (DNS, certificate, website), and single tools: DNS lookup, ping, traceroute, port check, HTTP headers and WHOIS. This is the service that the rest of `sre-lab` runs and monitors.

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

Every push runs the tests and builds the image for ARM and x86. Pushes to `main` publish it as `ghcr.io/ardisujaya/checker:<commit>`, where `<commit>` is the last commit that changed this folder.

## Addresses

| Path | Use |
|---|---|
| `/` | The page |
| `/api/check?domain=example.com` | The same results as JSON |
| `/api/tools/ping?domain=example.com` | One tool. Some need an `option`, such as `port?domain=example.com&option=443` |
| `/api/options` | The tools and their options |
| `/api/status` | Uptime of the watched sites, and the reliability target |
| `/metrics` | Prometheus metrics |
| `/healthz` | Kubernetes health check |

## The monitor

`python -m app.monitor` checks the sites in `MONITOR_DOMAINS` on a schedule, through the API above. It publishes the results as metrics, and Prometheus keeps the history. The page reads that history from `PROMETHEUS_URL`. Without that setting, the page hides the uptime section and still works.

## Metrics

- `checker_checks_total{check, outcome}` counts checks.
- `checker_check_duration_seconds{check}` is a histogram of how long they take.

`outcome` is one of:

- `ok`: the domain looks healthy.
- `problem`: the domain has a fault, such as an expired certificate. We did our job.
- `error`: we could not find out because our side failed. This counts against the reliability target.

The monitor's `monitor_requests_total{result}` feeds the reliability target. `result` is `good`, `slow` (over 2 seconds) or `failed`.

## Design decisions

- **Private addresses are refused.** Visitors choose where this server connects, so without a guard they could use it to reach private services (an attack called SSRF). We resolve the name once, refuse private addresses, and connect to that exact address. Redirects are shown but not followed.
- **A visitor's domain is never a metric label.** Every new domain would create new time series and eventually exhaust Prometheus. The monitor's list is short and fixed, so it can use labels.
- **Our own DNS failures are not blamed on the domain.** "Server failure" can come from either side, so we look up a domain that always works. If that fails too, the fault is ours.
- **The port check takes one port at a time, never a list or a range.** Each visitor gets 20 requests a minute, so this is a poor tool for scanning other people's servers. It also takes an IP address, like the PTR lookup. Private ones are refused, in every spelling we know.
- **WHOIS leaves out the owner's details**, even where a registry shows them.
- **DNSSEC is judged by our DNS resolver, not by our own code.** Checking signatures is easy to get wrong, so we ask a resolver that already does it and read its verdict.
- **Ping and traceroute need the network's help.** Some networks drop their packets or hide the routers. Both networks we tried gave false traceroute results, so our cluster hides it with `DISABLED_TOOLS=traceroute`. The code stays, for networks where it works.
- **The health check doesn't call other servers.** Otherwise someone else's outage would make Kubernetes restart our pods.

