"""One-command script to regenerate real A/B/C snapshots and run the 6-case Eval benchmark."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from app.config import load_settings
from app.data.scenarios import SCENARIOS
from app.engine.pipeline import run_agent_harness
from app.models import AgentReport, VisitInput
from eval.run_eval import run_full_eval


SNAPSHOT_DIR = ROOT_DIR / "app" / "data" / "snapshots"


async def main() -> None:
    settings = load_settings()
    if not settings.deepseek_api_key.strip():
        raise SystemExit("ERROR: 请先在 .env 中设置 DEEPSEEK_API_KEY 后再运行本脚本。")

    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    for sid in ("C", "B", "A"):
        s = SCENARIOS[sid]
        visit_input = VisitInput(
            scenario_id=sid,
            scenario_title=s["scenario_title"],
            visit_date=re.sub(r"（.*?）", "", s["visit_date"]).strip(),
            crm_card=s["crm_card"],
            transcript=s["transcript"],
            sales_notes=s["sales_notes"],
            wechat_messages=s["wechat_messages"],
        )
        print(f"[Snapshot] Running live Agent Harness for Scenario {sid}...", flush=True)
        report = await run_agent_harness(visit_input, settings)
        report.is_cached_snapshot = True
        # Round-trip schema validation
        validated = AgentReport.model_validate(report.model_dump(mode="json"))
        out_path = SNAPSHOT_DIR / f"{sid}.json"
        out_path.write_text(
            json.dumps(validated.model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(
            f"[Snapshot] Saved {out_path.name} "
            f"({validated.total_latency_ms}ms, grounding={validated.verification.grounding_rate:.0%}, "
            f"redlines_ok={validated.verification.redline_checks_passed}, repairs={validated.verification.repair_attempts})",
            flush=True,
        )

    print("[Eval] Starting 6-case Baseline vs Harness benchmark...", flush=True)
    eval_summary = await run_full_eval(settings)
    print("\n=== EVAL SUMMARY ===")
    print(json.dumps(eval_summary["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
