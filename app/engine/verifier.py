"""Deterministic source grounding, draft guardrails, and local repair."""

import asyncio
import re
from collections import defaultdict
from decimal import Decimal

from app.data.rules import STATIC_COMPLIANCE_RULES, normalize_cn_numbers
from app.data.scenarios import CRM_PROJECT_REGISTRY
from app.engine.llm_client import LLMClient, LLMError
from app.engine.prompts import DraftMessage, build_repair_messages
from app.models import (
    AuditStageOutput,
    IndexedLine,
    PlanStageOutput,
    RoleDraft,
    TraceEvent,
    VerificationIssue,
    VerificationSummary,
)


_EVIDENCE_GROUPS = ("speakers", "crm_diffs", "redlines_and_risks", "cross_project_alerts")
_MONEY = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)万元?")
_QUOTED_TERM = re.compile(r'“([^”]+)”|「([^」]+)」|"([^"]+)"')
_TERM_PREFIX = re.compile(r"^(?:(?:业主|代理商|内部)(?:侧|稿|草稿)?[:：]?)?"
                          r"(?:(?:禁止|不要|不得|不能|严禁|避免|勿|别|不)(?:向(?:业主|代理商)\s*)?"
                          r"(?:提及|提到|透露|出现|发送|转发|提供|披露|承诺|附带|发)?\s*)?")
_ATTACHMENT_SUFFIX = re.compile(r"的?附件(?:给(?:业主|代理商))?$")
_EXPLICIT_NEGATION = re.compile(r"(?:无法|不会|不能|不得|不予|不负责|不承诺|不)\s*$")
_SDK_RULE = "NO_UNCONFIRMED_SDK_PROMISE"
_SDK_TERMS = {
    "每帧时间戳": r"(?:每帧|逐帧|帧级)(?:采图)?时间戳",
    "逐帧时间戳": r"(?:每帧|逐帧|帧级)(?:采图)?时间戳",
    "原片导出": r"(?:原片导出|原始无烧字画面流)",
    "ros2": r"ROS2(?![a-z0-9])",
}
_FIRMWARE = re.compile(r"(?<![a-z0-9])v?\d+(?:\.\d+)+(?![a-z0-9])", re.IGNORECASE)
_ENGINEERING_SOURCE = re.compile(r"(?:研发|固件团队|工程团队)(?:明确)?(?:已)?确认"
                                 r"|[（(][^()（）]*(?:研发|固件团队|工程团队)[^()（）]*[）)]\s*[:：]")
_SDK_DENIAL = re.compile(r"不支持|无法|不能|未确认|待确认|需确认|得查|未支持|暂缓|是否|能否")


def _money_terms(text: str) -> set[Decimal]:
    return {Decimal(match[1]) for match in _MONEY.finditer(text)}


def hydrate_evidence(audit: AuditStageOutput, index_map: dict[str, IndexedLine]) -> VerificationSummary:
    """Replace model-supplied quotes and verify new CRM amounts against nearby lines."""
    summary = VerificationSummary()

    def check_id(evidence_id: str, location: str) -> IndexedLine | None:
        summary.total_ids_checked += 1
        line = index_map.get(evidence_id)
        if line is None:
            summary.issues.append(VerificationIssue(
                issue_type="invalid_evidence_id", location=location,
                detail=f"找不到引用行 [{evidence_id}]。",
            ))
        else:
            summary.valid_ids += 1
        return line

    for group in _EVIDENCE_GROUPS:
        for item_number, item in enumerate(getattr(audit, group)):
            location = f"audit.{group}[{item_number}]"
            cited_lines = []
            for id_number, evidence_id in enumerate(item.evidence_ids):
                line = check_id(evidence_id, f"{location}.evidence_ids[{id_number}]")
                if line is not None:
                    cited_lines.append(line)
            item.hydrated_quotes = [f"[{line.line_id}] {line.raw_text}" for line in cited_lines]

            if group == "crm_diffs":
                claimed = _money_terms(normalize_cn_numbers(item.new_value))
                if claimed:
                    nearby = _nearby_amounts(cited_lines, index_map)
                    for amount in sorted(claimed - nearby):
                        summary.issues.append(VerificationIssue(
                            issue_type="number_mismatch", location=f"{location}.new_value",
                            detail=f"金额 {amount} 万未在引用行或相邻行中找到。",
                        ))

    for group in ("asr_corrections", "resolved_deadlines"):
        for item_number, item in enumerate(getattr(audit, group)):
            if item.evidence_id or group == "asr_corrections":
                check_id(item.evidence_id, f"audit.{group}[{item_number}].evidence_id")

    if summary.total_ids_checked:
        summary.grounding_rate = summary.valid_ids / summary.total_ids_checked
    return summary


def _nearby_amounts(lines: list[IndexedLine], index_map: dict[str, IndexedLine]) -> set[Decimal]:
    amounts = set()
    for line in lines:
        prefix = line.line_id.rsplit("-", 1)[0]
        for line_no in range(max(1, line.line_no - 1), line.line_no + 2):
            neighbor = index_map.get(f"{prefix}-{line_no:02d}")
            if neighbor and neighbor.source_tab == line.source_tab:
                amounts.update(_money_terms(normalize_cn_numbers(neighbor.raw_text)))
    return amounts


def _match_text(text: str) -> str:
    return re.sub(r"\s+", "", normalize_cn_numbers(text)).casefold()


def _matches_term(text: str, term: str) -> bool:
    if _MONEY.fullmatch(term):
        return bool(_money_terms(term) & _money_terms(text))
    pattern = rf"(?<![0-9]){re.escape(term)}" if term[0].isdigit() else re.escape(term)
    return re.search(pattern, text) is not None


def _cross_project_terms(audit: AuditStageOutput) -> set[str]:
    terms = set()
    for alert in audit.cross_project_alerts:
        code = alert.referenced_project_code
        name = alert.referenced_project_name
        if code and code == audit.project_code:
            continue
        terms.update((code, name))
        for project in CRM_PROJECT_REGISTRY:
            if (code and code == project["project_code"]) or (name and name == project["project_name"]):
                terms.update(project["unique_entities"])
    return {_match_text(term) for term in terms if term.strip()}


def _dynamic_terms(audit: AuditStageOutput, draft: RoleDraft) -> set[str]:
    restrictions = [
        term for recipient in audit.target_recipients
        if recipient.recipient_role == draft.recipient_role and recipient.recipient_name == draft.recipient_name
        for term in recipient.must_exclude
    ]
    restrictions.extend(
        risk.must_avoid for risk in audit.redlines_and_risks if draft.recipient_role in risk.affected_roles
    )
    terms = set()
    for restriction in restrictions:
        normalized = normalize_cn_numbers(restriction)
        terms.update(match[0] for match in _MONEY.finditer(normalized))
        quoted = [next(group for group in match.groups() if group) for match in _QUOTED_TERM.finditer(restriction)]
        terms.update(quoted)
        unquoted = _QUOTED_TERM.sub("", normalized)
        for clause in re.split(r"[,，、;；。/\n]|以及|或", unquoted):
            phrase = _TERM_PREFIX.sub("", clause.strip()).strip()
            if 2 <= len(phrase) <= 24:
                terms.add(phrase)
                unqualified = _ATTACHMENT_SUFFIX.sub("", phrase)
                if len(unqualified) >= 2:
                    terms.add(unqualified)

    return {_match_text(term) for term in terms if term.strip()}


def _sdk_confirmed(term: str, draft: str, index_map: dict[str, IndexedLine]) -> bool:
    capability = _SDK_TERMS[term]
    for line in reversed(index_map.values()):
        if line.source_tab not in ("wechat_messages", "appended_updates"):
            continue
        source = normalize_cn_numbers(line.raw_text)
        if not _ENGINEERING_SOURCE.search(source) or not re.search(capability, source, flags=re.IGNORECASE):
            continue
        if _SDK_DENIAL.search(source):
            return False
        if re.search(rf"支持.{{0,50}}(?:{capability})", source, flags=re.IGNORECASE):
            versions = {version.casefold() for version in _FIRMWARE.findall(source)}
            return not versions or bool(versions & {version.casefold() for version in _FIRMWARE.findall(draft)})
    return False


def check_draft(
    audit: AuditStageOutput, draft: RoleDraft, index_map: dict[str, IndexedLine], location: str,
) -> list[VerificationIssue]:
    """Scan a single draft without consulting its model-provided status fields."""
    issues = []
    text = normalize_cn_numbers(draft.draft_message)
    compact = _match_text(text)
    for rule in STATIC_COMPLIANCE_RULES:
        if draft.recipient_role not in rule["applies_to_roles"]:
            continue
        for pattern in rule["patterns"]:
            for match in re.finditer(pattern, compact, flags=re.IGNORECASE):
                if _EXPLICIT_NEGATION.search(compact[:match.start()]):
                    continue
                if rule["rule_id"] == _SDK_RULE and _sdk_confirmed(match.group(2), text, index_map):
                    continue
                issues.append(VerificationIssue(
                    issue_type="redline_violation", location=location,
                    detail=f"{rule['rule_id']}：{rule['reason']}",
                ))
                break

    if draft.recipient_role == "owner":
        for term in sorted(_cross_project_terms(audit)):
            if _matches_term(compact, term):
                issues.append(VerificationIssue(
                    issue_type="cross_project_leak", location=location, detail=f"业主草稿包含异项目词「{term}」。",
                ))

    for term in sorted(_dynamic_terms(audit, draft)):
        if _matches_term(compact, term):
            issues.append(VerificationIssue(
                issue_type="isolation_leak", location=location, detail=f"草稿包含该收件人的排除项「{term}」。",
            ))
    return issues


async def _repair_draft(
    audit: AuditStageOutput,
    draft: RoleDraft,
    index_map: dict[str, IndexedLine],
    location: str,
    client: LLMClient,
    issues: list[VerificationIssue],
) -> tuple[list[VerificationIssue], TraceEvent]:
    trace = TraceEvent(step="verification", kind="self_repair", title="尝试局部修复草稿",
                       meta={"location": location, "passed": False})
    try:
        result = await client.call_json(
            build_repair_messages(draft.draft_message, list(dict.fromkeys(issue.detail for issue in issues))),
            DraftMessage, temperature=0.0, max_tokens=400, repair_json=False,
        )
    except LLMError:
        trace.detail = "局部修复请求失败，原草稿仍标记为未通过。"
        return issues, trace

    candidate = draft.model_copy(update={"draft_message": result.value.draft_message})
    remaining = check_draft(audit, candidate, index_map, location)
    trace.latency_ms = result.latency_ms
    trace.meta.update(prompt_tokens=result.prompt_tokens, completion_tokens=result.completion_tokens)
    if remaining:
        trace.detail = "修订后仍有红线违规，原草稿仍标记为未通过。"
        return issues, trace

    draft.draft_message = candidate.draft_message
    draft.repaired = True
    for issue in issues:
        issue.fixed_by_repair = True
    trace.detail = "修订后通过确定性校验。"
    trace.meta["passed"] = True
    return [], trace


async def verify_plan(
    audit: AuditStageOutput, plan: PlanStageOutput, index_map: dict[str, IndexedLine], client: LLMClient,
) -> tuple[VerificationSummary, list[TraceEvent]]:
    """Hydrate evidence and repair only violating drafts, at most once per draft."""
    summary = hydrate_evidence(audit, index_map)
    traces = []
    drafts_to_repair = []
    for number, draft in enumerate(plan.role_drafts):
        location = f"plan.role_drafts[{number}].draft_message"
        issues = check_draft(audit, draft, index_map, location)
        draft.repaired = False
        draft.guardrail_passed = not issues
        draft.guardrail_notes = [issue.detail for issue in issues]
        summary.issues.extend(issues)
        if issues:
            drafts_to_repair.append((draft, location, issues))

    repairs = await asyncio.gather(*(
        _repair_draft(audit, draft, index_map, location, client, issues)
        for draft, location, issues in drafts_to_repair
    ))
    for (draft, _, _), (remaining, trace) in zip(drafts_to_repair, repairs):
        draft.guardrail_passed = not remaining
        draft.guardrail_notes = [issue.detail for issue in remaining]
        traces.append(trace)

    summary.repair_attempts = len(repairs)
    summary.repair_triggered = bool(repairs)
    summary.redline_checks_passed = all(draft.guardrail_passed for draft in plan.role_drafts)
    return summary, traces
