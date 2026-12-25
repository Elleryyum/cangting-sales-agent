"""Local CRM lookup and calendar calculations exposed through tool calling."""

import re
from datetime import date, timedelta

from app.data.rules import normalize_cn_numbers
from app.data.scenarios import CRM_PROJECT_REGISTRY, PARTNER_HISTORY_DB
from app.engine.indexer import build_index
from app.models import VisitInput


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_crm_projects",
            "description": "检索异项目实体与代理商在其他项目中的历史风险。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query_terms": {"type": "array", "items": {"type": "string"}},
                    "current_project_code": {"type": "string"},
                },
                "required": ["query_terms", "current_project_code"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "resolve_beijing_deadlines",
            "description": "按北京时间拜访日期推算材料中的相对日期和截止时间。",
            "parameters": {
                "type": "object",
                "properties": {
                    "visit_date": {"type": "string"},
                    "relative_phrases": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["visit_date", "relative_phrases"],
                "additionalProperties": False,
            },
        },
    },
]


def _crm_text(text: str) -> str:
    return re.sub(r"\s+", "", normalize_cn_numbers(text)).casefold()


def search_crm_projects(
    query_terms: list[str],
    current_project_code: str = "",
    *,
    visit_input: VisitInput | None = None,
) -> dict:
    lines = build_index(visit_input)[0] if visit_input else []
    line_texts = [(line.line_id, _crm_text(line.raw_text)) for line in lines]
    terms = [_crm_text(term) for term in query_terms if isinstance(term, str)]
    current_code = current_project_code.strip().upper()
    if visit_input:
        # An explicit project code in the CRM card takes precedence over a model guess.
        crm_code = re.search(r"\bCT-\d+\b", visit_input.crm_card, re.IGNORECASE)
        if crm_code:
            current_code = crm_code[0].upper()
        elif not current_code:
            current_code = next(
                (project["project_code"] for project in CRM_PROJECT_REGISTRY
                 if project["scenario_id"] and project["scenario_id"] == visit_input.scenario_id),
                "",
            )

    cross_project_matches = []
    for project in CRM_PROJECT_REGISTRY:
        if project["project_code"] == current_code:
            continue

        matched_terms = []
        evidence_ids = set()
        normalized_entities = set()
        for entity in project["unique_entities"]:
            normalized = _crm_text(entity)
            if normalized in normalized_entities:
                continue
            normalized_entities.add(normalized)
            matched_lines = [line_id for line_id, text in line_texts if normalized in text]
            if matched_lines or any(normalized in term for term in terms):
                matched_terms.append(entity)
                evidence_ids.update(matched_lines)
        if matched_terms:
            cross_project_matches.append({
                "project_code": project["project_code"],
                "project_name": project["project_name"],
                "target_scenario_id": project["scenario_id"],
                "matched_terms": matched_terms,
                "evidence_ids": [line_id for line_id, _ in line_texts if line_id in evidence_ids],
            })

    partner_history = []
    for partner, history in PARTNER_HISTORY_DB.items():
        aliases = [_crm_text(alias) for alias in [partner, *history["aliases"]]]
        if not any(alias in text for alias in aliases for _, text in line_texts) and not any(
            alias in term for alias in aliases for term in terms
        ):
            continue
        partner_history.extend(
            record.copy() for record in history["records"]
            if record["historical_project_code"] != current_code
        )
        if visit_input:
            for note in visit_input.session_memory:
                note_code = note.project_code.strip().upper()
                note_text = "；".join(note.partner_notes)
                if not note_code or note_code == current_code or not any(
                    alias in _crm_text(f"{note.summary}；{note_text}") for alias in aliases
                ):
                    continue
                partner_history.append({
                    "partner_name": partner,
                    "historical_project_code": note_code,
                    "historical_date": "",
                    "pattern_summary": note_text or note.summary,
                    "actionable_tip": "复核历史记录后再用于本次沟通。",
                })
    return {"cross_project_matches": cross_project_matches, "partner_history": partner_history}


_WEEKDAYS = "一二三四五六日"
_CN_DIGITS = "零一二三四五六七八九"
_DAY_NUMBER = r"[0-9一二三四五六七八九十两]{1,3}"
_WEEK_PHRASE = re.compile(r"(下(?:周|星期|礼拜)|(?:本|这)?(?:周|星期|礼拜))([一二三四五六日天])")
_MONTH_WEEK = re.compile(rf"({_DAY_NUMBER})(?:号|日)?(?:那|的那)(?:周|星期|礼拜)")
_CLOCK = re.compile(rf"({_DAY_NUMBER})点(?:(半)|({_DAY_NUMBER})分)?(?:以?前|之前)?$")


def _chinese_integer(value: str) -> int:
    if value.isascii() and value.isdecimal():
        return int(value)
    value = value.replace("两", "二")
    tens, separator, units = value.partition("十")
    if separator:
        return 10 * (_CN_DIGITS.index(tens) if tens else 1) + (_CN_DIGITS.index(units) if units else 0)
    return _CN_DIGITS.index(value)


def _resolve_day(base: date, phrase: str) -> tuple[date, str, bool] | None:
    for prefix, offset in (("今天", 0), ("明天", 1), ("后天", 2)):
        if phrase.startswith(prefix):
            return base + timedelta(days=offset), phrase[len(prefix):], False

    week = _MONTH_WEEK.fullmatch(phrase)
    if week:
        day = _chinese_integer(week[1])
        if 1 <= day <= 31:
            for month_offset in range(12):
                year_offset, month = divmod(base.month - 1 + month_offset, 12)
                try:
                    target = date(base.year + year_offset, month + 1, day)
                except ValueError:
                    continue
                if target >= base:
                    return target - timedelta(days=target.weekday()), "", True
        return None

    weekday_match = _WEEK_PHRASE.match(phrase)
    if not weekday_match:
        return None
    prefix, weekday = weekday_match.groups()
    delta = _WEEKDAYS.index(weekday.replace("天", "日")) - base.weekday()
    if prefix.startswith("下") or (prefix in ("周", "星期", "礼拜") and delta < 0):
        delta += 7
    target = base + timedelta(days=delta)
    suffix = phrase[weekday_match.end():].lstrip(",")
    explicit_day = re.match(rf"({_DAY_NUMBER})(?:号|日)", suffix)
    if explicit_day:
        if _chinese_integer(explicit_day[1]) != target.day:
            return None
        suffix = suffix[explicit_day.end():].lstrip(",")
    return target, suffix, False


def _time_suffix(suffix: str) -> str | None:
    if suffix in ("中午前", "中午之前", "午饭前", "午饭之前"):
        return "12:00前"
    if suffix in ("上午", "中午", "下午", "晚上", "早上", "傍晚"):
        return f" {suffix}"
    if not suffix:
        return ""
    clock = _CLOCK.search(suffix)
    if clock is None:
        return None
    period = suffix[:clock.start()]
    if period not in ("", "上午", "早上", "中午", "下午", "傍晚", "晚上"):
        return None
    hour = _chinese_integer(clock[1])
    if hour < 12 and (period in ("下午", "傍晚", "晚上") or (not period and 1 <= hour <= 7)):
        hour += 12
    minute = 30 if clock[2] else _chinese_integer(clock[3]) if clock[3] else 0
    if not (0 <= hour < 24 and 0 <= minute < 60):
        return None
    return f"{hour:02d}:{minute:02d}" + ("前" if suffix.endswith("前") else "")


def resolve_beijing_deadlines(visit_date: str, relative_phrases: list[str]) -> dict:
    resolved_items = []
    match = re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:\(周[一二三四五六日天]\))?",
                         _crm_text(visit_date))
    if not match:
        return {"resolved_items": resolved_items}
    try:
        base = date(*(int(part) for part in match.groups()))
    except ValueError:
        return {"resolved_items": resolved_items}

    for raw_phrase in relative_phrases:
        if not isinstance(raw_phrase, str):
            continue
        try:
            result = _resolve_day(base, _crm_text(raw_phrase).strip(".,。!?！？"))
            if result is None:
                continue
            target, suffix, is_week = result
            display_suffix = "起当周" if is_week else _time_suffix(suffix)
        except (ValueError, OverflowError):
            continue
        if display_suffix is None:
            continue
        weekday = f"周{_WEEKDAYS[target.weekday()]}"
        resolved_items.append({
            "raw_phrase": raw_phrase,
            "resolved_date": f"{target.isoformat()}（{weekday}）{display_suffix}",
            "weekday": weekday,
            "note": "北京时间，以周一为一周起点。" if is_week else "北京时间",
        })
    return {"resolved_items": resolved_items}


def execute_tool(name: str, arguments: dict, ctx: VisitInput) -> dict:
    if name == "search_crm_projects":
        terms = arguments.get("query_terms", [])
        current_code = arguments.get("current_project_code", "")
        if isinstance(terms, list) and isinstance(current_code, str):
            return search_crm_projects(terms, current_code, visit_input=ctx)
    elif name == "resolve_beijing_deadlines":
        phrases = arguments.get("relative_phrases", [])
        visit_date = ctx.visit_date or arguments.get("visit_date", "")
        if isinstance(phrases, list) and isinstance(visit_date, str):
            return resolve_beijing_deadlines(visit_date, phrases)
    else:
        return {"error": "未知工具"}
    return {"error": "工具参数格式错误"}
