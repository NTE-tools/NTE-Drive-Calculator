# 验证配装优先、同组备用、跨属性优质词条与状态保护。
from dataclasses import replace

from src.domain.equipment.eligibility.management_settings import normalize_warehouse_config
from src.domain.equipment.warehouse.intelligent_rules import generated_rules, policy_from_rules
from src.domain.equipment.warehouse.warehouse_recommendation import WarehouseFact, recommend
from src.domain.equipment.warehouse.warehouse_targets import preview_summary


def drive(uid):
    return WarehouseFact(uid, "drive", "", "H_3", "", 3, "Gold",
                         (("暴击率%", 3), ("攻击力%", 4), ("伤害增加%", 3), ("防御力", 20)),
                         (("A", 26), ("future:attack", 25)), ("A",),
                         drive_main=(("攻击力", 10), ("生命值", 30)), reserve_evidence=True)


def tape(uid):
    return replace(drive(uid), kind="tape", area=15, shape_id="TAPE_15", suit_id="Suit3",
                   main_stat="治疗加成", drive_main=(), eligible_roles=(), unmatched_confirmed=True,
                   stats=(("生命值", 1000), ("暴击率%", 10), ("防御力%", 17.5), ("伤害增加%", 10)))


def run(items, target=0, *, enabled=True, baseline=(), grade="none", **kwargs):
    policy = policy_from_rules(generated_rules({"grade": grade}, strong_set_name=None))
    return recommend(items, selected_roles=["A"], demands={"A": {"H_3": 1}},
                     baseline_uids=frozenset(baseline), policy=policy, target_inventory_size=target,
                     reserve_options={"compact_reserves": enabled}, **kwargs)


def discarded(result):
    assert not result["violations"]
    return {row["uid"] for row in result["rows"] if row["decision"] == "discard"}


def test_outfit_precedes_extra_copies_and_equipped_is_never_available_as_spare():
    items = [drive("plan"), replace(drive("worn"), equipped=True),
             replace(drive("locked"), locked=True), drive("a"), drive("b"), drive("c")]
    result = run(items, baseline=["plan"])
    assert result["rows"][0]["decision"] == "lock"
    assert discarded(result) == {"c"}
    assert result["rows"][-1]["replacement_uids"] == ["a", "b"]
    assert not discarded(run(items, baseline=["plan"], incomplete=True))
    assert not discarded(run(items, enabled=False, grade="ACE"))
    assert not discarded(run(items, enabled="true", grade="ACE"))


def test_one_role_reaching_ace_is_a_hard_guard_even_with_many_copies():
    from types import SimpleNamespace
    from src.domain.equipment.warehouse.warehouse_rule_order import apply_ordered_rules

    items = [replace(drive(str(i)), eligible_roles=("A", "B"),
                     scores=(("A", 14), ("B", 24), ("future:attack", 20)))
             for i in range(8)]
    for enabled in (True, False):
        result = run(items, target=1, grade="ACE", enabled=enabled)
        assert not discarded(result)
        first = {"enabled": True, "smart_kind": "redundant", "action": "discard"}
        apply_ordered_rules(result, [SimpleNamespace(uid=i.uid) for i in items], [first],
                            matched_by_uid={i.uid: [] for i in items})
        assert not discarded(result)
        assert all(r["grade_qualified"] and r["decision"] == "keep" for r in result["rows"])
    assert len(discarded(run(items, target=1, grade="none"))) == 6


def test_shape_alone_and_current_scores_alone_are_not_sufficient_replacements():
    copies = [drive(str(i)) for i in range(5)]
    other = replace(drive("different"), drive_main=(("生命值", 30), ("防御力", 10)))
    utility = replace(drive("utility"), stats=drive("x").stats[:3] + (("环合强度", 12),),
                      scores=(("A", 26), ("future:attack", 25), ("future:reaction", 26)))
    no_future = replace(drive("none"), scores=(("A", 12),))
    assert discarded(run([*copies, other, utility, no_future])) == {"2", "3", "4"}


def test_unmapped_suit_never_implies_an_element_conflict():
    values = [replace(tape(str(n)), suit_id="Suit11", main_stat="光属性异能伤害增强%")
              for n in range(4)]
    assert not discarded(run(values))
    assert not any(row["element_conflict"] for row in run(values)["rows"])


def test_perfect_drive_keeps_one_of_each_exact_combination_outside_the_loadout():
    first = replace(drive("a"), scores=(("A", 30),))
    other = replace(first, uid="b", stats=first.stats[:3] + (("Other", 20),))
    copy = replace(other, uid="c")
    result = run([first, other, copy])
    assert discarded(result) == {"c"}
    assert ("b",) in result["rows"][2]["reserve_groups"]


def test_five_future_directions_ignore_all_flat_attributes():
    from src.domain.equipment.warehouse.warehouse_grouped_reserves import grouped_future_profiles
    profiles = {p["key"]: p for p in grouped_future_profiles()}
    for direction, fourth in (("attack", "攻击力%"), ("health", "生命值%"), ("defense", "防御力%"),
                              ("reaction", "环合强度"), ("topple", "倾陷强度")):
        weights = profiles["future:" + direction]["weights"]
        assert weights == {key: 1.0 for key in ("暴击率%", "暴击伤害%", "伤害增加%", fourth)}
    assert all({"攻击力", "生命值", "防御力"}.isdisjoint(p["weights"]) for p in profiles.values())


def test_weak_card_requires_comparable_alternative_and_never_seeds_a_reserve():
    mixed = tape("weak")
    strong = replace(mixed, uid="strong", stats=(
        ("防御力%", 17.5), ("环合强度", 60), ("倾陷强度", 60), ("攻击力", 80)),
        scores=(("future:heal_defense", 120),))
    assert run([mixed])["rows"][0]["decision"] == "review"
    assert not discarded(run([mixed, replace(strong, suit_id="Suit4")]))
    result = run([mixed, strong])
    assert discarded(result) == {"weak"}
    assert result["rows"][0]["replacement_uids"] == ["strong"]
    assert not discarded(run([mixed, replace(strong, equipped=True)]))
    assert not discarded(run([mixed, replace(strong, discarded=True)]))
    assert not discarded(run([mixed, strong], incomplete=True))
    assert not discarded(run([mixed, strong], budget_protected_uids={"weak"}))


def test_healing_support_and_hybrid_damage_cannot_replace_one_another():
    mixed = tape("weak")
    hybrid = replace(mixed, uid="hybrid", stats=(
        ("暴击率%", 10), ("暴击伤害%", 20), ("防御力%", 17.5), ("生命值", 800)),
        scores=(("future:defense", 80),))
    pure = replace(mixed, uid="pure", stats=(
        ("防御力%", 17.5), ("环合强度", 60), ("倾陷强度", 60), ("攻击力", 80)),
        scores=(("future:heal_defense", 120),))
    assert not discarded(run([mixed, hybrid]))
    result = run([mixed, hybrid, pure])
    assert discarded(result) == {"weak"}
    assert result["rows"][0]["replacement_uids"] == ["pure"]
    assert len(result["future_buckets"]) == 2


def test_two_crit_lines_require_alternatives_in_all_tied_directions():
    weak = replace(drive("weak"), eligible_roles=(), stats=(
        ("暴击率%", 3), ("暴击伤害%", 6), ("生命值", 80), ("攻击力", 10)))
    assert not discarded(run([weak, drive("attack")]))
    axes = {"attack": "攻击力%", "health": "生命值%", "defense": "防御力%",
            "reaction": "环合强度", "topple": "倾陷强度"}
    strong = [replace(weak, uid=key, stats=weak.stats[:3] + ((stat, 3),),
                      scores=(("future:" + key, 25),)) for key, stat in axes.items()]
    assert discarded(run([weak, *strong])) == {"weak"}


def test_double_crit_without_roles_needs_idle_matching_stats_even_when_scores_are_high():
    base = replace(tape("z"), main_stat="心灵伤害增强%", stats=(
        ("暴击率%", 8), ("暴击伤害%", 16), ("生命值%", 10), ("防御力%", 14)),
        scores=(("future:health", 80), ("future:defense", 80)))
    # 分别有更高分的生命和防御备用，但没有一张能同时保住双暴和这两条属性。
    others = [replace(base, uid=str(i), stats=base.stats[:2] + (base.stats[2 + i % 2], ("攻击力", 80)),
                      scores=(("future:health", 100), ("future:defense", 100))) for i in range(4)]
    assert not discarded(run([base, *others]))
    same = replace(base, uid="same", scores=(("future:health", 110), ("future:defense", 110)))
    result = run([base, *others, same])
    assert discarded(result) == {"z", "2", "3"}
    assert result["rows"][0]["idle_replacements"] == [("same",)]
    for change in ({"equipped": True}, {"locked": True}, {"discarded": True},
                   {"suit_id": "Suit4"}, {"main_stat": "治疗加成"}, {"reserve_evidence": False}):
        assert not discarded(run([base, *others, replace(same, **change)]))
    assert not discarded(run([base, *others, same], baseline=["same"]))
    assert not discarded(run([base, *others, same], rule_protection={"same": [("lock", "指定锁定")]}))
    assert discarded(run([replace(base, main_stat="光属性异能伤害增强%")])) == {"z"}


def test_current_double_crit_needs_better_score_for_each_role_not_just_the_best_one():
    base = replace(drive("z"), stats=(("暴击率%", 3), ("暴击伤害%", 6), ("攻击力%", 4), ("生命值", 120)),
                   scores=(("A", 24), ("future:attack", 17)))
    tied = [replace(drive(k), scores=(("A", 24), ("future:attack", 24))) for k in ("a", "b")]
    assert not discarded(run([*tied, base]))
    better = replace(base, uid="c", stats=base.stats[:3] + (("防御力", 24),),
                     scores=(("A", 26), ("future:attack", 26)))
    result = run([tied[0], better, base])
    assert discarded(result) == {"z"}
    assert result["rows"][-1]["idle_replacements"] == [("c",)]
    assert not discarded(run([*tied, base, replace(better, equipped=True)]))
    assert not discarded(run([*tied, base, replace(better, drive_main=(("攻击力", 20), ("生命值", 30)))]))
    assert not discarded(run([*tied, base, replace(better, shape_id="V_3")]))


def test_last_double_crit_survives_single_crit_upgrades_in_both_equipment_groups():
    for base in (drive("z"), replace(tape("z"), main_stat="心灵伤害增强%", eligible_roles=("A",))):
        weak = replace(base, stats=(("暴击率%", 3), ("暴击伤害%", 6), ("攻击力%", 4), ("生命值", 120)),
                       scores=(("A", 24), ("future:attack", 17)))
        singles = [replace(base, uid=k, stats=drive(k).stats, scores=(("A", 26), ("future:attack", 26)))
                   for k in ("a", "b")]
        assert not discarded(run([*singles, weak]))
        upgrade = replace(weak, uid="u", stats=weak.stats[:3] + (("防御力%", 4),),
                          scores=(("A", 27), ("future:attack", 27), ("future:defense", 23)))
        result = run([singles[0], upgrade, weak])
        assert discarded(result) == {"z"}
        assert ("u",) in result["rows"][-1]["idle_replacements"]
        for change in ({"equipped": True}, {"locked": True}, {"discarded": True}, {"quality": "Purple"}):
            assert "z" not in discarded(run([*singles, weak, replace(upgrade, **change)]))
        assert not discarded(run([*singles, weak, upgrade], baseline=["u"]))


def test_double_crit_duplicates_keep_one_stable_idle_copy_and_bind_remaining_discards():
    base = replace(drive("z"), stats=(("暴击率%", 3), ("暴击伤害%", 6), ("攻击力%", 4), ("生命值", 120)),
                   scores=(("A", 24), ("future:attack", 17)))
    copies = [replace(base, uid="x", stats=base.stats[::-1]), replace(base, uid="y"), base]
    others = [drive("a"), drive("b"), replace(base, uid="locked", locked=True)]
    for order in (copies, copies[::-1]):
        result = run([*others, *order])
        assert discarded(result) == {"y", "z"}
        for row in result["rows"]:
            if row["uid"] in {"y", "z"}:
                assert ("x",) in row["idle_replacements"]
                assert "locked" not in row["replacement_uids"]
    for change in ({"quality": "Purple"}, {"shape_id": "V_3"},
                   {"drive_main": (("攻击力", 12), ("生命值", 30))},
                   {"stats": base.stats[:3] + (("生命值", 100),)}):
        assert "z" not in discarded(run([*others, base, replace(base, uid="x", **change)]))


def test_double_crit_checks_each_tied_best_role_and_preserves_lower_role_coverage():
    policy = policy_from_rules(generated_rules({"grade": "none"}, strong_set_name=None))
    args = dict(selected_roles=["A", "B"], demands={k: {"H_3": 1} for k in ("A", "B")},
                baseline_uids=frozenset(), policy=policy, reserve_options={"compact_reserves": True})
    a = replace(drive("a"), eligible_roles=("A", "B"), scores=(("A", 20), ("B", 26), ("future:attack", 25)))
    b = replace(a, uid="b", stats=(("暴击率%", 3), ("暴击伤害%", 6), ("攻击力%", 4), ("防御力", 20)),
                scores=(("A", 27), ("B", 18), ("future:attack", 23)))
    z = replace(b, uid="z", stats=b.stats[:3] + (("生命值", 120),),
                scores=(("A", 24), ("B", 24), ("future:attack", 17)))
    assert not discarded(recommend([a, b, z], **args))
    lower = replace(z, scores=(("A", 24), ("B", 22), ("future:attack", 17)))
    assert discarded(recommend([a, b, lower], **args)) == {"z"}
    assert not discarded(recommend([replace(a, scores=(("A", 20), ("B", 22), ("future:attack", 25))),
                                     b, lower], **args))


def test_different_roles_may_need_different_idle_replacements():
    policy = policy_from_rules(generated_rules({"grade": "none"}, strong_set_name=None))
    values = [replace(drive(uid), stats=(("暴击率%", 3), ("暴击伤害%", 6), ("攻击力%", 4), ("生命值", 120)),
                      eligible_roles=("A", "B"), scores=(("A", a), ("B", b), ("future:attack", a)))
              for uid, a, b in [("a", 28, 16), ("b", 25, 24), ("z", 24, 24)]]
    args = dict(selected_roles=["A", "B"], demands={k: {"H_3": 1} for k in ("A", "B")},
                baseline_uids=frozenset(), policy=policy, reserve_options={"compact_reserves": True})
    assert not discarded(recommend(values, **args))
    values[1] = replace(values[1], scores=(("A", 23), ("B", 25), ("future:attack", 25)))
    result = recommend(values, **args)
    assert discarded(result) == {"z"}
    assert result["rows"][-1]["idle_replacements"] == [("a",), ("b",)]


def test_near_perfect_non_crit_drives_need_idle_upgrade_without_grade_protection():
    base = replace(drive("z"), scores=(("A", 29.52), ("future:attack", 25)))
    tied = [replace(base, uid=k) for k in ("a", "b")]
    assert not discarded(run([*tied, base]))
    better = replace(base, uid="c", scores=(("A", 30), ("future:attack", 26)))
    assert discarded(run([tied[0], better, base])) == {"z"}
    assert not discarded(run([*tied, base, better], baseline=["c"]))
    assert not discarded(run([tied[0], better, base], grade="ACE"))


def test_flat_stats_never_open_a_bucket_even_with_high_scores():
    for flat in ("攻击力", "防御力", "生命值"):
        weak = replace(drive(flat), stats=(("暴击率%", 10), ("伤害增加%", 10), (flat, 200), ("攻击力" if flat != "攻击力" else "防御力", 80)))
        result = run([weak])
        assert result["future_buckets"] == []
        assert result["rows"][0]["decision"] == "keep"  # 现有角色的正式备用仍然有效。


def test_all_triple_crit_damage_copies_are_protected_outside_spare_quotas():
    for base in (tape("base"), drive("base")):
        for flat in ("攻击力", "生命值", "防御力"):
            stats = (("暴击率%", 10), ("暴击伤害%", 20), ("伤害增加%", 10), (flat, 80))
            values = [replace(base, uid=str(i), stats=stats, discarded=i == 0,
                              main_stat="心灵伤害增强%" if base.kind == "tape" else "")
                      for i in range(8)]
            for enabled in (True, False):
                result = run(values, 1, enabled=enabled)
                assert not discarded(result)
                assert all(r["priority_combo"] and r["decision"] in {"keep", "lock"}
                           for r in result["rows"])
                assert result["future_buckets"] == []
                assert result["current_buckets"] == []


def test_mandatory_winner_keeps_lock_and_leaves_regular_reserves_available():
    winner = replace(drive("winner"), stats=(
        ("暴击率%", 3), ("暴击伤害%", 6), ("伤害增加%", 3), ("防御力", 24)),
        scores=(("A", 30), ("future:attack", 28)))
    result = run([winner, drive("a"), drive("b"), drive("c")], enabled=False)
    assert result["rows"][0]["decision"] == "lock"
    assert result["current_buckets"][0]["required_uids"] == ["a", "b"]
    assert all("winner" not in group["required_uids"] for group in result["future_buckets"])


def test_distinct_secondary_signatures_compete_within_one_direction():
    first = replace(drive("a"), eligible_roles=(), stats=(
        ("暴击率%", 3), ("攻击力%", 4), ("伤害增加%", 3), ("防御力", 30)))
    second = replace(first, uid="b", stats=(
        ("暴击伤害%", 6), ("攻击力%", 4), ("暴击率%", 3), ("生命值", 400)))
    third = replace(first, uid="c", stats=(
        ("暴击伤害%", 6), ("攻击力%", 4), ("伤害增加%", 3), ("攻击力", 30)),
        scores=(("future:attack", 19),))
    result = run([first, second, third])
    assert len(result["future_buckets"]) == 1
    assert discarded(result) == {"c"}
    assert not discarded(run([first, second, replace(third, scores=())]))


def test_element_conflict_precedes_automatic_protection_but_never_overrides_existing_ownership():
    from src.domain.equipment.warehouse.warehouse_recommendation import SUIT_ELEMENT_MAINS

    ordinary = tape("base")
    for suit, corresponding in SUIT_ELEMENT_MAINS.items():
        common = {"心灵伤害增强%", "治疗加成", "环合强度", "倾陷强度", "攻击力%", "防御力%", "生命值%", "暴击率%", "暴击伤害%"}
        for main in set(SUIT_ELEMENT_MAINS.values()) | common:
            item = replace(ordinary, suit_id=suit, main_stat=main)
            expected = (main != corresponding and main not in common
                        and (suit, main) != ("Suit6", "咒属性异能伤害增强%"))
            assert bool(discarded(run([item]))) == expected
    wrong = replace(ordinary, main_stat="灵属性异能伤害增强%")
    for change in ({"locked": True}, {"equipped": True}, {"reserve_evidence": False}, {"discarded": True}):
        assert not discarded(run([replace(wrong, **change)]))
    assert not discarded(run([wrong], baseline=["base"]))
    assert not discarded(run([wrong], incomplete=True))
    assert not discarded(run([wrong], rule_protection={"base": [("keep", "手动保留")]}))


def test_priority_combo_beats_mismatch_and_discard_rule_in_both_warehouse_modes():
    from types import SimpleNamespace
    from src.domain.equipment.warehouse.warehouse_rule_order import apply_ordered_rules

    for fourth in ("攻击力", "生命值", "防御力", "防御力%", "生命值%", "攻击力%", "环合强度", "倾陷强度"):
        for base in (tape("t"), drive("d")):
            item = replace(base, main_stat="灵属性异能伤害增强%" if base.kind == "tape" else "",
                           stats=(("暴击率%", 8), ("暴击伤害%", 16), ("伤害增加%", 8), (fourth, 10)))
            for enabled in (True, False):
                result = run([item], 1, enabled=enabled)
                rule = {"enabled": True, "action": "discard"}
                apply_ordered_rules(result, [SimpleNamespace(uid=item.uid)], [rule],
                                    matched_by_uid={item.uid: [rule]})
                row = result["rows"][0]
                assert row["priority_combo"] and row["decision"] in {"keep", "lock"}
                assert "winning_rule" not in row
                assert run([item], baseline=[item.uid], enabled=enabled)["rows"][0]["decision"] == "lock"
    bad = replace(tape("bad"), main_stat="灵属性异能伤害增强%", stats=(
        ("暴击率%", 8), ("暴击伤害%", 16), ("伤害增加%", 0), ("攻击力%", 8)))
    assert not run([bad])["rows"][0].get("priority_combo")


def test_psychic_mandatory_combinations_do_not_compete_for_reserve_slots():
    values = []
    for stat in ("攻击力%", "生命值%", "防御力%", "环合强度", "倾陷强度"):
        for n in range(4):
            values.append(replace(tape(stat + str(n)), quality="Purple", main_stat="心灵伤害增强%",
                                  stats=(("暴击率%", 8), ("暴击伤害%", 16), ("伤害增加%", 8), (stat, 800)),
                                  scores=(("future:attack", 100), ("future:health", 100))))
    result = run(values, 1)
    assert not discarded(result)
    assert all(r["decision"] == "keep" for r in result["rows"])


def test_options_require_explicit_boolean_and_enabled_policy():
    rules = generated_rules({"grade": "ACE"}, strong_set_name=None)
    config = normalize_warehouse_config({"recommendation": {"compact_reserves": "true"}, "preserve_rules": rules})
    assert not config["recommendation"].get("compact_reserves")
    config["recommendation"]["compact_reserves"] = True
    assert normalize_warehouse_config(config)["recommendation"]["compact_reserves"]
    config["preserve_rules"] = []
    assert not normalize_warehouse_config(config)["recommendation"].get("compact_reserves")


def test_preview_summary_counts_net_changes():
    result = run([drive("new"), drive("other"), drive("third"), replace(drive("old"), discarded=True)], 2)
    for row in result["rows"]:
        row.update(kind="drive", original_discarded=row["uid"] == "old")
    summary = preview_summary(result)
    assert (summary["retained"], summary["discard"], summary["drives"]) == (2, 1, 1)
    assert summary["excess"] == 0


def test_integer_percent_is_inclusive_for_any_role_with_both_warehouse_strategies():
    facts = [replace(drive(str(i)), eligible_roles=("A", "B"),
                     scores=(("A", 12), ("B", 28.5), ("future:attack", 20))) for i in range(8)]
    for grouped in (True, False):
        result = run(facts, grade="95%", enabled=grouped)
        assert all(row["grade_qualified"] for row in result["rows"])
        assert not discarded(result)
        higher = run(facts, grade="96%", enabled=grouped)
        assert not any(row["grade_qualified"] for row in higher["rows"])
        assert discarded(higher)
        assert not discarded(run(facts, grade="ACE", enabled=grouped))
