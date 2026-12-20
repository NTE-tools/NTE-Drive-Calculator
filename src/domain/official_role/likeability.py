# 缺失十级好感属性时不参与计算，保留未知状态供展示与个人毕业基准判断。
from collections.abc import Mapping
from typing import Any


def likeability_unavailable(bonus: Mapping[str, Any] | None) -> bool:
    return (bonus or {}).get("availability") == "unavailable"


def likeability_input_issue(detail: Mapping[str, Any]) -> str:
    # 十级好感缺项不再阻断计算；保留此入口兼容旧调用方并返回空串。
    return ""


def enabled_likeability_properties(bonus: Mapping[str, Any] | None, *, enabled: bool):
    if not enabled or likeability_unavailable(bonus):
        return ()
    return tuple((bonus or {}).get("properties") or ())
