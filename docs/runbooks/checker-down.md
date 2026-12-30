# CheckerDown

**What it means:** Prometheus can't reach any copy of the checker. Visitors see an error page.

1. Look at the pods:
   ```bash
   kubectl -n checker get pods
   kubectl -n checker get events --sort-by=.lastTimestamp | tail
   ```
2. Match what you see:
   - `ImagePullBackOff`: the image can't be downloaded. Check that the tag in `k8s/checker/kustomization.yaml` exists.
   - `CrashLoopBackOff`: the app stops at startup. Read `kubectl -n checker logs deploy/checker --previous`.
   - `OOMKilled` in `kubectl -n checker describe pod`: it ran out of memory. Compare the limit with recent changes.
   - `Pending`: the machine is full. Check `kubectl describe node`.
   - No pods at all: check `kubectl -n argocd get applications`.
3. If it began with a deploy, revert that commit on `main`. Argo CD goes back to the old version.

**It is fixed when** https://check.ardisujaya.id opens and the alert clears.
