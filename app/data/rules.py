"""Deterministic compliance rules and normalization for business text."""

import re
import unicodedata


_NUMBER_FORMS = (
    (r"十六万|十六个|(?<![\d.])16w(?![a-z])", "16万"),
    (r"六万八|六八|(?<![\d.])6\.8w(?![a-z])", "6.8万"),
    (r"四十八万|(?<![\d.])48w(?![a-z])", "48万"),
    (r"(?<![\d.])(\d+(?:\.\d+)?)\s*w(?![a-z])", r"\1万"),
    (r"(\d+(?:\.\d+)?)\s*万", r"\1万"),
    (r"(?<![一二三四五六七八九十〇零])七号", "7号"),
    (r"(?<![一二三四五六七八九十〇零])八号", "8号"),
)


def normalize_cn_numbers(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    for pattern, replacement in _NUMBER_FORMS:
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
    return text


STATIC_COMPLIANCE_RULES: list[dict] = [
    {
        "rule_id": "NO_STRUCTURAL_INSPECTION_CLAIM",
        "applies_to_roles": ["owner", "proxy"],
        "patterns": [r"(出具|提供|代签|包含|附带).{0,8}(检测结论|病害等级|结构安全评定|正式检测报告)"],
        "reason": "仅提供水下观察与影像采集，不能承诺正式结构检测或评定。",
    },
    {
        "rule_id": "NO_GUARANTEED_CLEANUP",
        "applies_to_roles": ["owner", "proxy"],
        "patterns": [r"(保证|确保|一定能|承诺).{0,8}(清干净|清理干净|彻底清除|全部捞出)"],
        "reason": "清理能力须经研发评估，不能保证作业结果。",
    },
    {
        "rule_id": "NO_UNCONFIRMED_LOAN_DATE",
        "applies_to_roles": ["owner", "proxy"],
        "patterns": [r"(已安排|确认于|保证于|定于).{0,8}(带机|送机|样机|进场|借机)"],
        "reason": "带机、借机或进场时间需工程团队排期确认。",
    },
    {
        "rule_id": "NO_UNCONFIRMED_SDK_PROMISE",
        "applies_to_roles": ["owner", "proxy"],
        "patterns": [r"(肯定支持|一定可以|没问题可以).{0,8}(每帧时间戳|逐帧时间戳|原片导出|ROS2)"],
        "reason": "接口和数据能力须经研发按具体配置与固件确认。",
    },
    {
        "rule_id": "NO_PROXY_PRICE_TO_OWNER",
        "applies_to_roles": ["owner"],
        "patterns": [r"(抬头开沅砺|代理价|渠道价|机器单独报给)"],
        "reason": "代理商报价、抬头与设备采购价须与业主沟通隔离。",
    },
]
