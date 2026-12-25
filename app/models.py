from __future__ import annotations
from typing import Any, Literal
from pydantic import BaseModel, Field, model_validator

# -------- 1. 输入模型（含防刷硬上限） --------
class SessionProjectNote(BaseModel):
    """前端 sessionStorage 透传的跨场景轻量记忆（后端零状态）。"""
    project_code: str
    summary: str = Field(max_length=500)
    partner_notes: list[str] = Field(default_factory=list)


class VisitInput(BaseModel):
    scenario_id: str = Field(default="custom", max_length=32)
    scenario_title: str = Field(default="自定义拜访分析", max_length=120)
    visit_date: str = Field(default="", max_length=40, description="如 2026-12-22")
    crm_card: str = Field(..., max_length=12000)
    transcript: str = Field(..., max_length=12000)
    sales_notes: str = Field(default="", max_length=6000)
    wechat_messages: str = Field(default="", max_length=12000)
    appended_updates: list[str] = Field(default_factory=list, max_length=10)
    session_memory: list[SessionProjectNote] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def validate_total_length(self) -> "VisitInput":
        total = (
            len(self.crm_card)
            + len(self.transcript)
            + len(self.sales_notes)
            + len(self.wechat_messages)
            + sum(len(u) for u in self.appended_updates)
        )
        if total > 25000:
            raise ValueError(f"输入总字数 ({total}) 超过 25,000 字上限")
        if total < 20:
            raise ValueError("输入材料过短，无法分析")
        return self


# -------- 2. 预处理行号索引模型 --------
class IndexedLine(BaseModel):
    line_id: str          # 如 "CRM-01", "TR-04", "NOTE-02", "WX-05", "UPD-01"
    source_tab: Literal["crm_card", "transcript", "sales_notes", "wechat_messages", "appended_updates"]
    source_label: str     # 如 "原项目卡", "录音转写", "销售随记", "微信记录", "追加进展"
    line_no: int          # 1-based line number inside that source
    raw_text: str         # 原文（用于 O(1) 回填与前端高亮）


# -------- 3. Stage 1: 理解、消歧与审计输出 --------
class SpeakerProfile(BaseModel):
    raw_label: str
    identified_name: str
    organization: str
    role_type: Literal["owner", "proxy", "sales", "internal", "other"] = "other"
    evidence_ids: list[str] = Field(default_factory=list)
    hydrated_quotes: list[str] = Field(default_factory=list)  # Stage 3 代码回填，LLM 不填


class AsrCorrection(BaseModel):
    raw_term: str         # 如 "栏屋山" / "王桐桥" / "派森"
    normalized_term: str  # 如 "拦污栅" / "望桐桥" / "Python"
    evidence_id: str      # 如 "TR-05"


class CRMDiffItem(BaseModel):
    field_key: Literal[
        "budget", "quantity", "scope", "deliverable",
        "timeline", "stakeholder", "commercial_terms", "other"
    ]
    field_name: str
    old_value: str
    new_value: str
    change_type: Literal["conflict", "update", "narrowed", "invalidated", "new_info"]
    audience_scope: Literal["shared", "owner_only", "proxy_only", "internal_only"] = "shared"
    reason: str
    evidence_ids: list[str] = Field(default_factory=list)
    hydrated_quotes: list[str] = Field(default_factory=list)


class RedlineAlert(BaseModel):
    severity: Literal["P0_CRITICAL", "P1_HIGH", "P2_MEDIUM"]
    category: Literal[
        "budget_conflict", "compliance_redline", "info_isolation",
        "technical_boundary", "missing_info", "schedule_risk"
    ]
    title: str
    detail: str
    must_avoid: str
    affected_roles: list[Literal["owner", "proxy", "internal"]] = Field(default_factory=lambda: ["owner"])
    evidence_ids: list[str] = Field(default_factory=list)
    hydrated_quotes: list[str] = Field(default_factory=list)


class CrossProjectAlert(BaseModel):
    """无串单时返回空列表 []，严禁返回占位对象。"""
    source_kind: Literal["verified_crm_cross_project", "suspected_unregistered_project"] = "verified_crm_cross_project"
    referenced_project_code: str = ""
    referenced_project_name: str = ""
    target_scenario_id: str = ""  # 如 "B"（用于前端“一键分流至场景 B”）
    contaminated_item: str
    handling_advice: str
    routing_note: str = ""        # 一键转入目标场景时的标准追加文本
    evidence_ids: list[str] = Field(default_factory=list)
    hydrated_quotes: list[str] = Field(default_factory=list)


class PartnerHistoryWarning(BaseModel):
    """跨拜访代理商风控提示（明确标出源自历史项目，与本次现场事实区分）。"""
    partner_name: str
    historical_project_code: str
    historical_date: str
    pattern_summary: str
    actionable_tip: str


class ResolvedDeadline(BaseModel):
    raw_phrase: str       # 如 "明天下午" / "周五午饭前"
    resolved_date: str    # 如 "2026-12-23（周三）下午"
    task_summary: str
    evidence_id: str = ""


class TargetRecipient(BaseModel):
    """Stage 1 动态识别的沟通对象（驱动 Stage 2 并行生成 1..N 份隔离草稿）。"""
    recipient_role: Literal["owner", "proxy", "internal"]
    recipient_name: str
    channel: str = "微信"
    deadline: str = ""
    purpose: str
    key_points: list[str] = Field(default_factory=list)
    must_exclude: list[str] = Field(default_factory=list)


class AuditStageOutput(BaseModel):
    project_code: str = ""
    project_name: str = ""
    executive_summary: str
    speakers: list[SpeakerProfile] = Field(default_factory=list)
    asr_corrections: list[AsrCorrection] = Field(default_factory=list)
    crm_diffs: list[CRMDiffItem] = Field(default_factory=list)         # 限制 ≤ 8 条
    redlines_and_risks: list[RedlineAlert] = Field(default_factory=list)  # 限制 ≤ 7 条
    open_questions: list[str] = Field(default_factory=list)            # 限制 ≤ 6 条
    cross_project_alerts: list[CrossProjectAlert] = Field(default_factory=list)
    partner_history_warnings: list[PartnerHistoryWarning] = Field(default_factory=list)
    resolved_deadlines: list[ResolvedDeadline] = Field(default_factory=list)
    product_boundary_notes: list[str] = Field(default_factory=list)
    target_recipients: list[TargetRecipient] = Field(default_factory=list)


# -------- 4. Stage 2: 行动清单与角色隔离草稿 --------
class ActionItem(BaseModel):
    priority: Literal["P0", "P1", "P2"]
    owner: str
    target_audience: Literal["owner", "proxy", "internal", "self"]
    deadline: str
    task: str
    evidence_ids: list[str] = Field(default_factory=list)


class RoleDraft(BaseModel):
    recipient_role: Literal["owner", "proxy", "internal"]
    recipient_name: str
    channel: str = "微信"
    deadline: str = ""
    purpose: str
    isolation_boundary: list[str] = Field(default_factory=list)
    draft_message: str
    # 以下两字段由 Stage 3 确定性校验器独占写入，Stage 2 LLM 不得输出！
    guardrail_passed: bool = True
    guardrail_notes: list[str] = Field(default_factory=list)
    repaired: bool = False


class PlanStageOutput(BaseModel):
    action_plan: list[ActionItem] = Field(default_factory=list)
    role_drafts: list[RoleDraft] = Field(default_factory=list)


# -------- 5. Stage 3: 确定性验证与局部自愈汇总 --------
class VerificationIssue(BaseModel):
    issue_type: Literal["invalid_evidence_id", "number_mismatch", "redline_violation", "isolation_leak", "cross_project_leak"]
    location: str
    detail: str
    fixed_by_repair: bool = False


class VerificationSummary(BaseModel):
    total_ids_checked: int = 0
    valid_ids: int = 0
    grounding_rate: float = 1.0
    redline_checks_passed: bool = True
    repair_triggered: bool = False
    repair_attempts: int = 0
    issues: list[VerificationIssue] = Field(default_factory=list)


# -------- 6. Trace & 最终报告 --------
class TraceEvent(BaseModel):
    step: str
    kind: Literal["stage_start", "tool_call", "tool_result", "stage_done", "verifier", "self_repair", "error"]
    title: str
    detail: str = ""
    latency_ms: int = 0
    meta: dict[str, Any] = Field(default_factory=dict)


class AgentReport(BaseModel):
    scenario_id: str
    mode: Literal["agent_harness", "baseline"] = "agent_harness"
    model_used: str = ""
    total_latency_ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    indexed_lines: list[IndexedLine] = Field(default_factory=list)
    audit: AuditStageOutput
    plan: PlanStageOutput
    verification: VerificationSummary
    traces: list[TraceEvent] = Field(default_factory=list)
    is_cached_snapshot: bool = False


class AnalyzeRequest(BaseModel):
    visit_input: VisitInput
    api_key_override: str | None = Field(default=None, max_length=200)
    mode: Literal["agent_harness", "baseline"] = "agent_harness"
