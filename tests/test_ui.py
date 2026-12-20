"""UI smoke tests confirming War Room HTML serves cleanly and wires all API endpoints."""

from fastapi.testclient import TestClient

from src.api.server import create_app
from src.config import Settings
from tests.test_api import _build_test_client


def test_warroom_dashboard_html_and_endpoint_wiring():
    """Verify GET / returns HTTP 200 with Before/After tabs, Real-Repo mode, and Memory Inspector."""
    client, _ = _build_test_client()
    resp = client.get("/")

    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]

    html = resp.text
    for expected_marker in (
        "Multi-Agent Incident War Room",
        "Hindsight Memory Inspector",
        "Band AI Room Transcript",
        "Memory Defense",
        "/health",
        "/api/seed",
        "/api/triage/stateless",
        "/api/triage/hindsight",
        "/api/triage/real-repo",
        "/api/approve",
        "/api/memory/",
    ):
        assert expected_marker in html, f"Missing UI marker: {expected_marker}"
