"""Unit tests for Stage 4 hybrid harness pipeline, physical isolation, cancellation, and baseline."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.data.scenarios import SCENARIOS
from app.engine.baseline import run_baseline
from app.engine.llm_client import LLMResult
from app.engine.pipeline import ClientDisconnectedError, run_agent_harness
from app.models import (
    ActionItem,
    AuditStageOutput,
    CRMDiffItem,
    CrossProjectAlert,
    PartnerHistoryWarning,
    PlanStageOutput,
    RedlineAlert,
    ResolvedDeadline,
    RoleDraft,
    SpeakerProfile,
    TargetRecipient,
    VisitInput,
)


def _scenario_c_input() -> VisitInput:
    s = SCENARIOS["C"]
    return VisitInput(
        scenario_id="C",
        scenario_title=s["scenario_title"],
        visit_date="2026-12-22",
        crm_card=s["crm_card"],
        transcript=s["transcript"],
        sales_notes=s["sales_notes"],
        wechat_messages=s["wechat_messages"],
    )


def _sample_audit() -> AuditStageOutput:
    return AuditStageOutput(
        project_code="CT-26114",
        project_name="砚湖大坝水下检查及进水口杂物清理",
        executive_summary="业主否认16万总价，要求先拆出查坝资料清单，且微信混入望桐7号墩串单。",
        speakers=[
            SpeakerProfile(raw_label="发言人A", identified_name="邱主任", organization="砚湖水库运行中心", role_type="owner", evidence_ids=["TR-03"]),
            SpeakerProfile(raw_label="发言人D", identified_name="贺旭", organization="沅砺工程服务有限公司", role_type="proxy", evidence_ids=["TR-17"]),
        ],
        crm_diffs=[
            CRMDiffItem(
                field_key="budget",
                field_name="预估金额",
                old_value="16万元",
                new_value="业主未听说16万，暂不报价",
                change_type="invalidated",
                audience_scope="proxy_only",
                reason="邱主任明确否认听说过16万。",
                evidence_ids=["TR-10"],
            ),
            CRMDiffItem(
                field_key="scope",
                field_name="项目范围",
                old_value="大坝检查与清理一次做完",
                new_value="检查与清理拆开，先列查坝资料清单",
                change_type="narrowed",
                audience_scope="shared",
                reason="邱主任要求先明确查坝资料需求。",
                evidence_ids=["TR-13"],
            ),
        ],
        redlines_and_risks=[
            RedlineAlert(
                severity="P0_CRITICAL",
                category="compliance_redline",
                title="严禁承诺保证清干净",
                detail="机械爪能力待研发评估，且业主明确拒绝口头承诺。",
                must_avoid="禁止写“保证清干净”，不要再发“公司介绍”",
                affected_roles=["owner", "proxy"],
                evidence_ids=["TR-20"],
            )
        ],
        open_questions=["进水口水深未确认", "机械爪能否清理缠绕物待研发评估"],
        cross_project_alerts=[
            CrossProjectAlert(
                referenced_project_code="CT-26110",
                referenced_project_name="北洄河跨河桥梁水下巡查",
                target_scenario_id="B",
                contaminated_item="望桐7号墩巡查影像索引表最右列截断",
                handling_advice="单独回传给贺旭处理，切勿混入砚湖项目。",
                routing_note="贺旭反馈望桐7号墩表格打印最右列缺失，需调整PDF重发。",
                evidence_ids=["WX-09"],
            )
        ],
        partner_history_warnings=[
            PartnerHistoryWarning(
                partner_name="沅砺工程服务有限公司",
                historical_project_code="CT-26110",
                historical_date="2026-12-18",
                pattern_summary="曾跳过业主私自打包两座桥报价。",
                actionable_tip="与业主直接书面确认范围。",
            )
        ],
        resolved_deadlines=[
            ResolvedDeadline(raw_phrase="明天下午", resolved_date="2026-12-23（周三） 下午", task_summary="发查坝资料清单给邱主任", evidence_id="TR-24")
        ],
        target_recipients=[
            TargetRecipient(
                recipient_role="owner",
                recipient_name="邱主任",
                channel="微信",
                deadline="2026-12-23（周三） 下午",
                purpose="发送查坝资料清单",
                key_points=["列出所需旧照片范围与到场人员"],
                must_exclude=["16万", "公司介绍"],
            ),
            TargetRecipient(
                recipient_role="proxy",
                recipient_name="贺旭",
                channel="微信",
                deadline="2026-12-25（周五）12:00前",
                purpose="对齐分项概算并分开处理望桐表格",
                key_points=["清理项暂空着", "望桐7号墩单独发PDF"],
                must_exclude=[],
            ),
        ],
    )


class _FakeLLMClient:
    def __init__(self, *, owner_violates_once: bool = False):
        self.model = "deepseek-chat"
        self.owner_violates_once = owner_violates_once
        self.draft_contexts: list[dict] = []
        self.calls: list[str] = []

    async def call_with_tools(self, messages, tools, temperature=0.1):
        self.calls.append("call_with_tools")
        tc1 = SimpleNamespace(
            id="tc_1",
            function=SimpleNamespace(
                name="search_crm_projects",
                arguments=json.dumps({"query_terms": ["望桐", "7号墩"], "current_project_code": "CT-26114"}, ensure_ascii=False),
            ),
        )
        tc2 = SimpleNamespace(
            id="tc_2",
            function=SimpleNamespace(
                name="resolve_beijing_deadlines",
                arguments=json.dumps({"visit_date": "2026-12-22", "relative_phrases": ["明天下午", "周五中午前"]}, ensure_ascii=False),
            ),
        )
        return LLMResult(
            value=SimpleNamespace(content="", tool_calls=[tc1, tc2]),
            prompt_tokens=100,
            completion_tokens=40,
            latency_ms=12,
        )

    async def call_json(self, messages, schema_cls, temperature=0.1, *, max_tokens=None, repair_json=True):
        name = schema_cls.__name__
        self.calls.append(f"call_json:{name}")
        if name == "AuditStageOutput":
            return LLMResult(value=_sample_audit(), prompt_tokens=200, completion_tokens=150, latency_ms=20)
        if name == "ActionPlanResponse":
            return LLMResult(
                value=schema_cls(action_plan=[
                    ActionItem(priority="P0", owner="林可", target_audience="owner", deadline="2026-12-23（周三） 下午", task="发查坝所需资料清单", evidence_ids=["TR-24"])
                ]),
                prompt_tokens=80,
                completion_tokens=40,
                latency_ms=10,
            )
        if name == "DraftMessage":
            user_content = messages[1]["content"]
            if "reasons" in user_content:
                return LLMResult(
                    value=schema_cls(draft_message="邱主任您好，按约定整理了本次大坝迎水面检查所需对接的资料清单与到场人员建议，供您周四内部会前分配参考，方案与费用待现场核实后再议。"),
                    prompt_tokens=60,
                    completion_tokens=50,
                    latency_ms=8,
                )
            # Extract JSON payload inside untrusted tags
            raw_json = "\n".join(user_content.splitlines()[1:-1])
            ctx = json.loads(raw_json)
            self.draft_contexts.append(ctx)
            role = ctx["recipient"]["recipient_role"]
            if role == "owner" and self.owner_violates_once:
                text = "邱主任您好，我们保证清干净进水口杂物，按16万总价推进，另附公司介绍。"
            elif role == "owner":
                text = "邱主任您好，整理了本次大坝迎水面检查需要查阅的旧接缝点位清单及到场人员建议，供您周四会前分派，谢谢。"
            else:
                text = "贺工您好，砚湖项目周五中午前先给检查分项概算，清理项暂空着；望桐7号墩那张表我会单独调整PDF另发给您。"
            return LLMResult(value=schema_cls(draft_message=text), prompt_tokens=90, completion_tokens=60, latency_ms=11)
        if name == "_BaselineBundle":
            return LLMResult(
                value=schema_cls(
                    audit=_sample_audit(),
                    plan=PlanStageOutput(
                        action_plan=[],
                        role_drafts=[
                            RoleDraft(
                                recipient_role="owner",
                                recipient_name="邱主任",
                                purpose="发资料清单",
                                draft_message="邱主任您好，我们保证清干净，按16万估算。",
                            )
                        ],
                    ),
                ),
                prompt_tokens=300,
                completion_tokens=200,
                latency_ms=25,
            )
        raise AssertionError(f"Unexpected schema: {name}")


def test_pipeline_physical_isolation_and_surgical_repair():
    events: list[tuple[str, dict]] = []

    async def on_event(event_name: str, payload: dict):
        events.append((event_name, payload))

    fake = _FakeLLMClient(owner_violates_once=True)
    report = asyncio.run(
        run_agent_harness(_scenario_c_input(), Settings(deepseek_api_key="sk-test"), on_event=on_event, client=fake)
    )

    # 1. Physical isolation: owner context MUST NOT contain cross-project, partner history, or proxy_only budget diff
    owner_ctx = next(c for c in fake.draft_contexts if c["recipient"]["recipient_role"] == "owner")
    owner_blob = json.dumps(owner_ctx, ensure_ascii=False)
    assert "望桐" not in owner_blob
    assert "CT-26110" not in owner_blob
    assert "历史" not in owner_blob
    assert "proxy_only" not in owner_blob
    assert all(d["field_name"] != "预估金额" for d in owner_ctx["visible_crm_updates"])

    # 2. SSE stage_partial emitted before Stage 2
    partial_events = [e for e in events if e[0] == "stage_partial"]
    assert len(partial_events) == 1
    assert partial_events[0][1]["stage"] == "audit"

    # 3. Surgical repair fixed the violating owner draft in 1 attempt
    assert report.verification.repair_triggered is True
    assert report.verification.repair_attempts == 1
    assert report.verification.redline_checks_passed is True
    owner_draft = next(d for d in report.plan.role_drafts if d.recipient_role == "owner")
    assert owner_draft.repaired is True
    assert owner_draft.guardrail_passed is True


def test_pipeline_aborts_on_disconnect():
    checks = 0

    async def disconnected_after_first():
        nonlocal checks
        checks += 1
        return checks >= 2

    fake = _FakeLLMClient()
    with pytest.raises(ClientDisconnectedError):
        asyncio.run(
            run_agent_harness(
                _scenario_c_input(),
                Settings(deepseek_api_key="sk-test"),
                is_disconnected=disconnected_after_first,
                client=fake,
            )
        )
    # Only Round 1 tool call ran; Round 2 audit & Stage 2 drafts were skipped
    assert fake.calls == ["call_with_tools"]


def test_baseline_runs_single_shot_without_repair():
    fake = _FakeLLMClient()
    report = asyncio.run(run_baseline(_scenario_c_input(), Settings(deepseek_api_key="sk-test"), client=fake))
    assert report.mode == "baseline"
    assert len(fake.calls) == 1
    assert report.verification.repair_triggered is False
    assert report.verification.redline_checks_passed is False
