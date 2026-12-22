"""Tests for the comparative Stateless vs. Hindsight evaluation script."""

import pytest

from scripts.eval_comparison import run_eval


@pytest.mark.asyncio
async def test_eval_comparison_shows_hindsight_advantage():
    """Verify offline comparative eval runs all 4 scenarios and shows clear improvement."""
    metrics = await run_eval(live=False)

    assert metrics["stateless"]["scenarios"] == 4.0
    assert metrics["hindsight"]["scenarios"] == 4.0
    assert metrics["stateless"]["failed_fix_avoidance_rate"] == 0.0
    assert metrics["hindsight"]["failed_fix_avoidance_rate"] == 1.0
    assert metrics["hindsight"]["mean_recall_provenance_count"] > 0.0
    assert metrics["hindsight"]["root_cause_match_rate"] >= metrics["stateless"]["root_cause_match_rate"]
