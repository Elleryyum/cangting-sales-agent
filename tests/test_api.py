"""API route, SSE streaming, and rate-limiter tests."""

from __future__ import annotations

import json
from fastapi.testclient import TestClient

from app.config import Settings
from app.data.scenarios import SCENARIOS
from app.main import create_app
from app.models import (
    AgentReport,
    AuditStageOutput,
    PlanStageOutput,
    VerificationSummary,
)


def _dummy_report(scenario_id: str = "C") -> AgentReport:
    return AgentReport(
        scenario_id=scenario_id,
        mode="agent_harness",
        model_used="deepseek-chat",
        total_latency_ms=1234,
        audit=AuditStageOutput(executive_summary="测试摘要"),
        plan=PlanStageOutput(),
        verification=VerificationSummary(),
    )


def test_healthz_and_scenarios():
    client = TestClient(create_app(Settings(deepseek_api_key="sk-test")))
    resp = client.get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["has_server_key"] is True

    sc = client.get("/api/scenarios")
    assert sc.status_code == 200
    ids = [s["scenario_id"] for s in sc.json()["scenarios"]]
    assert ids == ["C", "B", "A"]


def test_sse_stream_emits_events_and_headers(monkeypatch):
    async def fake_harness(visit_input, settings, *, api_key_override=None, on_event=None, is_disconnected=None, client=None):
        if on_event:
            await on_event("trace", {"step": "stage1", "kind": "stage_start", "title": "开始", "detail": "", "latency_ms": 0, "meta": {}})
            await on_event("stage_partial", {"stage": "audit", "payload": {"executive_summary": "首屏摘要"}})
        return _dummy_report(visit_input.scenario_id)

    monkeypatch.setattr("app.main.run_agent_harness", fake_harness)
    client = TestClient(create_app(Settings(deepseek_api_key="sk-test")))
    s = SCENARIOS["C"]
    payload = {
        "visit_input": {
            "scenario_id": "C",
            "scenario_title": s["scenario_title"],
            "visit_date": "2026-12-22",
            "crm_card": s["crm_card"],
            "transcript": s["transcript"],
            "sales_notes": s["sales_notes"],
            "wechat_messages": s["wechat_messages"],
        },
        "mode": "agent_harness",
    }
    resp = client.post("/api/analyze/stream", json=payload)
    assert resp.status_code == 200
    assert resp.headers.get("x-accel-buffering") == "no"
    assert "text/event-stream" in resp.headers.get("content-type", "")
    text = resp.text
    assert "event: trace\n" in text
    assert "event: stage_partial\n" in text
    assert "event: report\n" in text
    assert "event: done\n" in text


def test_rate_limiter_enforces_daily_cap_and_allows_key_override(monkeypatch):
    async def fake_harness(visit_input, settings, *, api_key_override=None, on_event=None, is_disconnected=None, client=None):
        return _dummy_report(visit_input.scenario_id)

    monkeypatch.setattr("app.main.run_agent_harness", fake_harness)
    app = create_app(Settings(deepseek_api_key="sk-test", rate_limit_per_ip_per_hour=10, daily_global_limit=1))
    client = TestClient(app)
    s = SCENARIOS["C"]
    base_payload = {
        "visit_input": {
            "scenario_id": "C",
            "scenario_title": s["scenario_title"],
            "visit_date": "2026-12-22",
            "crm_card": s["crm_card"],
            "transcript": s["transcript"],
        }
    }
    # 1st call succeeds using server key
    r1 = client.post("/api/analyze/stream", json=base_payload)
    assert "event: report\n" in r1.text
    # 2nd call without override hits daily_global_limit=1
    r2 = client.post("/api/analyze/stream", json=base_payload)
    assert "RATE_LIMITED" in r2.text
    # 3rd call WITH user api_key_override bypasses global daily limit
    r3 = client.post("/api/analyze/stream", json={**base_payload, "api_key_override": "sk-user-key-123456"})
    assert "event: report\n" in r3.text
    assert "sk-user-key-123456" not in r3.text
