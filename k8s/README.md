# Run the checker in a local cluster

This runs a one-node k3s cluster in Docker on a Mac. The virtual machine can use at most 4 GB of memory.

## Set up

From the root of the repository:

```bash
brew install colima docker k3d kubectl
colima start --cpu 4 --memory 4 --disk 30

docker build -t checker:local checker
k3d cluster create sre-lab --servers 1 --agents 0 -p "127.0.0.1:8080:80@loadbalancer" --wait
k3d image import checker:local -c sre-lab

kubectl --context k3d-sre-lab apply -f k8s/checker.yaml
kubectl --context k3d-sre-lab -n checker rollout status deployment/checker
```

Open http://localhost:8080.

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
