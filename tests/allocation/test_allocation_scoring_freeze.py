# 验证规则深冻结、唯一公式、批量操作和正式取消路径，合成数据不依赖账号。
from concurrent.futures import CancelledError
from copy import deepcopy
from dataclasses import asdict, FrozenInstanceError, replace
import inspect
import json
from pathlib import Path
from shutil import copyfile
from unittest.mock import patch

import pytest

from src.domain.allocation.scoring_rules import AllocationScoringRules
from src.optimizer.scoring import ScoringEngine
from src.services.allocation.inputs.context_builder import AllocationContextError, build_allocation_context, read_allocation_scoring_rules
from src.domain.allocation.inputs import OfficialStat, PropertyLimit
from src.services.allocation.execution import legacy_adapter as adapter
from src.services.characters.custom_character_service import create_custom_character
from src.storage.sqlite.static_game_data_dao import StaticGameDataDao
from src.storage.sqlite.user_data_dao import UserDataDao
from src.services.allocation.execution.legacy_adapter import run_legacy_allocation
from tests.allocation.test_allocation_solver import complete_role_candidates, selected_options
from tests.allocation.test_allocation_solver import fixture_context
from tests.allocation.test_allocation_solver import fixture_role
from tests.allocation.test_context import item, snapshot

NTE_TEST_TIER = "core"


def payload(main=80):
    return dict(gold_base_values={"Score": 1}, tape_main_stats_pool=["Main"],
                tape_main_stat_values={"Main": main}, tape_stat_values={"Score": 1},
                main_only_keywords=["Main"], stat_alias_mapping={"AliasScore": "Score"},
                benefit_one={"Score": 2}, benefit_alias_mapping={"AliasScore": "Score"},
                weight_pool=["Score", "Main"])


def full_context(rules=None, *, limits=False):
    role = replace(fixture_role(1, weight_id="Score"), substat_priorities=(),
                   property_limits=(PropertyLimit("Score", 1000, None),) if limits else ())
    candidates = list(complete_role_candidates(1, "Score", shape_a_score=.4))
    candidates[0] = replace(candidates[0], main_stats=(OfficialStat("Main", 80, False),))
    candidates = [replace(value, grid_count=5 if value.kind == "module" else 15) for value in candidates]
    candidates.append(replace(candidates[1], uid_slot=9, uid_serial=9, item_id="spare"))
    return replace(fixture_context((role,), tuple(candidates)),
                   scoring_rules=rules or AllocationScoringRules.from_data(payload()))


def forbid_default_io():
    from contextlib import ExitStack
    stack = ExitStack()
    for target in ("_load_stats", "_load_roles_from_sqlite"):
        stack.enter_context(patch.object(ScoringEngine, target, side_effect=AssertionError("default IO after freeze")))
    return stack


def test_same_frozen_public_candidate_survives_external_rule_mutation(tmp_path):
    path = tmp_path / "stats.json"
    path.write_text(json.dumps(payload()), encoding="utf-8")
    rules = read_allocation_scoring_rules(path)
    context = full_context(rules)
    role, core = context.roles[0], context.candidates[0]
    before = asdict(context)
    with forbid_default_io(), patch.object(ScoringEngine, "calculate_cartridge_score", autospec=True,
                side_effect=ScoringEngine.calculate_cartridge_score) as formula:
        first = adapter.score_allocation_candidate(context, role, core)
        path.write_text(json.dumps(payload(160)), encoding="utf-8")
        second = adapter.score_allocation_candidate(context, role, core)
        rebuilt = replace(context, scoring_rules=read_allocation_scoring_rules(path))
        third = adapter.score_allocation_candidate(rebuilt, role, core)
    assert (first, second, third) == (50.0, 50.0, 25.0)
    assert formula.call_count == 3
    assert asdict(context) == before
    assert rules.source_sha256 != rebuilt.scoring_rules.source_sha256


def test_nine_fields_are_detached_and_materializations_do_not_share_mutation():
    original = payload()
    rules = AllocationScoringRules.from_data(original)
    frozen = asdict(rules)
    fingerprint = rules.rule_sha256
    for value in original.values():
        value.clear()
    catalog = rules.to_stat_catalog()
    catalog.gold_base_values["Score"] = 900
    catalog.tape_main_values["Main"] = 160
    catalog.weight_pool.clear()
    assert asdict(rules) == frozen
    assert rules.rule_sha256 == fingerprint
    assert rules.to_stat_catalog().tape_main_values == {"Main": 80.0}
    with pytest.raises(FrozenInstanceError):
        rules.weight_pool = ("Other",)
    with pytest.raises(ValueError):
        AllocationScoringRules.from_data({})


def test_missing_or_invalid_rule_source_is_build_error_not_default_fallback(tmp_path):
    with forbid_default_io(), pytest.raises(AllocationContextError):
        read_allocation_scoring_rules(tmp_path / "missing.json")
    path = tmp_path / "bad.json"
    path.write_text('{"gold_base_values":[]}', encoding="utf-8")
    with forbid_default_io(), pytest.raises(AllocationContextError):
        read_allocation_scoring_rules(path)
    with pytest.raises(TypeError):
        replace(full_context(), scoring_rules={})


@pytest.mark.parametrize("quality", ["orange", "purple", "blue"])
def test_bulk_single_and_real_solver_selected_scores_use_same_engine(quality):
    context = full_context()
    context = replace(context, candidates=tuple(replace(c, quality=quality) for c in context.candidates))
    before = asdict(context)
    with forbid_default_io():
        bulk = adapter.score_allocation_candidates(context, context.roles[0], context.candidates)
        singles = {c.uid: adapter.score_allocation_candidate(context, context.roles[0], c) for c in context.candidates}
        result = run_legacy_allocation(context)
    assert bulk == singles
    assert selected_options(result)
    assert all(a.score == bulk[a.uid] for a in selected_options(result)[0].assignments)
    assert asdict(context) == before


def test_bulk_projects_only_requested_canonical_items_once():
    context = full_context()
    requested = (context.candidates[0], context.candidates[1], replace(context.candidates[0], main_stats=()))
    with forbid_default_io(), patch.object(adapter, "_project_candidate", wraps=adapter._project_candidate) as project, \
            patch.object(ScoringEngine, "__init__", autospec=True, side_effect=ScoringEngine.__init__) as constructor:
        scores = adapter.score_allocation_candidates(context, context.roles[0], requested)
    assert scores[context.candidates[0].uid] == 50
    assert project.call_count == 2
    assert constructor.call_count == 1
    with pytest.raises(ValueError):
        adapter.score_allocation_candidates(context, context.roles[0], (replace(context.candidates[0], uid_serial=999),))
    with pytest.raises(ValueError):
        adapter.score_allocation_candidates(context, replace(context.roles[0], effective_property_weights=()), requested)


def test_real_sqlite_builder_closes_daos_and_keeps_official_custom_role_inputs(tmp_path):
    from tests.allocation.static_release_helpers import ROOT as root
    static_path = tmp_path / "static.sqlite3"
    database = tmp_path / "user.sqlite3"
    copyfile(root / "data/game_static.sqlite3", static_path)
    rules = read_allocation_scoring_rules(root / "config/stats.json")
    with UserDataDao(database, account_id="scoring-freeze") as user, StaticGameDataDao(static_path) as static:
        custom = create_custom_character(database, "合成角色")
        custom_id = int(custom["character_id"])
        user.save_custom_character_shape_bonus(custom_id, shape_label="Type-4", property_values={"CritBase": 8})
        source = user.import_inventory_snapshot(snapshot(1, [item(101, 11, kind="module"), item(202, 22, kind="core")]))
        profile = user.create_optimization_profile("fixture", allocation_strategy="role_priority", characters=[
            dict(character_id=1003, ordinal=0, suit_requirement_mode="none", property_weights={"CritDamageBase": 1.5}),
            dict(character_id=custom_id, ordinal=1, suit_requirement_mode="none", property_weights={"CritDamageBase": .5}),
        ])
        context = build_allocation_context(user, static, scoring_rules=rules, snapshot_id=source,
                    profile_id=profile["profile_id"], profile_version=1, shared_database_path=tmp_path / "shared.sqlite3")
    before = asdict(context)
    with UserDataDao(database) as user:
        user.save_custom_character_shape_bonus(custom_id, shape_label="Type-2", property_values={"CritBase": 30})
        user.create_optimization_profile("later", allocation_strategy="role_priority", characters=[
            dict(character_id=1003, property_weights={"CritDamageBase": 99}, suit_requirement_mode="none")])
    with forbid_default_io(), patch.object(UserDataDao, "__init__", side_effect=AssertionError("late role DAO")), \
            patch.object(StaticGameDataDao, "__init__", side_effect=AssertionError("late static DAO")):
        scores = [adapter.score_allocation_candidates(context, role, context.candidates) for role in context.roles]
    assert all(scores)
    assert context.roles[1].extra_shape_label == "Type-4"
    assert asdict(context) == before




@pytest.mark.parametrize("stage", ["before", "projection", "blueprint", "inventory", "kernel_rerun", "dispatcher"])
def test_public_solve_cancels_at_real_stage_without_partial_success(stage):
    context = full_context(limits=stage == "kernel_rerun")
    if stage == "dispatcher":
        second = replace(context.roles[0], character_id=2, ordinal=2,
                         equipment=replace(context.roles[0].equipment, character_id=2))
        extras = tuple(replace(c, uid_slot=2, uid_serial=c.uid_serial + 10) for c in context.candidates)
        context = replace(context, roles=(context.roles[0], second), candidates=context.candidates + extras)
    before = asdict(context)
    checks, reached = 0, []
    def cancel():
        nonlocal checks
        checks += 1
        frame = inspect.currentframe().f_back
        frames = []
        while frame is not None:
            frames.append((Path(frame.f_code.co_filename).name, frame.f_code.co_name, frame.f_locals))
            frame = frame.f_back
        if stage == "before": match = checks == 1
        elif stage == "projection": match = any(name == "legacy_items" for _, name, _ in frames)
        elif stage == "blueprint": match = any(name == "solve_blueprints" for _, name, _ in frames)
        elif stage == "inventory": match = any(file == "scoring.py" and name == "checked" for file, name, _ in frames)
        elif stage == "kernel_rerun":
            # 统一回退wrapper之后，真实属性约束重求仍由_pinned持有seen；必须已进入重求内核。
            match = (any(file == "allocation_kernel.py" and name == "_execute_pinned" and values.get("seen")
                         for file, name, values in frames)
                     and any(file == "allocation_kernel.py" and name == "_execute_once" for file, name, _ in frames))
        else: match = any(file == "drive_candidate_ranker.py" and name == "_check_cancelled" for file, name, _ in frames)
        if match: reached.append((stage, checks))
        return bool(match)
    with forbid_default_io(), pytest.raises(CancelledError):
        run_legacy_allocation(context, cancel_check=cancel)
    assert reached and len(reached) == 1
    assert asdict(context) == before
    print(json.dumps(dict(cancel_stage=stage, checks=checks, reached=reached, partial_result=False, context_unchanged=True)))


def test_inventory_cancel_bounds_formula_work_and_owner_exception_is_unmodified():
    context = full_context()
    from src.integrations.scoring.equipment_score_backend import NativeEquipmentScorer
    calls = []
    original = NativeEquipmentScorer.batch
    def batch(self, items, *args, **kwargs):
        result = original(self, items, *args, **kwargs)
        if items:
            calls.append(len(items))
        return result
    # 原生批量评分完成一块后撤销，不依赖已退出热点路径的逐件 Python 评分方法。
    with forbid_default_io(), patch.object(NativeEquipmentScorer, "batch", batch), pytest.raises(CancelledError):
        run_legacy_allocation(context, cancel_check=lambda: bool(calls))
    assert len(calls) == 1 and calls[0] > 0
    sentinel = CancelledError("owner token revoked")
    def owner(): raise sentinel
    with pytest.raises(CancelledError) as error:
        run_legacy_allocation(context, cancel_check=owner)
    assert error.value is sentinel






def test_public_cancel_reaches_deferred_reservation_recovery():
    from src.domain.allocation.inputs import OfficialAttribute
    context = full_context()
    high = replace(context.roles[0], effective_property_weights=(("High", 1.), ("Other", .1)), priority_group=0)
    later = tuple(replace(high, character_id=i, ordinal=i, priority_group=1,
                    equipment=replace(high.equipment, character_id=i), effective_property_weights=(("Later", 1.), ("Other", .1))) for i in (2, 3))
    drives = []
    for index, original in enumerate(context.candidates[1:5]):
        for kind, high_value, low_value in ((0, .1, 1.), (1, .1, 1.), (2, .01, .01), (3, .01, .01)):
            drives.append(replace(original, uid_slot=9, uid_serial=index * 10 + kind + 1,
                sub_stats=((OfficialStat("High", high_value, False), OfficialStat("Later", low_value, False))
                           if kind < 2 else (OfficialStat("Other", low_value, False),))))
    cores = tuple(replace(context.candidates[0], uid_slot=i) for i in (1, 2, 3))
    rules = payload()
    rules["gold_base_values"] = {"High": 1, "Later": 1, "Other": 1}
    context = replace(context, roles=(high, *later), candidates=(*cores, *drives),
        attributes=(*context.attributes, OfficialAttribute("High", "High"), OfficialAttribute("Later", "Later"), OfficialAttribute("Other", "Other")),
        scoring_rules=AllocationScoringRules.from_data(rules))
    before = asdict(context)
    reached = []
    checks = 0
    def cancel():
        nonlocal checks
        checks += 1
        frame = inspect.currentframe().f_back
        while frame is not None:
            if Path(frame.f_code.co_filename).name == "role_priority_execution.py" and frame.f_code.co_name == "_check_cancelled":
                reached.append(frame.f_code.co_name)
                return True
            frame = frame.f_back
        return False
    with forbid_default_io(), pytest.raises(CancelledError):
        run_legacy_allocation(context, cancel_check=cancel)
    assert reached == ["_check_cancelled"] and asdict(context) == before
    print(json.dumps(dict(cancel_stage="deferred-reservation-recovery", checks=checks, reached=reached, partial_result=False, context_unchanged=True)))


@pytest.mark.parametrize("quality", ["orange", "purple", "blue"])
@pytest.mark.parametrize("zero_blacklist", [False, True])
def test_alias_percent_blacklist_and_main_weights_match_the_direct_sole_engine(quality, zero_blacklist):
    from src.domain.equipment.properties.stat_catalog import StatCatalog
    from src.models.equipment import Drive
    from src.domain.allocation.inputs import OfficialAttribute
    raw = payload()
    raw["gold_base_values"]["Percent%"] = 1
    raw["stat_alias_mapping"]["AliasPercent%"] = "Percent%"
    context = full_context(AllocationScoringRules.from_data(raw))
    role = replace(context.roles[0], effective_property_weights=(("Score", .5), ("PercentStat", 1.)),
        effective_main_property_weights=(("Main", .6),), substat_blacklist=("Score",), blacklist_zero_weight=zero_blacklist)
    context = replace(context, roles=(role,), attributes=(OfficialAttribute("Main", "Main"),
        OfficialAttribute("Score", "AliasScore"), OfficialAttribute("PercentStat", "AliasPercent%")),
        candidates=tuple(replace(c, quality=quality, sub_stats=(OfficialStat("Score", .4, False),
            OfficialStat("PercentStat", .03, True))) for c in context.candidates))
    before = asdict(context)
    with forbid_default_io():
        # 参考端直接调用原StatCatalog+公式，而非再次调用批量适配入口。
        engine = ScoringEngine(stat_catalog=StatCatalog.from_data(deepcopy(raw)), roles_db={})
        weights = {"AliasScore": .5, "AliasPercent%": 1.}
        zeros = ("AliasScore",) if zero_blacklist else ()
        maximum = engine.max_theoretical_weight(weights, zero_weight_stats=zeros)
        items, by_uid = adapter.legacy_items(context)
        expected = {by_uid[i.uid].uid: (engine.calculate_drive_score(i, weights, maximum, zero_weight_stats=zeros)
                    if isinstance(i, Drive) else engine.calculate_cartridge_score(
                        i, weights, maximum, {"Main": .6}, zero_weight_stats=zeros)) for i in items}
        actual = adapter.score_allocation_candidates(context, role, context.candidates)
        assert actual == expected == {c.uid: adapter.score_allocation_candidate(context, role, c) for c in context.candidates}
        assert all(i.sub_stats["AliasPercent%"] == 3. for i in items)
        if zero_blacklist:
            selected = selected_options(run_legacy_allocation(context))
            assert selected and all(a.score == actual[a.uid] for a in selected[0].assignments)
    assert asdict(context) == before
