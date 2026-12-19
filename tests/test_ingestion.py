"""Tests for public dataset fetchers and curated PayFlow demo fixtures."""

import json
import re
from pathlib import Path

import httpx
import pytest

from src.ingestion.public_datasets import (
    fetch_public_logs,
    fetch_public_postmortems,
    fetch_repo_commits,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEMO_DIR = PROJECT_ROOT / "data" / "demo_scenario"


@pytest.mark.asyncio
async def test_fetch_public_postmortems_success_and_cache(tmp_path):
    """Verify dfds/postmortems GitHub listing + markdown download and caching."""
    listing_payload = [
        {"name": "README.md", "type": "file", "download_url": "https://example.com/README.md"},
        {
            "name": "2024-01-k8s-dns.md",
            "type": "file",
            "download_url": "https://raw.example.com/2024-01-k8s-dns.md",
            "html_url": "https://github.com/dfds/postmortems/blob/main/2024-01-k8s-dns.md",
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if "contents" in str(request.url):
            return httpx.Response(200, json=listing_payload)
        return httpx.Response(200, text="# K8s DNS Incident\n\nRoot cause details.")

    transport = httpx.MockTransport(handler)
    results = await fetch_public_postmortems(limit=3, cache_dir=tmp_path, transport=transport)

    assert len(results) == 1
    assert results[0].title == "K8s DNS Incident"
    assert (tmp_path / "postmortems.json").exists()


@pytest.mark.asyncio
async def test_fetch_public_postmortems_falls_back_on_http_error(tmp_path):
    """Verify offline fallback works when GitHub returns 403/rate-limit."""
    fallback = tmp_path / "postmortems_fallback.json"
    fallback.write_text(
        json.dumps(
            [
                {
                    "filename": "fallback.md",
                    "title": "Fallback Incident",
                    "content": "Details",
                    "source_url": "https://github.com/dfds/postmortems",
                    "fetched_at": "2026-12-16T00:00:00+00:00",
                }
            ]
        ),
        encoding="utf-8",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "rate limit exceeded"})

    results = await fetch_public_postmortems(
        limit=2, cache_dir=tmp_path, transport=httpx.MockTransport(handler)
    )
    assert len(results) == 1
    assert results[0].title == "Fallback Incident"


@pytest.mark.asyncio
async def test_fetch_public_logs_filters_error_lines(tmp_path):
    """Verify loghub fetcher filters only error/failure lines."""
    sample_log = "\n".join(
        [
            "Jun 14 15:16:00 combo systemd: Started session 1.",
            "Jun 14 15:16:05 combo kernel: Out of memory: Kill process 101",
            "Jun 14 15:16:09 combo postgres: FATAL connection timeout on port 5432",
        ]
    )
    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=sample_log))
    lines = await fetch_public_logs(limit=10, cache_dir=tmp_path, transport=transport)

    assert len(lines) == 2
    assert any("Out of memory" in line for line in lines)


@pytest.mark.asyncio
async def test_fetch_repo_commits_reads_local_git_repo():
    """Verify real git log extraction works against the local incident-war repo."""
    commits = await fetch_repo_commits(str(PROJECT_ROOT), limit=2)
    assert len(commits) >= 1
    assert commits[0].sha
    assert commits[0].message


def test_demo_scenario_fixtures_are_valid_and_consistent():
    """Verify INC-2291 and INC-2409 fixtures contain required Memory Defense & scenario details."""
    slack = json.loads((DEMO_DIR / "inc_2291_slack.json").read_text(encoding="utf-8"))
    deploy_2291 = json.loads((DEMO_DIR / "inc_2291_deploy.json").read_text(encoding="utf-8"))
    alert_2409 = json.loads((DEMO_DIR / "inc_2409_alert.json").read_text(encoding="utf-8"))
    deploy_2409 = json.loads((DEMO_DIR / "inc_2409_deploy.json").read_text(encoding="utf-8"))
    postmortem = (DEMO_DIR / "inc_2291_postmortem.md").read_text(encoding="utf-8")

    slack_blob = json.dumps(slack)
    assert re.search(r"ghp_[A-Za-z0-9]{36}", slack_blob), "Expected exact 36-char ghp_ token"
    assert "too many clients already" in slack_blob
    assert "client.release()" in slack_blob
    assert "fraudCheck.js" in deploy_2291["diff"]
    assert "refundWebhook.js" in alert_2409["error_log"]
    assert "fraudCheck" not in alert_2409["error_log"]
    assert "return res.status(401)" in deploy_2409["diff"]
    assert "INC-2291" in postmortem
