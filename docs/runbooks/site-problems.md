# SiteDown and CertificateExpiresSoon

**What it means:** a site we watch has a problem. Our checker is fine.

1. Confirm it from outside the cluster:
   ```bash
   curl -sSI https://DOMAIN | head -5
   ```
2. If the site works from there, treat it as our problem: follow [error-budget.md](error-budget.md).
3. If it is really down and it is `ardisujaya.id`, check [GitHub's status](https://www.githubstatus.com), then the last deploy of the site, then its DNS records in Cloudflare.
4. For a certificate, GitHub Pages renews by itself. If fewer than 14 days are left, open the repository's Pages settings and look for a DNS warning.
5. Other people's sites: nothing to fix. Remove the site from `MONITOR_DOMAINS` if it is gone for good.
