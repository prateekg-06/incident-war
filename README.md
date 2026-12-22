# Multi-Agent Incident War Room (`incident-war`)

**AI Agents That Learn From Past Outages — Powered by Hindsight Memory, Band AI Desktop, and Groq.**

When production breaks at 2:07 AM, stateless AI tools fail in two costly ways:
1. **Keyword blind spots:** A new incident shares the same underlying root cause as an outage from four months ago, but with a different file name and stack trace (`refundWebhook.js` instead of `fraudCheck.js`), so naive search misses it completely.
2. **Repeated failed fixes:** Runbooks stay stale while tribal knowledge leaves with senior engineers—causing on-call responders (and stateless AI) to repeat mitigations that previously caused total outages (such as scaling Kubernetes pods when PostgreSQL is already near `max_connections`).

**Incident War Room** solves this with three specialist agents collaborating in a **Band AI** room (`#inc-payments-api`) over an evolving, isolated **Hindsight** memory bank (`svc-payments-api`) enriched with real public production post-mortems (`dfds/postmortems`, `logpai/loghub`) and live git commit diffs.

---

## Architecture

```mermaid
flowchart TD
    A["Live Alert (2:07 AM) / Real Git Repo"] --> B["Band AI Room (#inc-payments-api)"]
    B --> C["@log-investigator"]
    B --> D["@deploy-historian"]
    B --> E["@comms-agent"]

    C <-->|"arecall (4-way hybrid) + Observations"| H["Hindsight Bank (svc-payments-api + k8s-public-postmortems)"]
    D <-->|"arecall + Standing Mental Model"| H
    E <-->|"areflect (Directive-aware)"| H

    C -.->|"Structured JSON + 3-attempt retry"| G["Groq (qwen/qwen3-32b / openai/gpt-oss-120b)"]
    D -.->|"Structured JSON + 3-attempt retry"| G
    E -.->|"Structured JSON + 3-attempt retry"| G

    B --> F["Human Approval Gate (@oncall-human)"]
    F -->|"Approve Rollback + Status Update"| I["Resolution & Auto Post-Mortem"]
    I -->|"aretain + Memory Defense (Redacts Secrets)"| H
```

---

## How Hindsight Memory Is Used

Every Hindsight call uses the native async client (`IncidentMemoryClient` in `src/memory/hindsight_client.py`):

* **Isolated Memory Banks (`acreate_bank`):** `svc-payments-api` isolates PayFlow service incidents, while `k8s-public-postmortems` holds cross-industry public outage write-ups.
* **4-Way Hybrid `arecall`:** Combines Semantic similarity, BM25 keyword search, Entity/Causal graph traversal, and Temporal filtering (`prefer_observations=True`, `include_entities=True`, `include_source_facts=True`) so `INC-2409` matches `INC-2291` even when stack traces differ.
* **Observations & Standing Mental Models (`acreate_mental_model`):** Creates an auto-refreshing `service-reliability-profile` (`refresh_after_consolidation: True`) summarizing fragile code paths, proven fixes, and failed mitigations.
* **Safety Directives (`acreate_directive`):** Registers `block-failed-remediations` (`priority=10`) so `areflect` always warns against scaling pods when DB connections approach `max_connections`.
* **Memory Defense (`aupdate_bank_config`):** Explicitly enables `sensitive_data` redaction on every bank so accidentally pasted credentials (e.g. `ghp_<36 chars>`) are stored as `[REDACTED:github_token]`.
* **Continuous Learning Write-Back (`aretain`):** After human approval (`POST /api/approve`), the generated post-mortem and proven-fix outcome are retained back into Hindsight so future outages are resolved even faster.

---

## How Band AI Desktop Is Used

* **Shared War Room & `@mention` Routing (`src/warroom/band_runner.py`):** Coordinates `@log-investigator`, `@deploy-historian`, and `@comms-agent` inside `#inc-payments-api`, passing findings sequentially and pausing cleanly for `@oncall-human` approval before rollback or status publication.
* **Live Worker (`band-sdk[langgraph]`):** Run `python -m src.warroom.band_runner` with `BAND_API_KEY` and `BAND_AGENT_ID` to connect a persistent `LangGraphAdapter` (`ChatGroq`) agent to Band Desktop rooms alongside Hindsight's built-in MCP server (`/mcp/svc-payments-api/`).
* **Offline / Demo Resilience:** With `BAND_DRY_RUN=true`, `BandRoomDispatcher` captures the exact `@mention` room transcript locally so demos and tests work reliably without external socket dependencies.

---

## Real-World Public Datasets Used

Alongside the curated PayFlow `INC-2291 → INC-2409` 60-second demo scenario (`data/demo_scenario/`), `src/ingestion/public_datasets.py` ingests:
1. **`dfds/postmortems` (GitHub):** Real production Kubernetes and cloud infrastructure post-mortem markdown documents.
2. **`logpai/loghub` (GitHub):** Real Linux/system error log bursts filtered for anomaly/timeout/OOM lines.
3. **Live Git Commit Diffs:** Real `git log -p` / GitHub Commits API patches from any local repository or public `owner/repo` via Tab 2 (`POST /api/triage/real-repo`).

---

## Quickstart

### 1. Prerequisites & Environment
```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
pip install -e .
cp .env.example .env
```

Configure `.env`:
* **Hindsight:** Use **Hindsight Cloud** ([ui.hindsight.ai](https://ui.hindsight.ai) — promo code `MEMHACK1218` for \$50 credits) **or** local Docker:
  ```bash
  docker run -it --name hindsight -p 8888:8888 -p 9999:9999 \
    -e HINDSIGHT_API_LLM_PROVIDER=groq \
    -e HINDSIGHT_API_LLM_API_KEY=$GROQ_API_KEY \
    -v hindsight-data:/home/hindsight/.pg0 \
    images.hindsight.ai/hindsight:latest
  ```
* **Groq:** Add `GROQ_API_KEY` from [groq.com](https://groq.com/) (`qwen/qwen3-32b` or `openai/gpt-oss-120b`).
* **Band AI Desktop (Optional Live Mode):** Install [Band Desktop](https://www.band.ai), set `BAND_API_KEY`, `BAND_AGENT_ID`, and `BAND_DRY_RUN=false`.

### 2. Seed Memory & Run the War Room UI
```bash
# Seed both the PayFlow INC-2291 history and real public post-mortems/logs
python -m src.memory.seed_history --mode all

# Start the FastAPI War Room & Memory Inspector UI
uvicorn src.api.server:app --reload --port 8000
```
Open `http://localhost:8000` in your browser.

*(Optional)* Start the live Band Desktop worker in a second terminal:
```bash
python -m src.warroom.band_runner
```

### 3. Tests & Comparative Evaluation
```bash
# Unit test suite
pytest -m "not live" -v

# Comparative Stateless vs. Hindsight evaluation
python -m scripts.eval_comparison
```
