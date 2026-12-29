# sre-lab

A small website that I run the way a production service is run. The website is simple on purpose. The point is everything around it: automatic deploys, a reliability target, alerts, runbooks, and failures I caused and wrote up.

**The website:** tools that help find out why a site isn't working: a full check of DNS, certificate and website, plus DNS lookup, ping, traceroute, port check, HTTP headers and WHOIS. It also watches a few sites and shows their uptime.

## How it fits together

```mermaid
flowchart LR
  visitor([Visitor]) --> traefik[Traefik<br>rate limit]
  traefik --> checker[Checker<br>2 copies]
  traefik --> grafana[Grafana]
  checker --> internet([Any public website])
  monitor[Monitor<br>every 30 s] --> checker
  prometheus[(Prometheus)] -- reads metrics --> checker
  prometheus -- reads metrics --> monitor
  checker -- uptime history --> prometheus
  grafana --> prometheus
  prometheus -- alerts --> alertmanager[Alertmanager]
  github[GitHub] -- Argo CD --> cluster{{Kubernetes cluster}}
```

## The reliability target

**99.5% of scheduled checks get a complete answer within 2 seconds, over 28 days.**

- The monitor asks the checker the same way a visitor does, so this measures what a visitor gets from the full check. The other tools are not part of the target.
- A site that is down does not count against us. We did our job by reporting it.
- The other 0.5% is the error budget. Alerts fire when it is being used up too fast, not when a CPU is busy.

## Where things are

| Folder | What is in it |
|---|---|
| [`checker/`](checker) | The website, its API and the monitor, in Python |
| [`k8s/`](k8s) | Everything that runs in the cluster, and how to set it up |
| [`server/`](server) | Setup of the public server, not in use yet |
| [`docs/runbooks/`](docs/runbooks) | What to do for each alert |
| [`docs/postmortems/`](docs/postmortems) | What broke, why, and what changed |
| [`docs/go-live.md`](docs/go-live.md) | What is left before it goes on the internet |

## What it can't do yet

- The cluster has one machine. It survives losing a copy of the checker, but not losing the machine.
- Alerts are visible in Alertmanager, but nobody gets a message yet.
