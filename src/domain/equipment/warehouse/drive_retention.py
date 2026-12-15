# 仓库驱动额外保护使用整数得分率，装备本身的评级定义保持独立。
from math import floor, isfinite

from src.domain.equipment.scoring.grade_limits import GRADE_MIN_RATIOS


# 旧版规则按原评级等值解释。百分比以规范字符串保存，关闭由规则 enabled 单独表达。
_THRESHOLDS = {f"{n}%": n for n in range(101)}
_THRESHOLDS.update({key: round(value * 100) for key, value in GRADE_MIN_RATIOS.items()})


def drive_percent(choice: str) -> int:
    if not isinstance(choice, str) or choice not in _THRESHOLDS:
        raise ValueError("未知的智能规则保留评级。")
    return _THRESHOLDS[choice]


def mapped_percent(score: float | None) -> int | None:
    """按仓库得分率推荐驱动保留线，资料不足时由调用方采用缺样本策略。"""
    if score is None or not isfinite(score) or score < 0:
        return None
    # 先按整数百分点取整，再放宽与满分的差距。下限仅约束自动推荐。
    warehouse_percent = min(100, floor(score * 100 / 350 + 0.5))
    return max(80, 100 - 2 * (100 - warehouse_percent))


def reaches_drive_threshold(score: float, area: int, choice: str) -> bool:
    # 比较原始分，不先把装备得分率四舍五入。每格满分 10 分。
    return area > 0 and isfinite(score) and score >= area * drive_percent(choice) / 10
