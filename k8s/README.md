# Run everything in a cluster

The public server is set up with [`server/`](../server/README.md) and then continues at step 2. To try it on a Mac, start at step 1. That runs a one-node k3s cluster in Docker on a Mac. The virtual machine can use at most 4 GB of memory.

## 1. Create a local cluster

```bash
brew install colima docker k3d kubectl
colima start --cpu 4 --memory 4 --disk 30
k3d cluster create sre-lab --servers 1 --agents 0 -p "127.0.0.1:8080:80@loadbalancer" --wait
```

## 2. Install Argo CD

Argo CD keeps the cluster the same as the `main` branch. This is the version without a web page, which uses less memory.

```bash
kubectl create namespace argocd
kubectl apply -n argocd --server-side -f https://raw.githubusercontent.com/argoproj/argo-cd/v3.6.7/manifests/core-install.yaml
```

Then hand over to Argo CD:

```bash
kubectl apply -f k8s/argocd/apps.yaml
kubectl -n argocd get applications -w
```

Both applications should become `Synced` and `Healthy`. The cluster downloads the code and the image from GitHub by itself. On a Mac, open http://localhost:8080 for the site and http://localhost:8080/grafana/d/checker for the dashboard.

## See the alerts

```bash
kubectl -n monitoring port-forward svc/alertmanager 9093
```

Open http://localhost:9093.

## Stop and start

```bash
k3d cluster stop sre-lab && colima stop
colima start && k3d cluster start sre-lab
```

## Test: lose one pod

This was measured on the Mac. On 29 December 2026, one of the two pods was deleted during 30 seconds of requests to `/healthz`, at 5 requests a second.

| Measure | Result |
|---|---|
| Requests that succeeded | 150 of 150 |
| Slowest request | 12 ms |
| Replacement pod ready after | 6.3 seconds |

This shows that losing one pod is survivable at low traffic. It says nothing about losing the machine, because the cluster has one node.
