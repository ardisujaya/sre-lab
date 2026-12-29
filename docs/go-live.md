# Before it goes on the internet

1. **Rent a server.** The recommendation is 2 CPUs and 4 GB of memory, in Singapore. The images already build for x86 and ARM.
2. **Let the server download the image.** Make the repository public, then make the `checker` package public in its settings on GitHub. After that, set the repository variable `AUTO_DEPLOY` to `true` (Settings, Secrets and variables, Actions, Variables). From then on, each change to `checker/` on `main` deploys itself.
3. **Set up the server and the addresses** with [`server/README.md`](../server/README.md). The recommended names are `check.ardisujaya.id` for the tools and `status.ardisujaya.id` for the dashboard.
4. **Send alerts somewhere.** Add a Telegram or email receiver in `k8s/monitoring/alertmanager.yml`. Keep its token in a Kubernetes Secret, never in Git.
5. **Watch it from outside.** If the server dies, the alerts die with it. Use a free outside service to check `https://check.ardisujaya.id/healthz`.
6. **Set the reliability target again.** The first numbers come from a home internet connection. Collect two weeks on the server, then decide if 99.5% within 2 seconds is right.
