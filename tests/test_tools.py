import pytest

from app.data.scenarios import SCENARIOS
from app.engine.indexer import build_index
from app.engine.tools import TOOLS, execute_tool, resolve_beijing_deadlines, search_crm_projects
from app.models import VisitInput


def test_scenario_c_finds_cross_project_asr_alias_and_original_evidence():
    visit = VisitInput.model_validate(SCENARIOS["C"])
    result = execute_tool("search_crm_projects", {
        "query_terms": ["王桐", "贺旭"],
        "current_project_code": "CT-26114",
    }, visit)

    assert [match["project_code"] for match in result["cross_project_matches"]] == ["CT-26110"]
    match = result["cross_project_matches"][0]
    assert match["target_scenario_id"] == "B"
    assert "王桐" in match["matched_terms"]
    _, index_map, _ = build_index(visit)
    assert any("王桐" in index_map[evidence_id].raw_text or "望桐" in index_map[evidence_id].raw_text
               for evidence_id in match["evidence_ids"])


def test_registry_matches_asr_alias_without_preset():
    assert search_crm_projects(["王桐桥"])["cross_project_matches"][0]["project_code"] == "CT-26110"


def test_shared_partner_only_returns_historical_warnings():
    visit = VisitInput(
        crm_card="项目：待立项的设施日常维护，对接沅砺工程。",
        transcript="贺旭只确认收到了上次对接的信息。",
        session_memory=[
            {"project_code": "CT-26101", "summary": "与贺旭合作", "partner_notes": ["报价需重新确认"]},
            {"project_code": "CT-26114", "summary": "与贺旭合作", "partner_notes": ["本项目待确认"]},
        ],
    )
    result = search_crm_projects(["贺旭", "沅砺"], "CT-26114", visit_input=visit)
    assert result["cross_project_matches"] == []
    assert [row["historical_project_code"] for row in result["partner_history"]] == ["CT-26110", "CT-26101"]
    assert result["partner_history"][0]["historical_date"] == "2026-12-18"


@pytest.mark.parametrize("scenario_id", ["A", "B"])
def test_sibling_projects_do_not_report_their_own_entities(scenario_id):
    visit = VisitInput.model_validate(SCENARIOS[scenario_id])
    result = execute_tool("search_crm_projects", {"query_terms": []}, visit)
    assert result["cross_project_matches"] == []


@pytest.mark.parametrize(("visit_date", "phrases", "expected"), [
    ("2026-12-22（周二）", ["明天下午", "这礼拜四", "周五中午前"],
     ["2026-12-23（周三） 下午", "2026-12-24（周四）", "2026-12-25（周五）12:00前"]),
    ("2026/12/16", ["周五午饭之前", "二十八那周"],
     ["2026-12-18（周五）12:00前", "2026-12-28（周一）起当周"]),
    ("2026-12-18", ["周一五点前", "下周二", "下周二二十二号", "下周二，二十二号"],
     ["2026-12-21（周一）17:00前", "2026-12-22（周二）", "2026-12-22（周二）", "2026-12-22（周二）"]),
    ("2026-12-31", ["今天", "后天", "下礼拜一", "4号那周", "本周三"],
     ["2026-12-31（周四）", "2027-01-02（周六）", "2027-01-04（周一）",
      "2027-01-04（周一）起当周", "2026-12-30（周三）"]),
])
def test_calendar_resolves_beijing_deadlines(visit_date, phrases, expected):
    items = resolve_beijing_deadlines(visit_date, phrases)["resolved_items"]
    assert [item["resolved_date"] for item in items] == expected
    assert [item["raw_phrase"] for item in items] == phrases
    assert all(item["weekday"] in item["resolved_date"] and "北京时间" in item["note"] for item in items)


def test_tool_dispatch_uses_visit_date_and_ignores_unsupported_phrases():
    assert [tool["function"]["name"] for tool in TOOLS] == [
        "search_crm_projects", "resolve_beijing_deadlines",
    ]
    visit = VisitInput.model_validate(SCENARIOS["C"])
    result = execute_tool("resolve_beijing_deadlines", {
        "visit_date": "2026-01-01",
        "relative_phrases": ["明天下午", "最近", "下周二二十八号"],
    }, visit)
    assert [row["resolved_date"] for row in result["resolved_items"]] == ["2026-12-23（周三） 下午"]
    assert resolve_beijing_deadlines("2026-02-30", ["今天"]) == {"resolved_items": []}
