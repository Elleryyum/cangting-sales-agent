"""Assign stable source-local IDs to visit material."""

from app.models import IndexedLine, VisitInput


def build_index(visit_input: VisitInput) -> tuple[list[IndexedLine], dict[str, IndexedLine], str]:
    sources = (
        ("crm_card", "原项目卡", "CRM", visit_input.crm_card),
        ("transcript", "录音转写", "TR", visit_input.transcript),
        ("sales_notes", "销售随记", "NOTE", visit_input.sales_notes),
        ("wechat_messages", "微信记录", "WX", visit_input.wechat_messages),
        ("appended_updates", "追加进展", "UPD", "\n".join(visit_input.appended_updates)),
    )
    lines = []
    for source_tab, source_label, prefix, text in sources:
        nonblank_lines = (line for line in text.splitlines() if line.strip())
        for line_no, raw_text in enumerate(nonblank_lines, start=1):
            lines.append(IndexedLine(
                line_id=f"{prefix}-{line_no:02d}",
                source_tab=source_tab,
                source_label=source_label,
                line_no=line_no,
                raw_text=raw_text,
            ))

    index_map = {line.line_id: line for line in lines}
    material = "\n".join(f"[{line.line_id}] {line.raw_text}" for line in lines)
    return lines, index_map, material
