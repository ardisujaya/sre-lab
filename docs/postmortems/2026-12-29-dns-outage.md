# A DNS outage that our monitoring could not see

**Date:** 29 December 2026. **Duration:** 8 minutes. **Status:** the fixes below were tested by repeating the outage, and that repeat found four more problems.

This was a planned failure. I turned off DNS inside the cluster to see whether the alerts would tell me. All of it ran on a laptop, before the site was public, so no visitors were affected. Times are UTC.

## Summary

Every check failed for 8 minutes, and no alert reached Alertmanager while it lasted. The checker reported its own failure correctly. The monitoring did not, because Prometheus used DNS to find the things it had to watch. The cause of the outage also blinded the tools meant to detect it.

## Impact

- Every full check failed with "Our DNS lookup timed out." after about 3 seconds.
- The page itself stayed up. The uptime section disappeared from it without a message.
- The dashboard showed a gap instead of failures. A gap looks like "nothing happened".

## What happened

| Time | Event |
|---|---|
| 15:35:37 | DNS is turned off |
| 15:35:52 | First failed check |
| 15:41:04 | `MonitorDown` fires inside Prometheus |
| 15:41:14 | Prometheus fails to deliver it, because it can't look up Alertmanager |
| 15:43:37 | DNS is turned back on |
| 15:43:51 | First good check |
| 15:44:03 | `ErrorBudgetBurningSlowly` fires, 26 seconds after the repair |

`ErrorBudgetBurningFast`, the alert meant for this case, never fired.

## Why

1. **Prometheus found the monitor by its DNS name.** Without DNS it stopped reading the monitor's numbers. The monitor was counting failures the whole time, but nobody collected them, so the error budget alerts had no data.
2. **Prometheus found Alertmanager by its DNS name too.** The one alert that did fire had nowhere to go.

## What went well

- The checker said "our DNS failed". It did not call the watched sites down.
- `/healthz` doesn't depend on DNS, so Kubernetes did not restart healthy pods. All 2,761 health requests succeeded.
- Checks worked again 14 seconds after the repair, with nobody touching the app.

## What changed, and the second test

Prometheus now gets the addresses of pods and of Alertmanager from Kubernetes itself, which works without DNS. I then repeated the same 8-minute outage.

| | First test | Second test |
|---|---|---|
| `ErrorBudgetBurningFast` | Never fired | Fired after 4 min 28 s |
| Alerts that reached Alertmanager during the outage | 0 | 2, each within about 2 s of firing |
| The dashboard's data afterwards | A gap | The failed checks |
| First good check after the repair | 14 s | 9 s |

`ErrorBudgetBurningSlowly` fired after 1 min 13 s in the second test. That is not a fair result: its 6-hour window probably still held the first outage.

## What the second test found

| Problem | Fix | Tested in an outage |
|---|---|---|
| Grafana was empty during the outage, because it also found Prometheus by name. So did the page. | Prometheus has a fixed address, and both use it | Not yet |
| "Alerts firing" showed a green "No data" while two alerts were firing | It is orange and says "Unknown" when it can't tell | Not yet |
| Our API looked faster during the outage, because quick failures were timed too | Only complete answers are timed | Not yet |
| The page claimed "100% uptime in the last 24 hours" with about 2 hours of data | It says how many hours have data | Not needed |

## Still open

- Alertmanager receives the alerts but does not send them to anyone yet.
- Everything runs on one machine. If it dies, the alerts die with it, so this needs a check from outside.

## What I learned

- **Monitoring must not depend on the thing it watches.** I had tested the alert rules, and they were correct. The path from the data to the alert was not.
- **Missing data needs its own alert.** `MonitorDown` was the only alert that noticed the first outage while it lasted.
- **Repeat the test after the fix.** The first fix worked, and the repeat still found four problems.
