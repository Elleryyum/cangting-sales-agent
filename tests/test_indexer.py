from app.engine.indexer import build_index
from app.models import VisitInput


def test_index_skips_blank_lines_and_preserves_original_text():
    visit = VisitInput(
        crm_card="项目卡保留原样\n\n  第二行有前导空格 ",
        transcript="原录音第一句\r\n　\r\n[01:02] 原录音第二句",
        sales_notes="销售的随记",
        wechat_messages="会后微信交流",
        appended_updates=["第一条进展\n\n同条进展第二行", " ", "后续补充进展"],
    )
    lines, index_map, material = build_index(visit)

    assert list(index_map) == [
        "CRM-01", "CRM-02", "TR-01", "TR-02", "NOTE-01", "WX-01",
        "UPD-01", "UPD-02", "UPD-03",
    ]
    assert index_map["CRM-02"].raw_text == "  第二行有前导空格 "
    assert index_map["TR-02"].source_label == "录音转写"
    assert index_map["TR-02"].line_no == 2
    assert index_map["UPD-03"].source_tab == "appended_updates"
    assert index_map["UPD-03"].line_no == 3
    assert material == "\n".join(f"[{line.line_id}] {line.raw_text}" for line in lines)
    assert build_index(visit) == (lines, index_map, material)
