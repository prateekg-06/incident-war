# 60-Second Hackathon Demo Script

## Setup Before Presenting
1. Start Hindsight (Cloud or Docker on `:8888`) and FastAPI (`uvicorn src.api.server:app --port 8000`).
2. Open `http://localhost:8000`.
3. Click **Seed PayFlow Demo** (and optionally **Ingest Public Post-Mortems**) so the Memory Inspector shows `INC-2291` and `[REDACTED:github_token]`.

---

## Script (60 Seconds)

* **0:00–0:15 | The Problem:**
  *"It's 2:07 AM. PayFlow's `payments-api` p99 latency spikes to 6.8 seconds with a timeout in `refundWebhook.js`. Four months ago, the exact same connection-pool leak happened in `fraudCheck.js`—but Rahul left the team, the post-mortem is half-finished, and keyword search finds nothing."*

* **0:15–0:30 | Before (Stateless AI):**
  Click **Run Stateless AI (Before)**.
  *"Without memory, a standard AI suggests scaling Kubernetes pods from 6 to 10. That's catastrophic—last time, scaling pushed connections to 200 against Postgres's limit of 150 and caused a 100% checkout outage."*

* **0:30–0:50 | After (Hindsight + Band War Room):**
  Click **Run Hindsight + Band (After)**.
  *"With Hindsight memory and Band AI, three specialist agents coordinate in `#inc-payments-api`. `@log-investigator` recalls `INC-2291` even with a different stack trace and triggers a red **BLOCKED FAILED FIX** warning against pod scaling. `@deploy-historian` inspects `v4.18.0` and pinpoints the early `return` leaking connections in `refundWebhook.js`. `@comms-agent` uses `reflect` to draft a clean status-page update—and look at the Memory Inspector on the right: Memory Defense automatically redacted a leaked GitHub token as `[REDACTED:github_token]`."*

* **0:50–1:00 | Approval & Learning Write-Back:**
  Click **Approve Rollback & Retain Post-Mortem**.
  *"Band pauses at the human approval gate. Once the on-call engineer approves, the rollback completes and `INC-2409` is written back into Hindsight—so the system gets smarter with every outage."*
