# 用隔离账号与随包组件验证主角变体和战斗形态的战报匹配，不改写队伍或历史。
from dataclasses import replace

import pytest

from src.domain.teams.models import TeamDraft, Team
from src.domain.teams.report_matching import MatchStatus, classify_evidence, member_difference, member_key, member_names
from src.integrations.static_catalog.static_catalog_release import static_catalog_read_unit
from src.services.allocation.axis.team_axis_selection import validate_team_group
from src.services.teams.report_matching import TeamReportMatchingService
from src.storage.sqlite.user_data_dao import UserDataDao
from tests.allocation.axis_team_fixture import attach_native_team
from tests.battle_report.analysis.axis_evaluation_catalog_fixture import ROOT, create_axis_catalog_case


@pytest.mark.parametrize("saved,actual,form", [(1046, 1051, 1004), (1051, 1046, 1004),
                                              (1051, 1051, 1056), (1051, 1046, 1091)])
def test_variant_matching_real_component(tmp_path, saved, actual, form):
    case = create_axis_catalog_case(tmp_path)
    ids = (1072, 1003, form, actual)
    attach_native_team(case, ids)
    deps = replace(case["dependencies"], generation=0)
    with UserDataDao(deps.user_database_path) as dao:
        team = dao.save_team(TeamDraft("Zero", (saved, 1004, 1003, 1072)))
        before = tuple(dao._db().iterdump())
    service = TeamReportMatchingService(dependencies=deps, context_is_current=lambda _: True)
    candidate = service.discover().candidates[0]
    single = service.match_page(team, (candidate,)).results[0]
    assert single.status == MatchStatus.MATCHED, single.reason
    assert set(single.report_character_ids) == set(ids)
    assert single.team.character_ids == team.character_ids
    assert service.match_page(team, (candidate, candidate)).results == (single, single)
    with UserDataDao(deps.user_database_path) as dao:
        assert before == tuple(dao._db().iterdump())


def test_zero_never_satisfies_two_slots():
    team = Team("id", "test", (1046, 1051, 1003, 1004), 1)
    result = classify_evidence(team, None, dict(ready=True, team_character_ids=team.character_ids))
    assert result.status != MatchStatus.MATCHED


def test_all_static_identities_have_exactly_one_team_template():
    with static_catalog_read_unit(ROOT / "data/game_static.sqlite3") as unit:
        roles = unit.dao.list_role_template_characters()
        templates = {r["logical_character_key"]: r["character_id"] for r in roles}
        assert len(templates) == len(roles)
        for row in unit.dao.list_characters():
            if row["logical_character_key"] in templates:
                assert member_key(row["character_id"]) == templates[row["logical_character_key"]]


def test_unrelated_differences_and_conflicting_evidence_remain_blocked():
    team = Team("id", "test", (1046, 1004, 1003, 1072), 1)
    assert member_names({1051: "Zero", 1004: "A", 1091: "B"}) == {1051: "Zero", 1046: "Zero", 1004: "A", 1056: "A", 1091: "B"}
    reported = (1051, 1056, 1003, 1008)
    assert member_difference(team.character_ids, reported) == ({1072}, {1008})
    evidence = dict(ready=False, reason="axis_selected_outside_team", team_character_ids=reported,
                    outside_character_ids=(1046, 1004, 1072), fixed_character_ids=(1051, 1056, 1008))
    assert classify_evidence(team, None, evidence).status == MatchStatus.DIFFERENT
    evidence.update(team_character_ids=(1051, 1056, 1003, 1072), reason="axis_team_scope_conflict",
                    outside_character_ids=(1046, 1004), fixed_character_ids=(1051, 1056))
    assert classify_evidence(team, None, evidence).status != MatchStatus.MATCHED
    evidence.update(reason="axis_selected_outside_team", fixed_character_ids=())
    assert classify_evidence(team, None, evidence).status != MatchStatus.MATCHED
    for alias in (1051, 1056, 1091):
        with pytest.raises(ValueError, match="重复角色"):
            validate_team_group([team, Team("other", "other", (alias, 1010, 1020, 1008), 1)])


@pytest.mark.parametrize("cid", [1046, 1056, 1091])
def test_variant_capture_only_uses_own_observation(tmp_path, cid):
    from src.observability import OperationContext
    from src.services.battle_report.persistence import BattleReportPersistenceDependencies, BattleReportPersistenceService
    from tests.battle_report.capture.test_battle_capture_build_freeze import native_snapshot, scoped

    deps = BattleReportPersistenceDependencies("fixture", tmp_path / "db.sqlite3", 3, ROOT / "data/game_static.sqlite3")
    service = BattleReportPersistenceService(dependencies=deps, context_is_current=lambda _: True,
                                             operation_context=OperationContext.create("battle_report"))
    service.begin_capture(capture_operation_id="capture", captured_at_utc="2026-09-11T00:00:00Z", capture_source="native")
    native = native_snapshot()
    native["domains"]["team"]["records"] = [{"CharacterItems": [{"ItemID": str(cid)}]}]
    native["selection"]["character_ids"] = [cid]
    native["inventory_projection"]["items"] = []
    profile = dict(character_id=cid, character_level=70, breakthrough_stage=5, awakening_level=0,
                   awakening_selection_initialized=True, selected_awaken_effect_ids=[], fork_observed=True,
                   fork_id=None, likeability_level=1, likeability_level_10_enabled=False)
    native["character_projection"]["profiles"] = [profile]
    for attempt in ("1", "2"):
        if attempt == "2":
            del profile["character_level"]
        snapshot = scoped(native)
        snapshot["scopes"]["combat"]["attempt_id"] = attempt
        service.bind_runtime_snapshot(capture_operation_id="capture", snapshot=snapshot)
        with UserDataDao(deps.user_database_path) as dao:
            combat = dao.load_battle_capture_build("capture")["native_scope_builds"]["combat"]
            assert not dao.list_character_profiles(include_inactive=True)
        if attempt == "1" and cid == 1046:
            row = combat["profiles"][str(cid)]
            assert row["character_id"] == cid and row["character_level"] == 70 and row["fork_id"] is None
            assert combat["stat_snapshots"][str(cid)]
        else:
            assert not combat["profiles"] and cid in combat["unavailable_character_ids"]
