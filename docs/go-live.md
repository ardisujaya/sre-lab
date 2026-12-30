# After going live

The site went live on 30 December 2026.

1. **Repeat the DNS outage** on the server, at a planned time. It proves the last fixes in the [postmortem](postmortems/2026-12-29-dns-outage.md).
2. **Set the reliability target again.** The first numbers came from a home internet connection. Collect two weeks on the server, then decide if 99.5% within 2 seconds is right.

## Moving to another server

Run [`server/`](../server/README.md) from the start. Everything comes from this repository, except:

- **Secrets:** the SSH key, the Cloudflare tunnel token, and the Telegram bot token.
- **Your own address** for the SSH rule, in `server/inventory.ini`.
- **The history in Prometheus.** Without a copy, uptime and the error budget start again.
