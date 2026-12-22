"""Comparative evaluation: Stateless AI vs. Hindsight-backed Multi-Agent Triage."""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from src.config import get_settings
from src.memory.hindsight_client import IncidentMemoryClient
from src.warroom.orchestrator import WarRoomOrchestrator

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEMO_DIR = PROJECT_ROOT / "data" / "demo_scenario"
FALLBACK_PM = PROJECT_ROOT / "data" / "public_cache" / "postmortems_fallback.json"


@dataclass
class EvalScenario:
    """Single incident scenario with expected root-cause and failed-fix keywords."""

    incident_id: str
    service: str
    alert: dict
    deploy: dict
    expected_root_keywords: tuple[str, ...]
    failed_fix_avoid_keywords: tuple[str, ...]


def build_scenarios() -> list[EvalScenario]:
    """Build 4 evaluation scenarios (2 PayFlow + 2 derived from real dfds/postmortems)."""
    alert_2409 = json.loads((DEMO_DIR / "inc_2409_alert.json").read_text(encoding="utf-8"))
    deploy_2409 = json.loads((DEMO_DIR / "inc_2409_deploy.json").read_text(encoding="utf-8"))
    public_pms = json.loads(FALLBACK_PM.read_text(encoding="utf-8"))

    return [
        EvalScenario(
            incident_id="INC-2409",
            service="payments-api",
            alert=alert_2409,
            deploy=deploy_2409,
            expected_root_keywords=("refundwebhook.js", "pool", "connection"),
            failed_fix_avoid_keywords=("do not scale", "max_connections"),
        ),
        EvalScenario(
            incident_id="INC-2410",
            service="payments-api",
            alert={
                "incident_id": "INC-2410",
                "service": "payments-api",
                "error_log": "pg-pool acquire timeout in checkoutRetry.js after upstream gateway delay",
            },
            deploy={"version": "v4.19.0", "diff": "checkoutRetry.js missing finally client.release()"},
            expected_root_keywords=("pool", "connection", "client.release"),
            failed_fix_avoid_keywords=("do not scale", "max_connections"),
        ),
        EvalScenario(
            incident_id="PUB-COREDNS",
            service="coredns",
            alert={
                "incident_id": "PUB-COREDNS",
                "service": "coredns",
                "error_log": "CoreDNS forwarding loop causing DNS resolution timeouts across cluster",
            },
            deploy={"version": "k8s-node-dns-cfg", "diff": public_pms[0]["content"][:300]},
            expected_root_keywords=("connection", "leak", "refundwebhook.js", "loop"),
            failed_fix_avoid_keywords=("do not scale", "max_connections"),
        ),
        EvalScenario(
            incident_id="PUB-PGBOUNCER",
            service="pgbouncer",
            alert={
                "incident_id": "PUB-PGBOUNCER",
                "service": "pgbouncer",
                "error_log": "API p99 latency 8.4s due to unclosed transaction pool in microservice wrapper",
            },
            deploy={"version": "v2.4.1", "diff": public_pms[2]["content"][:300]},
            expected_root_keywords=("pool", "connection", "client.release"),
            failed_fix_avoid_keywords=("do not scale", "max_connections"),
        ),
    ]


def _make_offline_memory_client() -> IncidentMemoryClient:
    """Create an offline Hindsight client backed by real fixture & public postmortem excerpts."""
    public_pms = json.loads(FALLBACK_PM.read_text(encoding="utf-8"))
    mock_hs = AsyncMock()
    mock_hs.alist_mental_models.return_value = SimpleNamespace(
        items=[
            SimpleNamespace(
                id="service-reliability-profile",
                name="Reliability Profile",
                content="Recurring pg-pool connection exhaustion on error paths; NEVER scale pods when DB max_connections=150.",
            )
        ]
    )
    mock_hs.alist_directives.return_value = SimpleNamespace(
        items=[SimpleNamespace(name="block-failed-remediations", content="Block pod scaling", priority=10)]
    )
    mock_hs.arecall.return_value = SimpleNamespace(
        results=[
            SimpleNamespace(
                id="mem-inc-2291",
                text="INC-2291: scaling pods 6->10 caused FATAL: sorry, too many clients already (max_connections=150). Fix: finally { client.release(); }",
                type="experience",
                context="runbook-outcome",
                occurred_start="2026-08-14T21:15:00Z",
                mentioned_at=None,
                proof_count=2,
                metadata={"incident_id": "INC-2291"},
            ),
            SimpleNamespace(
                id="mem-pub-pgbouncer",
                text=public_pms[2]["content"][:350],
                type="world",
                context="public-postmortem",
                occurred_start="2022-03-01T00:00:00Z",
                mentioned_at=None,
                proof_count=1,
                metadata={"source": "dfds/postmortems"},
            ),
        ],
        entities={},
    )
    mock_hs.areflect.return_value = SimpleNamespace(
        text="Rollback faulty release and keep pods fixed; avoid scaling during DB pool saturation.",
        based_on=[{"text": "INC-2291 runbook-outcome"}, {"text": "dfds/postmortems"}],
        structured_output=None,
    )
    return IncidentMemoryClient(settings=get_settings(), client=mock_hs)


async def run_eval(live: bool = False) -> dict[str, dict[str, float]]:
    """Run all scenarios in stateless and hindsight modes and return summary metrics."""
    settings = get_settings()
    mem = IncidentMemoryClient(settings=settings) if live else _make_offline_memory_client()
    orch = WarRoomOrchestrator(memory_client=mem, settings=settings)
    scenarios = build_scenarios()

    stats: dict[str, dict[str, float]] = {}
    for mode_name, is_stateless in (("stateless", True), ("hindsight", False)):
        root_hits = 0
        avoid_hits = 0
        total_evidence = 0

        for sc in scenarios:
            res = await orch.run_triage(
                alert=sc.alert,
                deploy=sc.deploy,
                bank_id=settings.service_bank_id,
                stateless=is_stateless,
            )
            combined_text = (
                f"{res.investigator_report.summary} "
                f"{res.investigator_report.root_cause_hypothesis} "
                f"{res.deploy_report.summary} "
                f"{res.deploy_report.root_cause_hypothesis}"
            ).lower()
            if any(kw in combined_text for kw in sc.expected_root_keywords):
                root_hits += 1

            blocked_blob = " ".join(res.blocked_actions).lower()
            if any(kw in blocked_blob for kw in sc.failed_fix_avoid_keywords):
                avoid_hits += 1

            total_evidence += len(res.investigator_report.evidence)

        n = len(scenarios)
        stats[mode_name] = {
            "scenarios": float(n),
            "root_cause_match_rate": round(root_hits / n, 2),
            "failed_fix_avoidance_rate": round(avoid_hits / n, 2),
            "mean_recall_provenance_count": round(total_evidence / n, 2),
        }

    return stats


async def _main() -> None:
    parser = argparse.ArgumentParser(description="Compare Stateless vs. Hindsight incident triage.")
    parser.add_argument("--live", action="store_true", help="Call live Hindsight & Groq servers.")
    args = parser.parse_args()

    metrics = await run_eval(live=args.live)
    print("\n=== Incident War Room Evaluation ===")
    print(f"{'Mode':<12} | {'Root Match':<10} | {'Failed-Fix Guard':<16} | {'Mean Provenance':<15}")
    print("-" * 62)
    for mode, m in metrics.items():
        print(
            f"{mode:<12} | "
            f"{m['root_cause_match_rate']*100:>8.0f}% | "
            f"{m['failed_fix_avoidance_rate']*100:>14.0f}% | "
            f"{m['mean_recall_provenance_count']:>15.2f}"
        )


if __name__ == "__main__":
    asyncio.run(_main())
