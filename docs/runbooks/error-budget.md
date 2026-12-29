# ErrorBudgetBurningFast and ErrorBudgetBurningSlowly

**What it means:** too many scheduled checks fail or take longer than 2 seconds. Visitors see "Couldn't check" or wait too long.

1. Open the [dashboard](http://localhost:8080/grafana/d/checker). In "Scheduled checks by result", see whether checks are **failed** or **slow**.
2. If they are **slow**, "Slowest 5% by check and tool" shows which check is slow. If "Watched sites: response time" rises for one site only, that site is the cause.
3. If they **failed**, test DNS first. All three checks depend on it:
   ```bash
   kubectl -n kube-system get pods -l k8s-app=kube-dns
   kubectl -n kube-system logs -l k8s-app=kube-dns --tail=20
   ```
   - No pods: `kubectl -n kube-system scale deployment/coredns --replicas=1`
   - Timeouts to an upstream server: the machine's own network or DNS is broken.
4. If DNS is fine, read what our API says:
   ```bash
   kubectl -n checker logs deploy/monitor --tail=20
   kubectl -n checker logs deploy/checker --tail=50
   ```

**It is fixed when** the 5-minute burn rate is below 1. The alert clears by itself soon after.
