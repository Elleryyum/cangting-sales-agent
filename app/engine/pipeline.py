"""2+1 Hybrid Agent Harness pipeline with physical isolation, parallel drafting, and surgical repair."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from time import perf_counter
from typing import Any

from app.config import Settings
from app.engine.indexer import build_index
from app.engine.llm_client import LLMClient, LLMError
from app.engine.prompts import (
    ActionPlanResponse,
    DraftMessage,
    build_action_plan_messages,
    build_audit_json_messages,
    build_audit_tool_messages,
    build_draft_messages,
)
from app.engine.tools import TOOLS, execute_tool, search_crm_projects
from app.engine.verifier import hydrate_evidence, verify_plan
from app.models import (
    AgentReport,
    AuditStageOutput,
    PlanStageOutput,
    RoleDraft,
    TargetRecipient,
    TraceEvent,
    VisitInput,
)


EventCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
DisconnectCheck = Callable[[], Awaitable[bool]]


class ClientDisconnectedError(RuntimeError):
    """Raised when the SSE client disconnects mid-pipeline."""


async def _check_disconnected(is_disconnected: DisconnectCheck | None) -> None:
    if is_disconnected is not None and await is_disconnected():
        raise ClientDisconnectedError("客户端已断开连接，中止后续推理。")


def _build_visible_context(audit: AuditStageOutput, recipient: TargetRecipient) -> tuple[dict[str, Any], list[str]]:
    """Physically strip unauthorized context before the recipient's LLM call."""
    role = recipient.recipient_role
    isolation_boundary: list[str] = list(dict.fromkeys(recipient.must_exclude))

    if role == "owner":
        visible_diffs = [
            d.model_dump(include={"field_name", "old_value", "new_value", "change_type", "reason"})
            for d in audit.crm_diffs
            if d.audience_scope in ("shared", "owner_only")
        ]
        stripped_diffs = [d for d in audit.crm_diffs if d.audience_scope in ("proxy_only", "internal_only")]
        for d in stripped_diffs:
            isolation_boundary.append(f"物理隔离字段：{d.field_name}（{d.audience_scope}）")
        if audit.cross_project_alerts:
            isolation_boundary.append("物理隔离：已剔除跨项目串单内容")
        if audit.partner_history_warnings:
            isolation_boundary.append("物理隔离：已剔除代理商内部历史风控")

        role_redlines = [
            {"title": r.title, "must_avoid": r.must_avoid}
            for r in audit.redlines_and_risks
            if "owner" in r.affected_roles
        ]
        context: dict[str, Any] = {
            "project_name": audit.project_name,
            "recipient": recipient.model_dump(),
            "visible_crm_updates": visible_diffs,
            "applicable_redlines": role_redlines,
            "resolved_deadlines": [d.model_dump(include={"raw_phrase", "resolved_date", "task_summary"}) for d in audit.resolved_deadlines],
            "product_boundary_notes": audit.product_boundary_notes,
        }
    elif role == "proxy":
        visible_diffs = [
            d.model_dump(include={"field_name", "old_value", "new_value", "change_type", "reason"})
            for d in audit.crm_diffs
            if d.audience_scope != "internal_only"
        ]
        for d in audit.crm_diffs:
            if d.audience_scope == "internal_only":
                isolation_boundary.append(f"物理隔离字段：{d.field_name}（internal_only）")
        role_redlines = [
            {"title": r.title, "must_avoid": r.must_avoid}
            for r in audit.redlines_and_risks
            if "proxy" in r.affected_roles
        ]
        context = {
            "project_name": audit.project_name,
            "recipient": recipient.model_dump(),
            "visible_crm_updates": visible_diffs,
            "applicable_redlines": role_redlines,
            "cross_project_items_to_separate": [
                {
                    "referenced_project_code": a.referenced_project_code,
                    "referenced_project_name": a.referenced_project_name,
                    "contaminated_item": a.contaminated_item,
                    "handling_advice": a.handling_advice,
                }
                for a in audit.cross_project_alerts
            ],
            "resolved_deadlines": [d.model_dump(include={"raw_phrase", "resolved_date", "task_summary"}) for d in audit.resolved_deadlines],
            "product_boundary_notes": audit.product_boundary_notes,
        }
    else:  # internal
        context = {
            "project_code": audit.project_code,
            "project_name": audit.project_name,
            "recipient": recipient.model_dump(),
            "executive_summary": audit.executive_summary,
            "crm_diffs": [d.model_dump(include={"field_name", "old_value", "new_value", "change_type", "reason"}) for d in audit.crm_diffs],
            "redlines_and_risks": [r.model_dump(include={"severity", "title", "detail", "must_avoid"}) for r in audit.redlines_and_risks],
            "open_questions": audit.open_questions,
            "cross_project_alerts": [a.model_dump(include={"referenced_project_code", "contaminated_item", "handling_advice"}) for a in audit.cross_project_alerts],
            "partner_history_warnings": [w.model_dump() for w in audit.partner_history_warnings],
            "resolved_deadlines": [d.model_dump(include={"raw_phrase", "resolved_date", "task_summary"}) for d in audit.resolved_deadlines],
            "product_boundary_notes": audit.product_boundary_notes,
        }

    return context, list(dict.fromkeys(isolation_boundary))


def _build_action_plan_context(audit: AuditStageOutput) -> dict[str, Any]:
    return {
        "project_code": audit.project_code,
        "project_name": audit.project_name,
        "executive_summary": audit.executive_summary,
        "crm_diffs": [d.model_dump(include={"field_name", "new_value", "change_type", "evidence_ids"}) for d in audit.crm_diffs],
        "redlines_and_risks": [r.model_dump(include={"severity", "title", "must_avoid", "evidence_ids"}) for r in audit.redlines_and_risks],
        "open_questions": audit.open_questions,
        "cross_project_alerts": [a.model_dump(include={"referenced_project_code", "contaminated_item", "handling_advice", "evidence_ids"}) for a in audit.cross_project_alerts],
        "resolved_deadlines": [d.model_dump() for d in audit.resolved_deadlines],
        "target_recipients": [r.model_dump(include={"recipient_role", "recipient_name", "deadline", "purpose"}) for r in audit.target_recipients],
    }


def _fallback_recipients(audit: AuditStageOutput) -> list[TargetRecipient]:
    """Ensure at least one sensible draft recipient exists if Stage 1 omitted target_recipients."""
    owners = [s.identified_name for s in audit.speakers if s.role_type == "owner"]
    proxies = [s.identified_name for s in audit.speakers if s.role_type == "proxy"]
    recipients: list[TargetRecipient] = []
    if owners:
        recipients.append(TargetRecipient(
            recipient_role="owner",
            recipient_name=owners[0],
            channel="微信",
            deadline="待确认",
            purpose="确认拜访要点与后续资料清单",
        ))
    if proxies:
        recipients.append(TargetRecipient(
            recipient_role="proxy",
            recipient_name=proxies[0],
            channel="微信",
            deadline="待确认",
            purpose="对齐商务口径与项目推进节奏",
        ))
    recipients.append(TargetRecipient(
        recipient_role="internal",
        recipient_name="沧汀内部研发/工程团队",
        channel="内部群/微信",
        deadline="尽快",
        purpose="核实技术边界、工具可行性与排期",
    ))
    return recipients


async def run_agent_harness(
    visit_input: VisitInput,
    settings: Settings,
    *,
    api_key_override: str | None = None,
    on_event: EventCallback | None = None,
    is_disconnected: DisconnectCheck | None = None,
    client: LLMClient | None = None,
) -> AgentReport:
    started_at = perf_counter()
    traces: list[TraceEvent] = []
    prompt_tokens = 0
    completion_tokens = 0

    async def emit_trace(trace: TraceEvent) -> None:
        traces.append(trace)
        if on_event is not None:
            await on_event("trace", trace.model_dump(mode="json"))

    async def emit_partial(stage: str, payload: dict[str, Any]) -> None:
        if on_event is not None:
            await on_event("stage_partial", {"stage": stage, "payload": payload})

    # Step 0: Deterministic Line-Indexed Anchoring
    t0 = perf_counter()
    indexed_lines, index_map, indexed_material = build_index(visit_input)
    await emit_trace(TraceEvent(
        step="indexer",
        kind="stage_done",
        title="行号索引锚点预处理完成",
        detail=f"共建立 {len(indexed_lines)} 条原子证据行（CRM/TR/NOTE/WX/UPD）。",
        latency_ms=round((perf_counter() - t0) * 1000),
    ))

    managed_client = client is None
    active_client = client or LLMClient(settings, api_key_override=api_key_override)

    try:
        # Stage 1 · Round 1: Tool Calling
        await _check_disconnected(is_disconnected)
        await emit_trace(TraceEvent(
            step="stage1_tools",
            kind="stage_start",
            title="Stage 1 · 发起确定性工具核查（串单检索 & 北京时间日历）",
            detail="模型提取实体词与相对时间，并发调用本地确定性工具。",
        ))
        tool_round_messages = build_audit_tool_messages(
            indexed_material, visit_input.visit_date, visit_input.scenario_title
        )
        tool_res = await active_client.call_with_tools(tool_round_messages, TOOLS, temperature=0.1)
        prompt_tokens += tool_res.prompt_tokens
        completion_tokens += tool_res.completion_tokens

        assistant_msg = tool_res.value
        tool_calls = list(assistant_msg.tool_calls or [])
        called_crm_tool = False

        if tool_calls:
            tool_round_messages.append({
                "role": "assistant",
                "content": assistant_msg.content or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in tool_calls
                ],
            })
            for tc in tool_calls:
                fn_name = tc.function.name
                try:
                    fn_args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    fn_args = {}
                if fn_name == "search_crm_projects":
                    called_crm_tool = True

                await emit_trace(TraceEvent(
                    step="stage1_tools",
                    kind="tool_call",
                    title=f"调用工具 `{fn_name}`",
                    detail=json.dumps(fn_args, ensure_ascii=False),
                    meta={"tool": fn_name},
                ))
                t_tool = perf_counter()
                output = execute_tool(fn_name, fn_args, visit_input)
                tool_ms = round((perf_counter() - t_tool) * 1000)
                await emit_trace(TraceEvent(
                    step="stage1_tools",
                    kind="tool_result",
                    title=f"工具 `{fn_name}` 返回结果",
                    detail=_summarize_tool_output(fn_name, output),
                    latency_ms=tool_ms,
                    meta={"tool": fn_name, "result": output},
                ))
                tool_round_messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": json.dumps(output, ensure_ascii=False),
                })

        if not called_crm_tool:
            # Deterministic safety net: always provide CRM cross-project scan even if model skipped tool call.
            t_tool = perf_counter()
            fallback_crm = search_crm_projects([], "", visit_input=visit_input)
            await emit_trace(TraceEvent(
                step="stage1_tools",
                kind="tool_result",
                title="兜底执行确定性 `search_crm_projects`",
                detail=_summarize_tool_output("search_crm_projects", fallback_crm),
                latency_ms=round((perf_counter() - t_tool) * 1000),
                meta={"tool": "search_crm_projects", "fallback": True},
            ))
            tool_round_messages.append({
                "role": "user",
                "content": "系统补充的 CRM 跨项目检索结果：" + json.dumps(fallback_crm, ensure_ascii=False),
            })

        # Stage 1 · Round 2: Structured Audit JSON
        await _check_disconnected(is_disconnected)
        await emit_trace(TraceEvent(
            step="stage1_audit",
            kind="stage_start",
            title="Stage 1 · 生成结构化拜访审计（消歧 / CRM Diff / 红线 / 串单）",
            detail="结合工具结果按权威优先级裁决冲突，并绑定行号证据 ID。",
        ))
        audit_messages = build_audit_json_messages(tool_round_messages)
        audit_res = await active_client.call_json(
            audit_messages, AuditStageOutput, temperature=0.1, max_tokens=3600
        )
        prompt_tokens += audit_res.prompt_tokens
        completion_tokens += audit_res.completion_tokens
        audit = audit_res.value

        # Hydrate evidence immediately so first-paint SSE partial already shows real quotes.
        hydrate_evidence(audit, index_map)
        await emit_trace(TraceEvent(
            step="stage1_audit",
            kind="stage_done",
            title="Stage 1 拜访审计完成（首屏已就绪）",
            detail=(
                f"识别 {len(audit.speakers)} 位说话人、{len(audit.crm_diffs)} 项 CRM 差异、"
                f"{len(audit.redlines_and_risks)} 条红线风险、{len(audit.cross_project_alerts)} 条串单告警。"
            ),
            latency_ms=audit_res.latency_ms,
        ))
        await emit_partial("audit", audit.model_dump(mode="json"))

        # Stage 2: Physical Context Isolation + Parallel Drafting & Action Plan
        await _check_disconnected(is_disconnected)
        recipients = audit.target_recipients or _fallback_recipients(audit)
        if not audit.target_recipients:
            audit.target_recipients = recipients

        await emit_trace(TraceEvent(
            step="stage2_plan",
            kind="stage_start",
            title=f"Stage 2 · 物理上下文隔离 + 并行生成行动清单与 {len(recipients)} 份角色草稿",
            detail="业主草稿调用前物理剔除跨项目串单与代理/内部隔离字段，使用 asyncio.gather 并发生成。",
        ))
        t_stage2 = perf_counter()

        async def _gen_action_plan():
            return await active_client.call_json(
                build_action_plan_messages(_build_action_plan_context(audit)),
                ActionPlanResponse,
                temperature=0.1,
                max_tokens=700,
            )

        async def _gen_role_draft(recipient: TargetRecipient):
            visible_ctx, isolation_boundary = _build_visible_context(audit, recipient)
            res = await active_client.call_json(
                build_draft_messages(visible_ctx),
                DraftMessage,
                temperature=0.15,
                max_tokens=450,
            )
            draft = RoleDraft(
                recipient_role=recipient.recipient_role,
                recipient_name=recipient.recipient_name,
                channel=recipient.channel,
                deadline=recipient.deadline,
                purpose=recipient.purpose,
                isolation_boundary=isolation_boundary,
                draft_message=res.value.draft_message,
            )
            return draft, res

        action_res, *draft_results = await asyncio.gather(
            _gen_action_plan(),
            *(_gen_role_draft(r) for r in recipients),
        )
        prompt_tokens += action_res.prompt_tokens
        completion_tokens += action_res.completion_tokens

        role_drafts: list[RoleDraft] = []
        for draft, res in draft_results:
            role_drafts.append(draft)
            prompt_tokens += res.prompt_tokens
            completion_tokens += res.completion_tokens

        plan = PlanStageOutput(action_plan=action_res.value.action_plan, role_drafts=role_drafts)
        await emit_trace(TraceEvent(
            step="stage2_plan",
            kind="stage_done",
            title="Stage 2 并行草稿与行动清单生成完成",
            detail=f"共生成 {len(plan.action_plan)} 项行动、{len(plan.role_drafts)} 份角色隔离草稿。",
            latency_ms=round((perf_counter() - t_stage2) * 1000),
        ))

        # Stage 3: Deterministic Grounding & Redline Verifier + Surgical Self-Repair
        await _check_disconnected(is_disconnected)
        await emit_trace(TraceEvent(
            step="stage3_verify",
            kind="verifier",
            title="Stage 3 · 确定性溯源校验 & 独立红线护栏扫描",
            detail="逐项核验行号 ID、金额锚点、静态红线正则、中文数字归一与跨项目串单隔离盾。",
        ))
        t_verify = perf_counter()
        verification, repair_traces = await verify_plan(audit, plan, index_map, active_client)
        for rt in repair_traces:
            prompt_tokens += int(rt.meta.get("prompt_tokens", 0))
            completion_tokens += int(rt.meta.get("completion_tokens", 0))
            await emit_trace(rt)

        await emit_trace(TraceEvent(
            step="stage3_verify",
            kind="stage_done",
            title="Stage 3 确定性校验完成",
            detail=(
                f"行号溯源率 {verification.grounding_rate * 100:.0f}%（{verification.valid_ids}/{verification.total_ids_checked}），"
                f"红线护栏{'全部通过' if verification.redline_checks_passed else '存在未修复告警'}，"
                f"触发局部自愈 {verification.repair_attempts} 次。"
            ),
            latency_ms=round((perf_counter() - t_verify) * 1000),
        ))

        return AgentReport(
            scenario_id=visit_input.scenario_id,
            mode="agent_harness",
            model_used=active_client.model,
            total_latency_ms=round((perf_counter() - started_at) * 1000),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            indexed_lines=indexed_lines,
            audit=audit,
            plan=plan,
            verification=verification,
            traces=traces,
            is_cached_snapshot=False,
        )
    except (ClientDisconnectedError, LLMError):
        raise
    finally:
        if managed_client:
            await active_client.__aexit__(None, None, None)


def _summarize_tool_output(name: str, output: dict[str, Any]) -> str:
    if name == "search_crm_projects":
        matches = output.get("cross_project_matches", [])
        history = output.get("partner_history", [])
        match_str = "、".join(f"{m['project_code']}({','.join(m['matched_terms'][:3])})" for m in matches) or "无异项目命中"
        return f"串单命中：{match_str}；历史代理商风控：{len(history)} 条。"
    if name == "resolve_beijing_deadlines":
        items = output.get("resolved_items", [])
        return f"成功换算 {len(items)} 个精确北京时间节点。"
    return json.dumps(output, ensure_ascii=False)[:180]
