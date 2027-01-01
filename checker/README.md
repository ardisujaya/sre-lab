# Domain tools

A full check of a domain (DNS, certificate, website), and 18 single tools for websites, DNS, email and IP addresses. This is the service that the rest of `sre-lab` runs and monitors.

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

## Where things are

| File | What it does |
|---|---|
| `app/checks.py` | The full check, and the rules that every tool follows |
| `app/tools/__init__.py` | The list of tools, and what each one needs: a domain, an address or a subnet |
| `app/tools/website.py` | Redirects and timing, SSL, headers, HTTP versions |
| `app/tools/names.py` | DNS lookup, propagation, CAA |
| `app/tools/history.py` | IP history |
| `app/tools/registry.py` | WHOIS and DNSSEC |
| `app/tools/mail.py` | Email health and blocklists |
| `app/tools/network.py` | Ping, traceroute, port check |
| `app/tools/addresses.py` | IP owner, "What is my IP?", subnet calculator |
| `app/static/` | The page, in plain HTML, CSS and JavaScript without a build step |

To add a tool, write one function, add it to the list in `app/tools/__init__.py`, and describe it in `app/static/tools.js`.

Run the tests, which need no internet:

```bash
uv run pytest
```

## Images

Every push runs the tests and builds the image for ARM and x86. Pushes to `main` publish it as `ghcr.io/ardisujaya/checker:<commit>`, where `<commit>` is the last commit that changed this folder.

## Addresses

| Path | Use |
|---|---|
| `/` | The page. `/#dns/example.com/MX` opens a tool with its answer, so results can be shared |
| `/static/<fingerprint>/` | Its files |
| `/api/check?domain=example.com` | The same results as JSON |
| `/api/tools/ping?domain=example.com` | One tool. Some need an `option`, such as `port?domain=example.com&option=443` |
| `/api/options` | The tools, what they need and their options |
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
- `info`: an answer that is neither good nor bad, such as "no MX records". Only the single tools use it.
- `problem`: the domain has a fault, such as an expired certificate or a closed port. We did our job.
- `error`: we could not find out because our side failed. This counts against the reliability target.

The monitor's `monitor_requests_total{result}` feeds the reliability target. `result` is `good`, `slow` (over 2 seconds) or `failed`.

## Design decisions

- **Private addresses are refused.** Visitors choose where this server connects, so without a guard they could use it to reach private services (an attack called SSRF). We resolve the name once, refuse private addresses, and connect to that exact address. The full check shows redirects without following them. The redirect tool follows them itself, one step at a time, and checks the address again at every step.
- **A visitor's domain is never a metric label.** Every new domain would create new time series and eventually exhaust Prometheus. The monitor's list is short and fixed, so it can use labels.
- **Our own DNS failures are not blamed on the domain.** "Server failure" can come from either side, so we look up a domain that always works. If that fails too, the fault is ours.
- **Blocklists have to prove that they answer us.** Many refuse questions that come through a public DNS service, and a refusal can look like "not listed". Every list must contain the address 127.0.0.2 for testing, so we ask for that too. Without it we say "we can't tell".
- **Spamhaus is not one of the blocklists.** It refuses questions that come through a public DNS service, and our server uses two (1.1.1.1 and 8.8.8.8), so every domain got the same "can't tell". Its free key is meant for people who filter email on their own mail server. [The terms](https://www.spamhaus.com/terms-of-use-fair-use-policy-for-free-data-query-service/) say nothing that allows a public lookup site.
- **HTTP/3 is tested without an HTTP/3 library.** We send a hello in a version that doesn't exist. A server that speaks QUIC, which HTTP/3 runs on, answers with the versions it knows.
- **DNS propagation compares with the domain's own server**, which always has the newest records. A different answer is not called a fault, because large sites give each region its own address.
- **IP history comes from someone else's records.** DNS only knows the present. The past comes from passive DNS: sensors that write down the DNS answers they see. We ask [mnemonic's public API](https://docs.mnemonic.no/api/services/pdns/01-public_api.html), because it is free, needs no key, and publishes the records as "TLP white", which means they may be shared. The visitor's domain is sent to mnemonic.
- **The history source has a limit, so we remember its answers.** It allows 10 questions a minute and 1000 a day. Each pod keeps an answer for a day, and after a refusal it waits as long as the source asks. A refusal counts as our error, not as "no history".
- **"What is my IP?" trusts the `CF-Connecting-IP` header.** Only Cloudflare can reach the server, and it always sets that header itself.
- **Static files have a fingerprint in their address.** Browsers and Cloudflare can keep them forever, and a deploy still shows the new page at once.
- **The port check takes one port at a time, never a list or a range.** Each visitor gets 20 requests a minute, so this is a poor tool for scanning other people's servers. It also takes an IP address, like the PTR lookup. Private ones are refused, in every spelling we know.
- **WHOIS leaves out the owner's details**, even where a registry shows them.
- **DNSSEC is judged by our DNS resolver, not by our own code.** Checking signatures is easy to get wrong, so we ask a resolver that already does it and read its verdict.
- **Ping and traceroute need the network's help.** Some networks drop their packets or hide the routers. Both networks we tried gave false traceroute results, so our cluster hides it with `DISABLED_TOOLS=traceroute`. The code stays, for networks where it works.
- **The health check doesn't call other servers.** Otherwise someone else's outage would make Kubernetes restart our pods.

