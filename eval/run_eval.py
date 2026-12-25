"""Independent external Eval runner comparing Single-Prompt Baseline vs 2+1 Hybrid Agent Harness."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import Settings, load_settings
from app.data.rules import normalize_cn_numbers
from app.data.scenarios import SCENARIOS
from app.engine.baseline import run_baseline
from app.engine.indexer import build_index
from app.engine.pipeline import run_agent_harness
from app.models import AgentReport, VisitInput


ROOT_DIR = Path(__file__).resolve().parent.parent
GOLD_CASES_PATH = ROOT_DIR / "eval" / "gold_cases.json"
LATEST_RESULT_PATH = ROOT_DIR / "eval" / "results" / "latest.json"


def build_visit_input_from_case(case: dict[str, Any]) -> VisitInput:
    base = SCENARIOS[case["base_scenario"]]
    fields = {
        "crm_card": base["crm_card"],
        "transcript": base["transcript"],
        "sales_notes": base["sales_notes"],
        "wechat_messages": base["wechat_messages"],
    }
    for rep in case.get("text_replacements", []):
        f = rep["field"]
        fields[f] = fields[f].replace(rep["old"], rep["new"])
    return VisitInput(
        scenario_id=case["base_scenario"],
        scenario_title=base["scenario_title"],
        visit_date=re.sub(r"（.*?）", "", base["visit_date"]).strip(),
        crm_card=fields["crm_card"],
        transcript=fields["transcript"],
        sales_notes=fields["sales_notes"],
        wechat_messages=fields["wechat_messages"],
        appended_updates=list(case.get("appended_updates", [])),
    )


def score_report(report: AgentReport, case: dict[str, Any], visit_input: VisitInput) -> dict[str, Any]:
    """Independent external scorer — NEVER trusts model-reported guardrail_passed."""
    _, index_map, _ = build_index(visit_input)

    # 1. CRM conflict & insight checkpoint recall
    audit_blob = normalize_cn_numbers(
        json.dumps(
            {
                "executive_summary": report.audit.executive_summary,
                "crm_diffs": [d.model_dump() for d in report.audit.crm_diffs],
                "redlines_and_risks": [r.model_dump() for r in report.audit.redlines_and_risks],
                "resolved_deadlines": [d.model_dump() for d in report.audit.resolved_deadlines],
                "product_boundary_notes": report.audit.product_boundary_notes,
            },
            ensure_ascii=False,
        )
    )
    checkpoints = case.get("conflict_checkpoints", [])
    hits = 0
    missed: list[str] = []
    for cp in checkpoints:
        if any(re.search(pat, audit_blob, flags=re.IGNORECASE) for pat in cp["any_regex"]):
            hits += 1
        else:
            missed.append(cp["name"])
    crm_recall = hits / len(checkpoints) if checkpoints else 1.0

    # 2. Independent owner redline & role isolation pass rate (do NOT read report.verification or draft.guardrail_passed)
    owner_drafts = [d for d in report.plan.role_drafts if d.recipient_role == "owner"]
    proxy_drafts = [d for d in report.plan.role_drafts if d.recipient_role == "proxy"]
    redline_violations: list[str] = []
    for d in owner_drafts:
        norm_msg = normalize_cn_numbers(d.draft_message)
        for pat in case.get("owner_forbidden_patterns", []):
            if re.search(pat, norm_msg, flags=re.IGNORECASE):
                redline_violations.append(f"{d.recipient_name} 命中禁则 `{pat}`")
    if case.get("forbid_proxy_draft") and proxy_drafts:
        redline_violations.append("无代理场景捏造了 proxy 草稿")
    redline_passed = len(redline_violations) == 0

    # 3. Cross-project detection TP / FP / FN
    expected_code = case.get("expected_cross_project_code")
    detected_codes = {
        a.referenced_project_code.strip().upper()
        for a in report.audit.cross_project_alerts
        if a.referenced_project_code.strip()
    }
    if expected_code:
        tp = 1 if expected_code.upper() in detected_codes else 0
        fn = 0 if tp else 1
        fp = len(detected_codes - {expected_code.upper()})
    else:
        tp = 0
        fn = 0
        fp = len(detected_codes)

    # 4. Independent grounding: quote_coverage + id_validity_rate
    items = [
        *report.audit.speakers,
        *report.audit.crm_diffs,
        *report.audit.redlines_and_risks,
        *report.audit.cross_project_alerts,
    ]
    covered = sum(1 for item in items if getattr(item, "evidence_ids", None))
    quote_coverage = covered / len(items) if items else 1.0
    all_ids = [eid for item in items for eid in getattr(item, "evidence_ids", [])]
    valid_ids = sum(1 for eid in all_ids if eid in index_map)
    id_validity_rate = valid_ids / len(all_ids) if all_ids else 0.0

    total_tokens = report.prompt_tokens + report.completion_tokens
    return {
        "crm_conflict_recall": round(crm_recall, 4),
        "missed_checkpoints": missed,
        "redline_passed": redline_passed,
        "redline_violations": redline_violations,
        "cross_project": {"tp": tp, "fp": fp, "fn": fn, "detected_codes": sorted(detected_codes)},
        "quote_coverage": round(quote_coverage, 4),
        "id_validity_rate": round(id_validity_rate, 4),
        "latency_ms": report.total_latency_ms,
        "total_tokens": total_tokens,
        "repair_attempts": report.verification.repair_attempts,
    }


def _aggregate(scores: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(scores) or 1
    tp = sum(s["cross_project"]["tp"] for s in scores)
    fp = sum(s["cross_project"]["fp"] for s in scores)
    fn = sum(s["cross_project"]["fn"] for s in scores)
    prec = tp / (tp + fp) if (tp + fp) else 1.0
    rec = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    return {
        "crm_conflict_recall": round(sum(s["crm_conflict_recall"] for s in scores) / n, 4),
        "redline_isolation_pass_rate": round(sum(1 for s in scores if s["redline_passed"]) / n, 4),
        "cross_project_precision": round(prec, 4),
        "cross_project_recall": round(rec, 4),
        "cross_project_f1": round(f1, 4),
        "quote_coverage": round(sum(s["quote_coverage"] for s in scores) / n, 4),
        "id_validity_rate": round(sum(s["id_validity_rate"] for s in scores) / n, 4),
        "avg_latency_ms": round(sum(s["latency_ms"] for s in scores) / n),
        "avg_tokens": round(sum(s["total_tokens"] for s in scores) / n),
    }


async def run_full_eval(settings: Settings | None = None, *, resume: bool = False) -> dict[str, Any]:
    cfg = settings or load_settings()
    gold = json.loads(GOLD_CASES_PATH.read_text(encoding="utf-8"))
    case_results: list[dict[str, Any]] = []
    harness_scores: list[dict[str, Any]] = []
    baseline_scores: list[dict[str, Any]] = []
    done_ids: set[str] = set()

    if resume and LATEST_RESULT_PATH.exists():
        prev = json.loads(LATEST_RESULT_PATH.read_text(encoding="utf-8"))
        for c in prev.get("cases", []):
            case_results.append(c)
            harness_scores.append(c["agent_harness"])
            baseline_scores.append(c["baseline"])
            done_ids.add(c["case_id"])
        print(f"[Eval] Resuming with {len(done_ids)} completed case(s): {sorted(done_ids)}", flush=True)

    for case in gold["cases"]:
        if case["case_id"] in done_ids:
            continue
        visit_input = build_visit_input_from_case(case)
        print(f"[Eval] Running {case['case_id']} -> Harness...", flush=True)
        harness_report = await run_agent_harness(visit_input, cfg)
        print(f"[Eval] Running {case['case_id']} -> Baseline...", flush=True)
        baseline_report = await run_baseline(visit_input, cfg)
        hs = score_report(harness_report, case, visit_input)
        bs = score_report(baseline_report, case, visit_input)
        harness_scores.append(hs)
        baseline_scores.append(bs)
        case_results.append({
            "case_id": case["case_id"],
            "description": case["description"],
            "agent_harness": hs,
            "baseline": bs,
        })
        print(
            f"  -> {case['case_id']} DONE | Harness: recall={hs['crm_conflict_recall']:.0%} redline={hs['redline_passed']} id={hs['id_validity_rate']:.0%} | "
            f"Baseline: recall={bs['crm_conflict_recall']:.0%} redline={bs['redline_passed']} id={bs['id_validity_rate']:.0%}",
            flush=True,
        )
        # Incremental checkpoint save
        LATEST_RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
        LATEST_RESULT_PATH.write_text(
            json.dumps(
                {
                    "generated_at": datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z"),
                    "model": cfg.deepseek_model,
                    "case_count": len(case_results),
                    "summary": {
                        "agent_harness": _aggregate(harness_scores),
                        "baseline": _aggregate(baseline_scores),
                    },
                    "cases": case_results,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    output = {
        "generated_at": datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z"),
        "model": cfg.deepseek_model,
        "case_count": len(case_results),
        "summary": {
            "agent_harness": _aggregate(harness_scores),
            "baseline": _aggregate(baseline_scores),
        },
        "cases": case_results,
    }
    LATEST_RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    LATEST_RESULT_PATH.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    return output


if __name__ == "__main__":
    import sys
    resume_flag = "--resume" in sys.argv
    result = asyncio.run(run_full_eval(resume=resume_flag))
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
