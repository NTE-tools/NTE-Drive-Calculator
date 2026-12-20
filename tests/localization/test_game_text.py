# 验证国际服映射、身份隔离、原文回退和热切换；不打开账号库。
import json
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QComboBox, QWidget

from src.integrations.preferences.game_text import game_value
from src.integrations.preferences.locale_files import LocaleFiles
from src.ui.common.display_projection import set_display_catalog
from src.ui.common.game_text import game_text
from src.ui.common.live_language import LiveCatalog, refresh_language
from src.ui.common.text_catalog import plain_label
from tools.i18n.game_text import PARAM, compatible_format, resolve, text_id


ROOT = Path(__file__).resolve().parents[2]
NTE_TEST_TIER = "core"


@pytest.mark.parametrize("locale", ["zh-Hant", "en-US", "ko-KR"])
def test_packaged_values_roundtrip_by_identity_and_fallback(locale):
    doc = json.loads((ROOT/"assets/locales"/(locale+".json")).read_bytes())
    assert doc["locale"] == locale
    records = doc["game"]["messages"] | doc["game"]["overrides"]
    assert records
    for uid, (original, value) in records.items():
        table, *pk, field = json.loads(uid)
        assert text_id(table, pk, field) == uid
        assert value.strip() and compatible_format(original, value)
        # 独立检查真实格式参数，即便展示标记经过人工核验也不能改变量。
        assert sorted(x for x in PARAM.findall(original) if not x.startswith("<")) == sorted(
            x for x in PARAM.findall(value) if not x.startswith("<")
        )
        assert game_value(locale, table, pk, field, original) == value
        assert game_value(locale, table, pk, field, original+"!") == original+"!"
        assert not any(x in uid.casefold() for x in ("ellie", "nimo"))
    assert game_value(locale, "character", [999999], "name_zh", "早雾") == "早雾"
    assert game_value(locale, "fork_item", ["fork_nitsa"], "name_zh", "e8=Q#") == "e8=Q#"


def test_namespace_mismatch_never_matches_another_table():
    source = dict(method="db", key="k", table="/Game/Text/ST_A.ST_A", source="x")
    assert resolve(source, {"k":["ST_B"]}, {"zh-CN":{"ST_B":{"k":"x"}}})[1] == "namespace"
    assert resolve(source, {"k":["ST_A"]}, {"zh-CN":{"ST_A":{"k":"y"}}})[1] == "source_changed"


def test_switch_only_updates_bound_game_caption_and_preserves_input(tmp_path):
    app = QApplication.instance() or QApplication([])
    files = LocaleFiles(ROOT/"assets/locales", tmp_path/"patches")
    window = QWidget()
    window.text_catalog = LiveCatalog(files.base)
    window._language_excluded = frozenset({"早雾"})
    window._nav_buttons = {}
    set_display_catalog(files.base)
    try:
        name = game_text(window.text_catalog, "character", 1003, "早雾")
        label = plain_label(name, window)
        user = plain_label("早雾", window)
        combo = QComboBox(window)
        combo.addItem(name, 1003)
        changed = []
        combo.currentTextChanged.connect(changed.append)
        for locale in ("en-US","ko-KR","zh-Hant","zh-CN"):
            snapshot = files.load(locale)
            refresh_language(window, snapshot)
            expected = game_value(locale, "character", [1003], "name_zh", "早雾")
            if locale == "en-US":
                assert expected != "早雾"
            assert combo.currentText() == label.text() == expected
            assert user.text() == "早雾" and combo.currentData() == 1003 and not changed
            assert type(game_text(snapshot, "character", 1003, "早雾")) is str
    finally:
        set_display_catalog(None)
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()


def test_reviewed_game_markup_cannot_authorize_another_pair():
    assert not compatible_format("<NumGreen>1</>", "one")
    assert not compatible_format("{0} <NumGreen>1</>", "{1} <NumGreen>1</>")
    assert not compatible_format("%s", "%d")
    from src.features.static_catalog.domain_pages.characters.skill_caption import plain
    assert plain("<Red><금고 털기 대작전></>") == "<금고 털기 대작전>"


def test_catalog_character_bindings_and_expansion_survive_switch(tmp_path):
    from src.features.static_catalog.domain_pages.characters.builds import CharacterBuildView, CharacterAwakeningView
    from src.features.static_catalog.domain_pages.equipment.page import ExpandableCard
    from src.features.static_catalog.domain_pages.forks.components import material_cost_text
    from src.services.static_catalog.characters.service import StaticCatalogCharacterService
    from src.services.static_catalog.common.terminology import StaticCatalogTerminologyService
    from src.services.static_catalog.forks.release_metadata import ForkItemDisplayNameService
    from src.storage.sqlite.catalog.static_catalog_character_queries import StaticCatalogCharacterQueries
    from src.storage.sqlite.static_game_data_dao import StaticGameDataDao
    from PySide6.QtWidgets import QLabel
    import re

    app = QApplication.instance() or QApplication([])
    db = ROOT / "data/role_catalog/game_static.sqlite3"
    files = LocaleFiles(ROOT / "assets/locales", tmp_path / "patches")
    window = QWidget()
    window.text_catalog = live = LiveCatalog(files.base)
    window._language_excluded = frozenset()
    window._nav_buttons = {}
    set_display_catalog(files.base)
    queries = StaticCatalogCharacterQueries(db)
    dao = StaticGameDataDao(db)
    try:
        service = StaticCatalogCharacterService(queries)
        terms = StaticCatalogTerminologyService(dao)
        widgets = []
        for cid in (1004, 1025, 1046, 1039):
            detail = service.get_character_detail(cid)
            view = CharacterBuildView(terminology=terms, parent=window, text_catalog=live)
            view.set_data(detail)
            widgets.append(view)
        awakens = CharacterAwakeningView(terminology=terms, parent=window, text_catalog=live)
        awakens.set_data(service.get_character_detail(1039))
        widgets.append(awakens)
        costs = ForkItemDisplayNameService(terms).present_raw("Gold:100")
        assert costs and costs[0].amount_text == "100"
        caption = material_cost_text(costs, live)
        section = ExpandableCard("强化经验", caption, window, text_catalog=live)
        for locale in ("en-US", "ko-KR", "zh-Hant", "zh-CN"):
            refresh_language(window, files.load(locale))
            labels = [x.text() for view in widgets for x in view.findChildren(QLabel)]
            assert labels and not any("名称暂未提供 Lv." in t for t in labels)
            if locale in ("en-US", "ko-KR"):
                assert not any(re.search("[一-鿿]", t) for t in labels)
            expected = game_value(locale, "progression_item", ["Gold"], "name_zh", "甲硬币")
            assert expected + " × 100" in section.toggle.accessibleName()
            section.toggle.click()
            assert section.toggle.isChecked()
            section.toggle.click()
            assert expected + " × 100" in section.toggle.accessibleName()
    finally:
        dao.close()
        queries.close()
        set_display_catalog(None)
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()


def test_divination_extraction_checks_the_effect_and_amount():
    from tools.i18n.game_text import divination_caption
    from src.integrations.preferences.game_text import catalog_field
    source = "detail\n<Green>攻击力提升15%</>"
    target = "detail\n<Green>ATK +15%</>"
    assert divination_caption("Buff_Divination_AtkUp", "攻击力提升15%", source, target) == "ATK +15%"
    assert not divination_caption("x", "攻击力提升25%", source, target)
    assert not divination_caption("x", "攻击力提升15%", source, target.replace("15", "25"))
    assert catalog_field("en-US", "scene", "攻击力提升15%") == "ATK +15%"


def test_clone_and_term_labels_refresh_without_changing_identity(tmp_path):
    from src.features.static_catalog.display_text import catalog_caption
    from src.integrations.preferences.game_text import CLONE_LABELS
    from src.ui.common.game_display import joined
    from tools.i18n.game_text import player_scope

    files = LocaleFiles(ROOT / "assets/locales", tmp_path / "patches")
    live = LiveCatalog(files.base)
    captions = [catalog_caption(live, raw, formal_id=key) for key, raw in CLONE_LABELS]
    halves = joined(" / ", (catalog_caption(live, name, "term") for name in ("上半场", "下半场")))
    free = catalog_caption(live, "免费获取", "term")
    for locale, expected in (("en-US", "Available for free"), ("ko-KR", "무료 획득"),
                             ("zh-Hant", "免費獲取"), ("zh-CN", "免费获取")):
        snapshot = files.load(locale)
        assert free.translated(snapshot) == expected
        assert halves.translated(snapshot) == " / ".join(
            snapshot.render("teams.report.scope." + side) for side in ("first", "second")
        )
        names = [label.translated(snapshot) for label in captions]
        assert len(set(names)) == 7
        for (key, raw), name in zip(CLONE_LABELS, names):
            assert name == game_text(snapshot, "clone_activity", key, raw)
            assert key not in name and "<!>" not in name
            assert player_scope(("clone_activity", key, "name_zh"), raw, {key})[0] == "ui"
            assert game_text(snapshot, "clone_activity", key, "new title") == "new title"
    identity = ("clone_activity", "DLC_BossRush_FB", "name_zh")
    assert player_scope(identity, identity[1], set())[0] == "no_difficulty"
    assert player_scope(identity, identity[1], {identity[1]})[0] == "game"


def test_cn_variant_requires_both_originals_and_preserves_mental_resistance():
    from tools.i18n.game_text import _CN_VARIANTS, cn_variant

    identities = [*_CN_VARIANTS, ("outer_realm_season_buff", "Abyss_14", "description_zh")]
    assert len(identities) == 4
    for identity in identities:
        table, key, source, old, expected = _CN_VARIANTS.get(
            identity, _CN_VARIANTS[("catalog_outer_realm_season", "Abyss_14", "description_zh")]
        )
        item = dict(table=table, key=key, source=source)
        langs = {"zh-CN": {table.split(".")[-1]: {key: old}}}
        assert cn_variant(identity, item, langs) == expected
        assert not cn_variant(identity, dict(item, source=source + "!"), langs)
        assert not cn_variant(identity, item, {"zh-CN": {table.split(".")[-1]: {key: source}}})
        for locale, term in (("zh-CN", "心灵伤害抗性"), ("zh-Hant", "心靈傷害抗性"),
                             ("en-US", "Mental Resistance"), ("ko-KR", "정신 피해 저항")):
            args = (identity[0], identity[1:-1], identity[-1])
            value = game_value(locale, *args, source)
            assert value == expected.get(locale, source) and term in value
            assert game_value(locale, *args, old) == old
