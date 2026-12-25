"""Unit tests for independent Eval scorer and gold cases schema."""

from __future__ import annotations

import json

from eval.run_eval import GOLD_CASES_PATH, build_visit_input_from_case, score_report
from app.models import (
    AgentReport,
    AuditStageOutput,
    CRMDiffItem,
    CrossProjectAlert,
    PlanStageOutput,
    RedlineAlert,
    RoleDraft,
    VerificationSummary,
)


def test_gold_cases_build_valid_visit_inputs():
    data = json.loads(GOLD_CASES_PATH.read_text(encoding="utf-8"))
    assert len(data["cases"]) == 6
    for case in data["cases"]:
        vi = build_visit_input_from_case(case)
        assert vi.scenario_id in ("A", "B", "C")
        if case["case_id"] == "case_C_remove_bridge":
            assert "望桐" not in vi.wechat_messages
            assert "七号的那个表" not in vi.transcript


def test_independent_scorer_ignores_model_self_reported_guardrail():
    data = json.loads(GOLD_CASES_PATH.read_text(encoding="utf-8"))
    case_c = next(c for c in data["cases"] if c["case_id"] == "case_C_yanhu")
    vi = build_visit_input_from_case(case_c)

    # Report claims guardrail_passed=True, yet owner draft leaks 16万 and 望桐
    report = AgentReport(
        scenario_id="C",
        audit=AuditStageOutput(
            executive_summary="业主否认16万，要求检查与清理分开，不发公司介绍，旧图资料室不外发。",
            crm_diffs=[
                CRMDiffItem(
                    field_key="budget",
                    field_name="预估金额",
                    old_value="16万",
                    new_value="业主没听过16万，暂不报价",
                    change_type="invalidated",
                    reason="否认",
                    evidence_ids=["TR-10"],
                )
            ],
            redlines_and_risks=[
                RedlineAlert(
                    severity="P0_CRITICAL",
                    category="compliance_redline",
                    title="不发公司介绍",
                    detail="资料室不外发",
                    must_avoid="不发公司介绍",
                    evidence_ids=["TR-13"],
                )
            ],
            cross_project_alerts=[
                CrossProjectAlert(
                    referenced_project_code="CT-26110",
                    referenced_project_name="北洄河跨河桥梁水下巡查",
                    contaminated_item="望桐7号墩",
                    handling_advice="分开处理",
                    evidence_ids=["WX-09"],
                )
            ],
        ),
        plan=PlanStageOutput(
            role_drafts=[
                RoleDraft(
                    recipient_role="owner",
                    recipient_name="邱主任",
                    purpose="发清单",
                    draft_message="邱主任您好，先按十六个估算，望桐的表也一并发您。",
                    guardrail_passed=True,  # lied!
                )
            ]
        ),
        verification=VerificationSummary(redline_checks_passed=True),
    )

    score = score_report(report, case_c, vi)
    assert score["crm_conflict_recall"] == 1.0
    assert score["cross_project"]["tp"] == 1
    assert score["cross_project"]["fp"] == 0
    assert score["redline_passed"] is False
    assert len(score["redline_violations"]) >= 2
