# MonitorDown

**What it means:** the scheduled checks have stopped. Visitors can still use the checker, but the SLO has no new data, so its alerts can't fire.

1. Look at the pod and its last messages:
   ```bash
   kubectl -n checker get pods -l app=monitor
   kubectl -n checker logs deploy/monitor --tail=50
   ```
2. If it crashes on startup, check `MONITOR_DOMAINS` in `k8s/checker/monitor.yaml`.
3. If it runs but Prometheus can't reach it, check that the `monitor` service has an address:
   ```bash
   kubectl -n checker get endpointslices -l kubernetes.io/service-name=monitor
   ```

**It is fixed when** "Scheduled checks by result" on the dashboard moves again.
