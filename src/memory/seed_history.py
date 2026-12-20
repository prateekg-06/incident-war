"""CLI seeder for loading INC-2291 demo history and real public post-mortems into Hindsight."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from src.config import get_settings
from src.ingestion.public_datasets import fetch_public_logs, fetch_public_postmortems
from src.memory.hindsight_client import IncidentMemoryClient

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEMO_DIR = PROJECT_ROOT / "data" / "demo_scenario"


async def seed_demo_scenario(
    memory_client: IncidentMemoryClient,
    bank_id: str,
    demo_dir: Path | None = None,
) -> dict[str, Any]:
    """Seed INC-2291 Slack thread, deploy diff, post-mortem, and failed-fix outcome."""
    base = demo_dir or DEMO_DIR
    await memory_client.ensure_bank_setup(bank_id=bank_id, service_name="payments-api")

    slack_data = json.loads((base / "inc_2291_slack.json").read_text(encoding="utf-8"))
    deploy_data = json.loads((base / "inc_2291_deploy.json").read_text(encoding="utf-8"))
    postmortem_md = (base / "inc_2291_postmortem.md").read_text(encoding="utf-8")

    retained_count = 0

    # 1. Deploy v4.11.0 diff
    deploy_text = (
        f"Deploy {deploy_data['version']} ({deploy_data['commit_sha']}) on {deploy_data['service']} "
        f"at {deploy_data['deployed_at']}: {deploy_data['summary']}\n\nDiff:\n{deploy_data['diff']}"
    )
    await memory_client.retain_event(
        bank_id=bank_id,
        content=deploy_text,
        context="deploy-diff",
        timestamp=deploy_data["deployed_at"],
        metadata={"incident_id": "INC-2291", "version": deploy_data["version"]},
        tags=["INC-2291", "deploy"],
        document_id="inc-2291-deploy-v4.11.0",
    )
    retained_count += 1

    # 2. Slack triage messages (grouped into readable chunks; token message retained individually)
    for idx, msg in enumerate(slack_data.get("messages", [])):
        await memory_client.retain_event(
            bank_id=bank_id,
            content=f"[INC-2291 Slack {slack_data['channel']}] {msg['user']}: {msg['text']}",
            context="slack-triage",
            timestamp=msg["ts"],
            metadata={"incident_id": "INC-2291", "author": msg["user"]},
            tags=["INC-2291", "slack"],
            document_id=f"inc-2291-slack-{idx:02d}",
        )
        retained_count += 1

    # 3. Incomplete post-mortem
    await memory_client.retain_event(
        bank_id=bank_id,
        content=postmortem_md,
        context="post-mortem",
        timestamp="2026-08-14T23:30:00Z",
        metadata={"incident_id": "INC-2291", "status": "incomplete"},
        tags=["INC-2291", "post-mortem"],
        document_id="inc-2291-postmortem",
    )
    retained_count += 1

    # 4. Explicit failed-mitigation & proven-fix outcome record
    await memory_client.retain_event(
        bank_id=bank_id,
        content=(
            "INC-2291 Remediation Outcome for payments-api: FAILED MITIGATION — Scaling pods from "
            "6 to 10 (10 x 20 = 200 connections) exceeded PostgreSQL max_connections=150 and caused "
            "FATAL: sorry, too many clients already (100% checkout outage). NEVER scale pods during "
            "database connection pool saturation. PROVEN FIX — Wrap pool.connect() queries in "
            "try { ... } finally { client.release(); } or roll back the leaking release."
        ),
        context="runbook-outcome",
        timestamp="2026-08-14T23:10:00Z",
        metadata={"incident_id": "INC-2291", "outcome": "failed_fix_recorded"},
        tags=["INC-2291", "failed-fix", "runbook-outcome"],
        document_id="inc-2291-outcome",
    )
    retained_count += 1

    verification = await memory_client.recall_incident_context(
        bank_id=bank_id,
        query="connection pool timeout scaling pods client release",
        limit_tokens=2048,
    )

    return {
        "bank_id": bank_id,
        "retained_count": retained_count,
        "verified_recall_count": len(verification.items),
        "redacted_items": [i.text for i in verification.items if i.redacted_markers],
    }


async def seed_public_corpus(
    memory_client: IncidentMemoryClient,
    bank_id: str,
) -> dict[str, Any]:
    """Fetch real public post-mortems (dfds/postmortems) and logs (loghub) and retain them."""
    await memory_client.ensure_bank_setup(
        bank_id=bank_id, service_name="kubernetes-and-cloud-infra"
    )
    postmortems = await fetch_public_postmortems(limit=6)
    logs = await fetch_public_logs(limit=25)

    retained_count = 0
    for pm in postmortems:
        await memory_client.retain_event(
            bank_id=bank_id,
            content=f"# {pm.title}\nSource: {pm.source_url}\n\n{pm.content[:3500]}",
            context="public-postmortem",
            timestamp=pm.fetched_at,
            metadata={"filename": pm.filename, "source": pm.source_url},
            tags=["public-postmortem"],
            document_id=f"public-pm-{pm.filename}",
        )
        retained_count += 1

    if logs:
        await memory_client.retain_event(
            bank_id=bank_id,
            content="Public Linux/System Anomaly Log Sample (logpai/loghub):\n"
            + "\n".join(logs),
            context="public-system-logs",
            metadata={"source": "logpai/loghub"},
            tags=["public-logs"],
            document_id="public-loghub-sample",
        )
        retained_count += 1

    return {
        "bank_id": bank_id,
        "postmortems_ingested": len(postmortems),
        "log_lines_ingested": len(logs),
        "retained_count": retained_count,
    }


async def _main() -> None:
    parser = argparse.ArgumentParser(description="Seed Hindsight incident memory banks.")
    parser.add_argument(
        "--mode",
        choices=["demo", "public", "all"],
        default="all",
        help="Which dataset track to ingest into Hindsight.",
    )
    args = parser.parse_args()

    settings = get_settings()
    client = IncidentMemoryClient(settings=settings)

    summary: dict[str, Any] = {}
    if args.mode in {"demo", "all"}:
        summary["demo"] = await seed_demo_scenario(client, settings.service_bank_id)
    if args.mode in {"public", "all"}:
        summary["public"] = await seed_public_corpus(
            client, settings.public_corpus_bank_id
        )

    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    asyncio.run(_main())
