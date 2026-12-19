# Post-Mortem Draft: INC-2291 (INCOMPLETE — 40% Complete)

- **Service:** `payments-api` (PayFlow Checkout)
- **Date:** 2026-08-14
- **Duration:** 2 hours 40 minutes
- **Severity:** SEV-1 (100% checkout outage for 18 minutes during failed mitigation)
- **Lead Responder:** Rahul (left team in October 2026)

## Summary
Checkout latency spiked from 180ms to 9.0s following release `v4.11.0`. Initial attempt to mitigate by scaling Kubernetes replicas from 6 to 10 caused a full PostgreSQL outage (`FATAL: sorry, too many clients already`).

## Root Cause (Partial Notes)
- `fraudCheck.js` acquired a PostgreSQL client via `pool.connect()` and failed to release it on vendor timeout error paths.
- _TODO: Document exact pg-pool lifecycle audit across all webhook and checkout routes._

## What Went Wrong
- Runbook RB-04 blindly recommended scaling pods on high latency.
- _TODO: Update RB-04 with DB connection math (pods x 20 must remain < 150)._

## Action Items
- [x] Ship hotfix `v4.11.1` with `finally { client.release(); }` in `fraudCheck.js`
- [ ] Update RB-04 runbook warning against scaling pods during pool exhaustion
- [ ] Add ESLint rule / wrapper for `pool.connect()`
