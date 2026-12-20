# 四语切换只更新展示，冻结的卡带评分、自选顺序和推荐身份不随译文变化。
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from src.domain.equipment.scoring.crit_threshold import deepest_stat_priority_pool, stat_priority_match_depth
from src.domain.equipment.warehouse.intelligent_rules import generated_rules, policy_from_rules
from src.domain.equipment.warehouse.warehouse_recommendation import WarehouseFact, recommend
from src.features.allocation.selection.gear_choices import GearChoiceCombo, choice_value
from src.features.allocation.selection.role_selector import RoleSelector
from src.features.inventory.warehouse.display.recommendation_cards import RecommendationCardModel
from src.integrations.preferences.locale_files import LocaleFiles
from src.ui.common.display_projection import set_display_catalog
from src.ui.common.gear_text import loadout_caption, matches_caption
from src.ui.common.live_language import LiveCatalog, refresh_language
from src.ui.equipment.equipment_presentation import EquipmentPresentation

NTE_TEST_TIER = "core"


def test_language_keeps_frozen_card_choices_and_recommendation(tmp_path):
    app = QApplication.instance() or QApplication([])
    files = LocaleFiles(Path(__file__).resolve().parents[2]/"assets/locales", tmp_path/"patches")
    window = QWidget()
    live = window.text_catalog = LiveCatalog(files.base)
    window._language_excluded = frozenset()
    window._nav_buttons = {}
    set_display_catalog(files.base)
    try:
        selector = RoleSelector(window, text_catalog=live)
        selector.all_roles = {"早雾": {}, "自定义": {"is_custom": True}}
        state = dict(_display_name="早雾", _role_name="早雾", _character_id=1003)
        role_button = QPushButton(loadout_caption(live, state, "slot:1", live.render(
            "inventory.equipment.role.score", score="91.0")), window)
        weights = {"暴击率%": 1.25, "暴击伤害%": 1}
        stats = {"暴击率%": 5, "暴击伤害%": 10, "伤害增加%": 3}
        suit = "「真红：双生蝶」"
        presentation = EquipmentPresentation(
            app_context=SimpleNamespace(paths=SimpleNamespace(game_ui_asset_root=tmp_path)),
            dialog_parent=window)
        card = presentation.equipment_card(suit, "攻击力%", stats, None, "test", weights, score_info=(91, "A"))
        card.setParent(window)
        model = RecommendationCardModel(window, text_catalog=live)
        model.rows["test"] = dict(kind="tape", decision="keep", best_current_score=91,
                                  current_scores={"早雾": 91}, area=10)
        model.views["test"] = dict(display_name=suit, kind="core", main_stats=[],
                                   sub_stats=[dict(label="暴击率%", value="+5%", weight=1.25)])
        model.bases["test"] = ""
        model.set_visible(["test"])
        model.checked.add("test")
        frozen = deepcopy((model.rows, model.views, stats, weights))
        for locale in ("en-US", "ko-KR", "zh-Hant", "zh-CN"):
            refresh_language(window, files.load(locale))
            labels = [label.text() for label in card.findChildren(QLabel)]
            info = model.data(model.index(0))
            expected = {"zh-CN": "伤害增加%", "zh-Hant": "通用傷害增強%",
                        "ko-KR": "통용 피해 증강%", "en-US": "Universal DMG Bonus%"}
            assert any(text.startswith(expected[locale] + " 3") for text in labels), labels
            assert "91.0" in role_button.text()
            assert loadout_caption(live, dict(state, _is_custom_role=True), "slot:1") == "早雾"
            assert loadout_caption(live, dict(state, _loadout_slot_name="早雾"), "slot:1") == "早雾"
            if locale == "en-US":
                assert "早雾" not in role_button.text()
                assert matches_caption(live, model.views["test"], "crit rate")
                assert "CRIT Rate%" in info and "CRIT Rate%" in " ".join(labels)
                assert suit not in info and suit not in labels
            if locale == "zh-CN":
                assert suit in labels and "暴击率%" in info
            assert "91.0" in labels and "A" in labels
            assert model.data(model.index(0), Qt.UserRole) == "test" and model.checked == {"test"}
            assert (model.rows, model.views, stats, weights) == frozen
            selected = []
            row = selector._build_multi_select_row("stats", list(weights), selected, " > ")
            row.setParent(window)
            combo = row.findChild(GearChoiceCombo)
            for index in range(2):
                combo.setCurrentIndex(index)
                combo.activated.emit(index)
                row.findChild(QPushButton, "btnAction").click()
            assert selected == list(weights)
            pool = deepest_stat_priority_pool(
                [{"暴击率%": 9, "攻击力": 25}, stats],
                lambda candidate: stat_priority_match_depth(key in candidate for key in selected),
                require_match=True)
            assert pool == [stats]
            for table, value in (("equipment_suit", suit), ("fork_item", "永恒圆舞曲")):
                choice = GearChoiceCombo(window)
                selector._fill_search_combo(choice, [value], value, table=table)
                assert choice_value(choice) == value
                choice.setEditText("")
                assert choice_value(choice) == ""
    finally:
        set_display_catalog(None)
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()


def test_recommendation_decisions_and_replacements_are_language_independent(tmp_path):
    files = LocaleFiles(Path(__file__).resolve().parents[2]/"assets/locales", tmp_path/"patches")
    facts = [WarehouseFact(str(i), "tape", "Suit6", "TAPE_15", "生命值%", 15, "Gold",
                           (("暴击率%", 8), ("暴击伤害%", 16)), (("早雾", 120-i),), ("早雾",))
             for i in range(6)]
    rules = generated_rules({"grade": "SSS"}, strong_set_name="失落光芒", all_sets=["失落光芒"])

    def project(locale):
        result = recommend(facts, selected_roles=["早雾"], demands={}, baseline_uids=frozenset({"0"}),
                           policy=policy_from_rules(rules), text_catalog=files.load(locale))
        return [(r["uid"], r["decision"], r["replacement_uids"], r["dynamic_rule_matches"])
                for r in result["rows"]]

    baseline = project("zh-CN")
    assert len(baseline) == len(facts)
    for locale in ("en-US", "zh-Hant", "ko-KR"):
        assert project(locale) == baseline


def test_warehouse_translated_search_intersects_property_filter(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from src.domain.inventory.warehouse_filter import WarehouseFilterSpec
    from src.features.inventory.warehouse import controller

    files = LocaleFiles(Path(__file__).resolve().parents[2]/"assets/locales", tmp_path/"patches")
    items = [dict(uid=uid, search_text="暴击率", kind="core", sub_stats=[
        dict(property_id=uid, label="暴击率")]) for uid in ("a", "b")]
    original = deepcopy(items)
    spec = WarehouseFilterSpec(sub_property_ids=frozenset({"a"}), sub_stat_match_counts=frozenset({1}))
    page = SimpleNamespace(_warehouse_all_items=items, _warehouse_filter_spec=spec,
                           warehouse_search=Mock(), warehouse_model=Mock(), warehouse_summary=Mock(),
                           warehouse_filter_btn=Mock(), warehouse_hint=Mock())
    monkeypatch.setattr(controller, "refresh_conflict_summary", lambda _: None)
    for locale, query in (("zh-CN", "暴击率"), ("en-US", "CRIT Rate"), ("en-US", "暴击率")):
        page.text_catalog = files.load(locale)
        page.warehouse_search.text.return_value = query
        controller._apply_warehouse_filters(page)
        assert page.warehouse_model.set_items.call_args.args == ([original[0]],)
        assert page._warehouse_filter_spec == spec and items == original
