# After going live

The site went live on 30 December 2026.

1. **Send alerts somewhere.** Add a Telegram or email receiver in `k8s/monitoring/alertmanager.yml`. Keep its token in a Kubernetes Secret, never in Git.
2. **Watch it from outside.** If the server dies, the alerts die with it. Use a free outside service to check `https://check.ardisujaya.id/healthz`.
3. **Set the reliability target again.** The first numbers came from a home internet connection. Collect two weeks on the server, then decide if 99.5% within 2 seconds is right.

## Moving to another server

Run [`server/`](../server/README.md) from the start. Everything comes from this repository, except:

- **Secrets:** the SSH key, and the Cloudflare tunnel token.
- **Your own address** for the SSH rule, in `server/inventory.ini`.
- **The history in Prometheus.** Without a copy, uptime and the error budget start again.
