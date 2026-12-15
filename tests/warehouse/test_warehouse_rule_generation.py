# 验证全角色规则直接生成和顶部参数绑定，手动规则不获得隐含智能计算。
from copy import deepcopy
from unittest.mock import MagicMock, Mock
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import pytest
from PySide6.QtWidgets import QApplication
from src.ui.equipment_management.intelligent_budget_bar import IntelligentBudgetBar
from src.domain.equipment.warehouse.intelligent_rules import generated_rules, RULE_SCHEME_VERSION
from src.services.inventory.recommendation import warehouse_rule_generation as module


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def test_manual_rules_leave_controls_disabled_and_cannot_acquire_hidden_actions(app):
    rules = [{'name':'人工保留', 'action':'keep', 'enabled':True}]
    before = deepcopy(rules)
    changed = Mock()
    bar = IntelligentBudgetBar(lambda:rules, changed)
    try:
        bar.refresh()
        assert not bar.amount.isEnabled() and not bar.grade.isEnabled()
        bar.amount.setValue(800)
        bar.grade.setValue(92)
        assert rules == before
        changed.assert_not_called()
    finally:
        bar.close();bar.deleteLater();app.processEvents()


def test_active_controls_share_rule_values_and_disable_immediately(app):
    rules = generated_rules({'grade':'SS'}, strong_set_name=None)
    future = next(r for r in rules if r.get('smart_kind')=='future')
    grade = next(r for r in rules if r.get('smart_kind')=='grade')
    bar = IntelligentBudgetBar(lambda:rules, lambda:bar.refresh())
    try:
        bar.refresh()
        bar.amount.setValue(800)
        bar.grade.setValue(92)
        assert future['target_inventory_size']==800 and grade['grade']=='92%'
        assert future['intelligent']['edited'] and grade['intelligent']['edited']
        future['target_inventory_size']=1200;grade['grade']='SSS';bar.refresh()
        assert bar.amount.value()==1200 and bar.grade.value()==70
        future['enabled']=False;grade['enabled']=False;bar.refresh()
        assert not bar.amount.isEnabled() and not bar.grade.isEnabled()
        future['enabled']=True;grade['enabled']=True;bar.refresh()
        assert bar.amount.isEnabled() and bar.grade.value()==70
        bar.no_extra.click()
        assert not grade['enabled'] and not bar.grade.isEnabled()
        bar.no_extra.click()
        assert grade['enabled'] and bar.grade.value() == 70
    finally:
        bar.close();bar.deleteLater();app.processEvents()


def test_generation_uses_static_catalog_and_keeps_top_settings_without_inventory(monkeypatch):
    dao = MagicMock()
    dao.__enter__.return_value=dao
    dao.list_suits.return_value=[{'suit_id':'Suit6','name_zh':'光套'}, {'suit_id':'Suit11','name_zh':'音速蓝刺猬'}]
    dao.list_shapes.return_value=[{'shape_id':'formal'}]
    monkeypatch.setattr(module,'StaticGameDataDao',lambda _, **kwargs:dao)
    monkeypatch.setattr(module,'legacy_shape_id',lambda _:'H_3')
    old = generated_rules({'grade':'SS','target_inventory_size':800},strong_set_name=None)
    before=deepcopy(old)
    result=module.generate_warehouse_rules('static',old)
    assert old==before and result['options']=={'rule_scheme_version':RULE_SCHEME_VERSION,'last_drive_grade':'SS'}
    assert next(r for r in result['rules'] if r.get('smart_kind')=='grade')['grade']=='SS'
    assert next(r for r in result['rules'] if r.get('smart_kind')=='future')['target_inventory_size']==800
    sonic=[r for r in result['rules'] if str((r.get('intelligent') or {}).get('key','')).startswith('combo:sonic:')]
    assert len(sonic)==5 and all(r['set_names']==['音速蓝刺猬'] for r in sonic)




def test_alternative_blueprints_are_deduplicated_and_not_added_as_simultaneous_demand():
    from src.solver.blueprint_utils import dedupe_blueprints_by_piece_signature
    from src.domain.equipment.warehouse.warehouse_recommendation import shape_demands
    first={'set_pieces':['H_2','H_2'],'extra_pieces':['V_2']}
    second={'set_pieces':['H_2'],'extra_pieces':['V_2','V_2']}
    blueprints=dedupe_blueprints_by_piece_signature([first,deepcopy(first),second])
    assert len(blueprints)==2
    assert shape_demands({'角色':blueprints})=={'角色':{'H_2':1.5,'V_2':1.5}}


def test_generation_failure_logs_cause_and_keeps_original_error(monkeypatch):
    from threading import Event
    from types import SimpleNamespace
    from src.integrations.static_catalog.static_catalog_release import StaticCatalogReleaseError
    from src.services.inventory.management import warehouse_management_editor as editor

    request = SimpleNamespace(account_id="fixture", generation=1, static="unused")
    cause = OSError(13, "fixture read denied")
    error = StaticCatalogReleaseError("static read failed", code="release_waiting")

    def fail(*args, **kwargs):
        raise error from cause

    logged = Mock()
    monkeypatch.setattr(editor, "generate_warehouse_rules", fail)
    monkeypatch.setattr(editor, "log_event", logged)
    config = {"preserve_rules": [], "recommendation": {"last_drive_grade": "SSS"}}
    before = deepcopy(config)
    with pytest.raises(StaticCatalogReleaseError) as caught:
        editor.generate_editor_rules(request, config, {}, Event(), lambda: None)
    assert caught.value is error and config == before
    assert logged.call_args.args[1] == "warehouse.rules_failed"
    fields = logged.call_args.kwargs
    assert fields["stage"] == "regenerate"
    assert fields["error_chain"][0]["code"] == "release_waiting"
    assert fields["error_chain"][1]["errno"] == 13
    assert fields["error_chain"][1]["error_type"] == "PermissionError"


@pytest.mark.parametrize(("score", "expected"), [
    (324.8, 86), (327.39, 88), (334.08, 90), (343, 96),
    (330.74, 88), (330.75, 90),  # 先按仓库分四舍五入，再把差距加倍。
    (0, 80), (300, 80), (315, 80), (350, 100), (351, 100),
    (None, None), (-1, None), (float("nan"), None), (float("inf"), None),
])
def test_automatic_drive_percent_doubles_gap_from_full_score(score, expected):
    from src.domain.equipment.warehouse.drive_retention import mapped_percent
    assert mapped_percent(score) == expected


def test_drive_percent_old_grades_and_manual_bounds():
    from src.domain.equipment.warehouse.intelligent_rules import normalize_dynamic
    from src.domain.equipment.warehouse.drive_retention import drive_percent
    assert drive_percent("ACE") == 80 and drive_percent("D") == 0
    for choice in ("0%", "91%", "100%"):
        assert normalize_dynamic({"smart_kind": "grade", "grade": choice})["grade"] == choice
    for invalid in ("101%", "-1%", "82.5%", True, None, "95", "none"):
        with pytest.raises(ValueError):
            normalize_dynamic({"smart_kind": "grade", "grade": invalid})


def test_percent_manual_and_off_survive_regeneration_and_auto_can_be_restored(app):
    from src.domain.equipment.warehouse.intelligent_rules import remembered_drive_grade
    from src.domain.equipment.eligibility.management_settings import normalize_warehouse_config
    rules = generated_rules({"grade": "95%", "auto_percent": True}, strong_set_name=None)
    def remembered():
        return remembered_drive_grade(normalize_warehouse_config({"preserve_rules": rules}))
    bar = IntelligentBudgetBar(lambda:rules, lambda:bar.refresh(), advice=lambda:{"score":334.08})
    try:
        bar.refresh()
        assert bar.grade.value() == 95 and remembered() is None
        bar.grade.setValue(75)
        assert remembered() == '75%'
        bar.no_extra.click()
        assert remembered() == 'none' and not bar.grade.isEnabled()
        bar.use_default.click()
        assert remembered() is None and bar.grade.value() == 90 and not bar.no_extra.isChecked()
    finally:
        bar.close()
        bar.deleteLater()
        app.processEvents()
