# 以正式四人集合匹配战报范围；出伤摘要只作相关提示，不补造零伤害队友。
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from src.domain.localization.catalog import localized_text
from src.domain.battle_report.history.records import BattleReportHistoryEntry
from src.domain.teams.models import Team


class MatchStatus(StrEnum):
    PENDING = "pending"
    MATCHED = "matched"
    DIFFERENT = "different"
    INSUFFICIENT = "insufficient"
    CONFLICT = "conflict"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


STATUS_LABELS = {
    MatchStatus.PENDING: "待核验", MatchStatus.MATCHED: "阵容匹配 · 增强输入待检查",
    MatchStatus.DIFFERENT: "阵容不同", MatchStatus.INSUFFICIENT: "证据不足",
    MatchStatus.CONFLICT: "范围冲突", MatchStatus.UNAVAILABLE: "核验组件未就绪", MatchStatus.ERROR: "核验故障",
}


@dataclass(frozen=True, slots=True)
class ReportRange:
    record_id: int
    scope: str = "all"
    start_us: int | None = None
    end_us: int | None = None

    def __post_init__(self):
        if type(self.record_id) is not int or self.record_id <= 0 or self.scope not in {"all", "first", "middle", "second", "range"}:
            raise ValueError("战报范围身份无效")
        if self.scope == "range":
            if type(self.start_us) is not int or type(self.end_us) is not int or not 0 <= self.start_us < self.end_us:
                raise ValueError("请输入有效的原轴开始和结束时刻")
        elif self.start_us is not None or self.end_us is not None:
            raise ValueError("非指定时段不能携带另一份时间范围")

    @property
    def label(self):
        if self.scope == "range":
            return localized_text(None, 'auto.domain.teams.report_matching.label.f66d5c297', '指定时段 {value}–{value_2} 秒', value=f'{self.start_us / 1_000_000:g}', value_2=f'{self.end_us / 1_000_000:g}')
        return {"all": "整场", "first": "上半场", "middle": "中场", "second": "下半场"}[self.scope]

    def selector_fields(self):
        return dict(battle_record_id=self.record_id, start_us=self.start_us, end_us=self.end_us,
                    detail_scope=self.scope if self.scope in {"first", "middle", "second"} else None)


@dataclass(frozen=True, slots=True)
class ReportCandidate:
    entry: BattleReportHistoryEntry
    range: ReportRange


@dataclass(frozen=True, slots=True)
class TeamReportMatch:
    team: Team
    candidate: ReportCandidate
    status: MatchStatus
    reason: str = ""
    report_character_ids: tuple[int, ...] = ()
    source_input_digest: str | None = None
    input_identity: tuple = ()


@dataclass(frozen=True, slots=True)
class ReportDiscovery:
    teams: tuple[Team, ...]
    candidates: tuple[ReportCandidate, ...]
    next_offset: int | None = None


@dataclass(frozen=True, slots=True)
class MatchPage:
    results: tuple[TeamReportMatch, ...]
    next_offset: int
    total: int


def discover_candidates(entries):
    def order(entry):
        try:
            saved = datetime.fromisoformat(entry.saved_at_utc.replace("Z", "+00:00")).timestamp()
        except (ValueError, OSError):
            saved = 0
        return saved, entry.battle_record_id
    result = []
    for entry in sorted(entries, key=order, reverse=True):
        scopes = [key for key, exists in (("first", entry.has_first_half), ("middle", entry.has_middle_half), ("second", entry.has_second_half)) if exists]
        for scope in scopes or ["all"]:
            result.append(ReportCandidate(entry, ReportRange(entry.battle_record_id, scope)))
    return tuple(result)


# 正式角色目录中共享逻辑身份的主角变体和安魂曲战斗形态；禁止按名称推断。
_MEMBER_KEYS = {1046: 1051, 1056: 1004, 1091: 1004}


def member_key(character_id):
    """仅用于比较阵容，不替换队伍、战报、装备中的正式 ID。"""
    return _MEMBER_KEYS.get(character_id, character_id)


def member_keys(ids):
    return {member_key(cid) for cid in ids}


def member_names(names):
    """仅补齐缺失的显示名，已提供的实际形态名称优先。"""
    result = dict(names)
    for cid in names:
        result.setdefault(member_key(cid), names[cid])
    for alias, key in _MEMBER_KEYS.items():
        if key in result:
            result.setdefault(alias, result[key])
    return result


def member_difference(selected, reported):
    left, right = member_keys(selected), member_keys(reported)
    return ({cid for cid in selected if member_key(cid) not in right},
            {cid for cid in reported if member_key(cid) not in left})


def report_bindings(selected, evidence):
    """返回模板到战报的差异对；必须一一对应，且组件仅报告这些成员在队外。"""
    reported = evidence["team_character_ids"]
    if (evidence["ready"] or evidence.get("reason") != "axis_selected_outside_team"
            or len(reported) != 4 or len(member_keys(reported)) != 4
            or len(member_keys(selected)) != len(selected)
            or not member_keys(selected) <= member_keys(reported)):
        return ()
    actual = {member_key(cid): cid for cid in reported}
    pairs = tuple((cid, actual[member_key(cid)]) for cid in selected if cid not in reported)
    if (set(evidence.get("outside_character_ids", ())) != {cid for cid, _ in pairs}
            or set(evidence.get("fixed_character_ids", ())) != set(reported) - set(selected)):
        return ()
    return pairs


def classify_evidence(team, candidate, evidence, *, input_identity=()):
    ids = tuple(evidence["team_character_ids"])
    reason = evidence.get("reason")
    if len(team.character_ids) != 4 or len(member_keys(team.character_ids)) != 4:
        status, message = MatchStatus.INSUFFICIENT, "请先补齐队伍的四名正式成员"
    elif len(ids) == 4:
        exact = evidence["ready"] and set(ids) == set(team.character_ids)
        alias = report_bindings(team.character_ids, evidence)
        status = MatchStatus.MATCHED if exact or alias else MatchStatus.DIFFERENT
        message = "" if status == MatchStatus.MATCHED else "正式冻结阵容与所选队伍不同，请检查差异成员"
    elif reason in {"axis_team_changed", "axis_team_scope_conflict"}:
        status, message = MatchStatus.CONFLICT, "范围内队伍变化或半场冲突，请选择半场或缩小范围"
    else:
        status, message = MatchStatus.INSUFFICIENT, "缺少该范围的正式完整四人队伍证据"
    return TeamReportMatch(team, candidate, status, message, ids, evidence.get("source_input_digest"), input_identity)
