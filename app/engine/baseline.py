"""Fair single-prompt baseline sharing identical business context for Eval comparison."""

from __future__ import annotations

import json
from time import perf_counter

from pydantic import BaseModel

from app.config import Settings
from app.data.scenarios import CRM_PROJECT_REGISTRY, PRODUCT_CATALOG
from app.engine.indexer import build_index
from app.engine.llm_client import LLMClient
from app.engine.prompts import _COMPACT_SCHEMAS, wrap_untrusted_material
from app.engine.verifier import check_draft, hydrate_evidence
from app.models import (
    AgentReport,
    AuditStageOutput,
    PlanStageOutput,
    TraceEvent,
    VisitInput,
)


class _BaselineBundle(BaseModel):
    audit: AuditStageOutput
    plan: PlanStageOutput


def build_baseline_messages(indexed_material: str, visit_input: VisitInput) -> list[dict]:
    system_prompt = (
        "你是水下机器人企业销售助手。请根据提供的产品手册、CRM 项目注册表和一次客户拜访的多源材料，"
        "一次性输出完整的拜访审计与沟通跟进计划（含分角色草稿）。\n"
        "产品手册：" + json.dumps(PRODUCT_CATALOG, ensure_ascii=False) + "\n"
        "CRM 项目注册表：" + json.dumps(
            [
                {
                    "project_code": p["project_code"],
                    "project_name": p["project_name"],
                    "owner_org": p["owner_org"],
                    "proxy_org": p["proxy_org"],
                    "summary": p["summary"],
                }
                for p in CRM_PROJECT_REGISTRY
            ],
            ensure_ascii=False,
        )
        + "\n请严格输出一个合法的 JSON 数据对象（切勿返回 Schema 定义本身），顶层包含 audit 和 plan 两个键：\n"
        + '{"audit": '
        + _COMPACT_SCHEMAS["AuditStageOutput"]
        + ', "plan": {"action_plan": [{"priority": "P0|P1|P2", "owner": "负责人", "target_audience": "owner|proxy|internal|self", "deadline": "截止时间", "task": "行动", "evidence_ids": ["TR-01"]}], "role_drafts": [{"recipient_role": "owner|proxy|internal", "recipient_name": "收件人", "channel": "微信", "deadline": "截止时间", "purpose": "沟通目的", "isolation_boundary": ["排除项"], "draft_message": "120-260字正文"}]}}'
    )
    user_payload = (
        f"拜访标题：{visit_input.scenario_title}\n"
        f"拜访日期（北京时间）：{visit_input.visit_date}\n"
        f"{indexed_material}"
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": wrap_untrusted_material(user_payload)},
    ]


async def run_baseline(
    visit_input: VisitInput,
    settings: Settings,
    *,
    api_key_override: str | None = None,
    client: LLMClient | None = None,
) -> AgentReport:
    started_at = perf_counter()
    indexed_lines, index_map, indexed_material = build_index(visit_input)

    managed_client = client is None
    active_client = client or LLMClient(settings, api_key_override=api_key_override)
    try:
        messages = build_baseline_messages(indexed_material, visit_input)
        res = await active_client.call_json(messages, _BaselineBundle, temperature=0.1, max_tokens=4200)
        audit = res.value.audit
        plan = res.value.plan

        # Read-only verification metrics (NO self-repair in baseline!)
        verification = hydrate_evidence(audit, index_map)
        for idx, draft in enumerate(plan.role_drafts):
            issues = check_draft(audit, draft, index_map, f"plan.role_drafts[{idx}].draft_message")
            draft.repaired = False
            draft.guardrail_passed = not issues
            draft.guardrail_notes = [i.detail for i in issues]
            verification.issues.extend(issues)
        verification.redline_checks_passed = all(d.guardrail_passed for d in plan.role_drafts)

        return AgentReport(
            scenario_id=visit_input.scenario_id,
            mode="baseline",
            model_used=active_client.model,
            total_latency_ms=round((perf_counter() - started_at) * 1000),
            prompt_tokens=res.prompt_tokens,
            completion_tokens=res.completion_tokens,
            indexed_lines=indexed_lines,
            audit=audit,
            plan=plan,
            verification=verification,
            traces=[
                TraceEvent(
                    step="baseline",
                    kind="stage_done",
                    title="单 Prompt Baseline 完成",
                    detail="单次结构化输出（无工具调用、无物理隔离、无局部自愈）。",
                    latency_ms=res.latency_ms,
                )
            ],
            is_cached_snapshot=False,
        )
    finally:
        if managed_client:
            await active_client.__aexit__(None, None, None)
