# Before it goes on the internet

1. **Rent a server.** About 2 CPUs and 4 GB of memory is enough. The images already build for x86 and ARM. Install k3s there and follow [`k8s/README.md`](../k8s/README.md) from "Install Argo CD".
2. **Let the cluster download the image.** Make the repository public, then make the `checker` package public in its settings on GitHub. After that, set the repository variable `AUTO_DEPLOY` to `true` (Settings, Secrets and variables, Actions, Variables). From then on, each change to `checker/` on `main` deploys itself.
3. **Point `check.ardisujaya.id` at the server** in Cloudflare, with the proxy on, and let Cloudflare handle HTTPS.
4. **Rate-limit by the real visitor.** Behind Cloudflare, every visitor seems to come from Cloudflare's addresses, so they would share one limit. Tell Traefik to trust the `X-Forwarded-For` header from [Cloudflare's ranges](https://www.cloudflare.com/ips/) only, and add `sourceCriterion.ipStrategy.depth: 1` to the `rate-limit` middleware. Block all other traffic to the server, or visitors could fake that header.
5. **Send alerts somewhere.** Add a Telegram or email receiver in `k8s/monitoring/alertmanager.yml`. Keep its token in a Kubernetes Secret, never in Git.
6. **Watch it from outside.** If the server dies, the alerts die with it. Use a free outside service to check `https://check.ardisujaya.id/healthz`.
7. **Set the reliability target again.** The first numbers come from a home internet connection. Collect two weeks on the server, then decide if 99.5% within 2 seconds is right.
