# 为实时战报页面和悬浮窗标明采集摘要实际使用的 DPS 计时方式。
from src.ui.common.enum_text import ui_enum_text


def summary_clock_label(mode: str, *, text_catalog=None) -> str:
    return ui_enum_text(text_catalog, {
        "subtract_time_stop": "有效时间",
        "wall_clock": "真实时间",
    }.get(mode, "计时未知"))
