# Run everything in a local cluster

This runs a one-node k3s cluster in Docker on a Mac. The virtual machine can use at most 4 GB of memory.

## 1. Create the cluster

```bash
brew install colima docker k3d kubectl
colima start --cpu 4 --memory 4 --disk 30
k3d cluster create sre-lab --servers 1 --agents 0 -p "127.0.0.1:8080:80@loadbalancer" --wait
```

## 2. Load the image

The image on GitHub is private for now, so build it and copy it in. The tag must match `newTag` in `checker/kustomization.yaml`. From the root of the repository:

```bash
TAG=$(git log -1 --format=%H -- checker)
docker build -t ghcr.io/ardisujaya/checker:$TAG checker
k3d image import ghcr.io/ardisujaya/checker:$TAG -c sre-lab
```

## 3. Install Argo CD

Argo CD keeps the cluster the same as the `main` branch. This is the version without a web page, which uses less memory.

```bash
kubectl create namespace argocd
kubectl apply -n argocd --server-side -f https://raw.githubusercontent.com/argoproj/argo-cd/v3.6.7/manifests/core-install.yaml
```

While the repository is private, Argo CD needs a read-only key. Create one, and add the public half under Settings, Deploy keys on GitHub, without write access:

```bash
ssh-keygen -t ed25519 -N "" -f ~/.ssh/sre-lab-deploy
kubectl -n argocd create secret generic repo-sre-lab --from-literal=type=git \
  --from-literal=url=git@github.com:ardisujaya/sre-lab.git --from-file=sshPrivateKey=$HOME/.ssh/sre-lab-deploy
kubectl -n argocd label secret repo-sre-lab argocd.argoproj.io/secret-type=repository
```

Then hand over to Argo CD:

```bash
kubectl apply -f k8s/argocd/apps.yaml
kubectl -n argocd get applications -w
```

Both applications should become `Synced` and `Healthy`. Open http://localhost:8080 for the site and http://localhost:8080/grafana/d/checker for the dashboard.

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

On 29 December 2026, one of the two pods was deleted during 30 seconds of requests to `/healthz`, at 5 requests a second.

| Measure | Result |
|---|---|
| Requests that succeeded | 150 of 150 |
| Slowest request | 12 ms |
| Replacement pod ready after | 6.3 seconds |

This shows that losing one pod is survivable at low traffic. It says nothing about losing the machine, because the cluster has one node.
