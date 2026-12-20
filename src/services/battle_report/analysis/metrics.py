# 按战报当前范围投影顶部指标，避免将整场摘要混入半场统计。
from dataclasses import dataclass
from math import fsum, isclose

from src.services.battle_report.timeline.clock import (
    ACTIVE_TIME_MODE, menu_pause_intervals, projected_range_duration_us, time_stop_overlap_us,
)


@dataclass(frozen=True, slots=True)
class DirectionBreakdown:
    whole: bool
    outgoing: float | None
    pending: float | None
    pending_hits: int
    reconciled: bool


def _metric_range(analysis):
    # 只含时钟的整场投影没有局部起止，和顶部总伤害使用同一范围判定。
    battle_start = int(getattr(analysis, "battle_start_us", 0))
    battle_end = int(analysis.battle_end_us)
    start = int(getattr(analysis, "range_start_us", battle_start))
    end = int(getattr(analysis, "range_end_us", battle_end))
    return battle_start, battle_end, start, end, start != battle_start or end != battle_end


def direction_breakdown(summary, analysis=None) -> DirectionBreakdown | None:
    """对账只解释原始口径，不把未知方向当作可归属伤害或修改分析结果。"""
    if analysis is not None and (
        _metric_range(analysis)[-1] or getattr(analysis, "discarded_attempt_intervals", ())
    ):
        pending = [h for h in analysis.hits if h.direction in {"unknown", "other"}]
        if not pending:
            return None
        return DirectionBreakdown(False, None, fsum(h.damage for h in pending),
                                  len({h.sequence for h in pending}), False)
    quality = summary.quality
    if not quality.unknown_direction_hits and not quality.unknown_direction_damage:
        return None
    outgoing = quality.outgoing_damage
    pending = quality.unknown_direction_damage
    reconciled = (
        outgoing is not None and pending is not None and quality.unknown_direction_hits > 0
        and quality.outgoing_hits + quality.unknown_direction_hits == summary.total_hits
        and isclose(outgoing + pending, summary.total_damage, rel_tol=1e-9, abs_tol=1e-6)
    )
    return DirectionBreakdown(True, outgoing, pending, quality.unknown_direction_hits, reconciled)


@dataclass(frozen=True, slots=True)
class BattleReportMetrics:
    damage: float | None
    damage_taken: float | None
    duration: float
    real_duration: float
    partial_clock: bool
    incomplete_scope: bool = False

    @property
    def dps(self) -> float | None:
        return None if self.damage is None else self.damage / max(0.001, self.duration)


def project_report_metrics(summary, analysis) -> BattleReportMetrics:
    battle_start, battle_end, start, end, scoped = _metric_range(analysis)
    intervals = tuple(getattr(analysis, "time_stop_intervals", ()))
    partial_clock = getattr(analysis, "time_stop_source_kind", "") == "nte_core_partial"
    discarded = tuple(getattr(analysis, "discarded_attempt_intervals", ()))
    excluded = discarded + menu_pause_intervals(analysis)
    if scoped or discarded:
        # 原生范围伤害已含过量修正与正式生命结算；残缺轴没有观测时仍保留未知。
        observed_damage = float(analysis.effective_damage)
        has_outgoing = any(hit.direction == "outgoing" for hit in analysis.hits)
        damage = observed_damage if analysis.axis_complete or has_outgoing or observed_damage > 0 else None
        incoming = tuple(hit for hit in analysis.hits if hit.direction == "incoming")
        taken = (
            sum(float(hit.damage) for hit in incoming)
            if analysis.axis_complete or incoming else None
        )
        raw_duration_us = max(0, end - start)
    else:
        damage = max(0.0, float(summary.total_damage)
                     - (analysis.timeline_damage_correction_total if analysis.axis_complete else 0.0)
                     + sum(max(0.0, float(event.effective_hp_loss))
                           for event in getattr(analysis, "timeline_max_hp_events", ())
                           if getattr(event, "included_in_effective_damage", True)))
        taken = getattr(summary, "total_damage_taken", None)
        summary_duration_us = round(summary.duration_seconds * 1_000_000)
        observed = tuple(getattr(analysis, "observed_time_stop_intervals", ()))
        if not observed and getattr(analysis, "time_stop_source_kind", "") == "nte_core":
            observed = intervals
        if observed and getattr(summary, "dps_time_mode", "subtract_time_stop") == "subtract_time_stop":
            interval_end = max((stop or battle_start for _, stop in observed), default=battle_start)
            summary_duration_us += time_stop_overlap_us(battle_start, max(battle_end, interval_end), observed)
        raw_duration_us = max(summary_duration_us, battle_end - battle_start)
        start = battle_start
    active_us = projected_range_duration_us(
        start, start + raw_duration_us,
        intervals=() if partial_clock else intervals, mode=ACTIVE_TIME_MODE,
        excluded_intervals=excluded,
    )
    real_duration_us = raw_duration_us - time_stop_overlap_us(start, start + raw_duration_us, excluded)
    return BattleReportMetrics(
        damage=damage, damage_taken=taken, duration=max(0.001, active_us / 1_000_000),
        real_duration=max(0, real_duration_us) / 1_000_000, partial_clock=partial_clock,
        incomplete_scope=(scoped or bool(discarded)) and not analysis.axis_complete,
    )
