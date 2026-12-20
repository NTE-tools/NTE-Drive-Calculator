# 验证四语快照、同语言更新、旧补丁兼容和损坏包的原子拒绝。
from io import BytesIO
import json
from zipfile import ZipFile

import pytest

from src.domain.localization.catalog import CatalogError, RETIRED_KEYS
from src.integrations.preferences import language_bundle as bundle
from src.integrations.preferences.locale_files import LocaleFiles
from src.ui.common.game_text import game_text
from src.ui.common.live_language import LiveCatalog
from tools.i18n.language_pack import ROOT, sources, validate

NTE_TEST_TIER = "core"


@pytest.mark.parametrize("locale", ["en-US", "zh-Hant", "ko-KR"])
def test_bundled_roundtrip(tmp_path, locale):
    files = LocaleFiles(ROOT / "assets/locales", tmp_path / "patches")
    parts = sources(locale)
    assert validate(*parts) == locale
    assert not RETIRED_KEYS.intersection(parts[0]["messages"])
    candidate = tmp_path / "pack.json"
    candidate.write_bytes(bundle.encode(bundle.unified(*parts)))
    installed = files.install(candidate)
    assert installed.messages == files.bundled(locale).messages
    assert files.load(locale).game_source.messages == installed.game_source.messages
    for layer in parts[1:]:
        for key, pair in layer["messages"].items():
            table, *ids, field = json.loads(key)
            assert game_text(installed, table, tuple(ids), pair[0], field) == pair[1]


def custom():
    ui = dict(format_version=1, catalog_id="nte-ui", locale="fr-FR", display_name="Français",
              messages={"settings.language.file_title": "Choisir"})
    game = dict(version=1, locale="fr-FR", messages={'["character","1","name_zh"]': ["甲", "Un"]})
    return ui, game, dict(version=1, locale="fr-FR", messages={})


def test_legacy_and_same_locale_refresh(tmp_path):
    files = LocaleFiles(ROOT / "assets/locales", tmp_path / "patches")
    ui, game, overrides = custom()
    candidate = tmp_path / "test.json"
    candidate.write_bytes(bundle.encode(bundle.unified(ui, game, overrides)))
    original = files.install(candidate)
    caption = game_text(LiveCatalog(original), "character", "1", "甲")
    assert caption == "Un"
    overrides["messages"] = {'["character","1","name_zh"]': ["甲", "Deux"]}
    candidate.write_bytes(bundle.encode(bundle.unified(ui, game, overrides)))
    updated = files.install(candidate)
    assert caption.translated(updated) == "Deux"
    assert caption.translated(original) == "Un"
    assert caption.translated(files.base) == "甲"
    assert game_text(updated, "character", "1", "乙") == "乙"
    patch = tmp_path / "legacy.json"
    ui["messages"]["settings.language.file_title"] = "Ouvrir"
    patch.write_bytes(bundle.encode(ui))
    files.install(patch)
    restored = LocaleFiles(files.bundled_dir, files.patch_dir).load("fr-FR")
    assert caption.translated(restored) == "Deux"
    assert restored.render("settings.language.file_title") == "Ouvrir"


def test_reject_invalid_without_install(tmp_path):
    files = LocaleFiles(ROOT / "assets/locales", tmp_path / "patches")
    candidate = tmp_path / "test.json"
    ui, game, overrides = custom()
    data = bundle.encode(bundle.unified(ui, game, overrides))
    candidate.write_bytes(data)
    files.install(candidate)
    target = files.patch_dir / "fr-FR.json"
    before = target.read_bytes()
    compressed = BytesIO()
    with ZipFile(compressed, "w") as z:
        z.writestr("ui.json", data)
    for suffix, raw in ((".zip", compressed.getvalue()), (".zip", data),
                        (".json", compressed.getvalue()), (".json", data[:-32])):
        source = tmp_path / ("rejected" + suffix)
        source.write_bytes(raw)
        with pytest.raises(CatalogError) as error:
            files.install(source)
        if suffix == ".zip":
            assert error.value.code == "invalid_file_type"
        assert target.read_bytes() == before


def test_quality_issues():
    parts = sources("en-US")
    for bad in (" ", "Test 中文", "PASSIVE_HIT|x"):
        parts[0]["messages"]["settings.language.file_title"] = bad
        with pytest.raises(ValueError, match="file_title"):
            validate(*parts)


def test_component_templates_in_qt(tmp_path):
    import re
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QLabel
    from src.ui.common.display_projection import set_display_catalog

    app = QApplication.instance() or QApplication([])
    files = LocaleFiles(ROOT / "assets/locales", tmp_path / "patches")
    label = QLabel()
    try:
        for locale in ("en-US", "ko-KR", "zh-Hant", "zh-CN", "en-US"):
            catalog = files.load(locale)
            set_display_catalog(catalog)
            # 相同整句可能同时登记为组件模板和早期 UI 模板；展示端看不到原始键。
            expected = {}
            for key in files.base.messages:
                args = dict.fromkeys(files.base.parameters[key], 12)
                source = files.base.render(key, **args)
                expected.setdefault(source, set()).add(catalog.render(key, **args))
            for key in files.base.messages:
                if not key.startswith("analysis_core."):
                    continue
                args = dict.fromkeys(files.base.parameters[key], 12)
                source = files.base.render(key, **args)
                label.setText(source)
                assert label.text() in expected[source], key
                if locale in {"en-US", "ko-KR"}:
                    assert not re.search("[一-鿿]", label.text()), key
    finally:
        set_display_catalog(None)
        label.close()
        label.deleteLater()
        QCoreApplication.sendPostedEvents(label, QEvent.DeferredDelete)
        app.processEvents()


@pytest.mark.parametrize("locale", ["en-US", "zh-Hant", "ko-KR"])
def test_single_json_import_and_restart(tmp_path, locale):
    files = LocaleFiles(ROOT / "assets/locales", tmp_path / "patches")
    source = files.bundled_dir / f"{locale}.json"
    installed = files.install(source)
    default = files.bundled(locale)
    assert installed.messages == default.messages
    assert installed.game_source.messages == default.game_source.messages
    restored = LocaleFiles(files.bundled_dir, files.patch_dir).load(locale)
    assert restored.game_source.messages == installed.game_source.messages
    assert restored.messages == installed.messages
    assert json.loads((files.patch_dir / source.name).read_bytes())["format_version"] == 2


def test_new_locale_and_invalid_json_are_atomic(tmp_path):
    files = LocaleFiles(ROOT / "assets/locales", tmp_path / "patches")
    ui, game, overrides = custom()
    source = tmp_path / "fr-FR.json"
    doc = bundle.unified(ui, game, overrides)
    source.write_bytes(bundle.encode(doc))
    loaded = files.install(source)
    assert game_text(loaded, "character", "1", "甲") == "Un"
    target = files.patch_dir / source.name
    before = target.read_bytes()
    for bad in (dict(doc, game={}), dict(doc, format_version=3),
                dict(doc, ui={"messages": {"unknown.key": "x"}}),
                dict(doc, game={"messages": {'["character","1","name_zh"]': ["甲", "{n}"]}, "overrides": {}})):
        source.write_bytes(bundle.encode(bad))
        with pytest.raises(CatalogError):
            files.install(source)
        assert target.read_bytes() == before
    source.write_bytes(bundle.encode(dict(bundle_version=1, ui=ui, game=game, overrides=overrides)))
    with pytest.raises(CatalogError):
        files.install(source)
    assert target.read_bytes() == before


def test_diff_and_publish_keep_sections_separate(tmp_path):
    from tools.i18n.game_text import publish_game
    from tools.quality.locale_diff import compare

    folder = tmp_path / "assets/locales"
    folder.mkdir(parents=True)
    ui, game, overrides = custom()
    key = next(iter(game["messages"]))
    original = bundle.unified(ui, game, overrides)
    base = dict(original, locale="zh-CN")
    modified = bundle.unified(ui, dict(messages={}), overrides)
    assert compare(base, patch=modified)["game_missing"] == {key: "甲"}
    modified["game"]["messages"][key] = ["乙", ""]
    report = compare(base, patch=modified)
    assert key in report["game_changed"] and key in report["game_invalid"]
    assert not report["missing"]
    for locale in ("zh-CN", "zh-Hant", "en-US", "ko-KR"):
        (folder / f"{locale}.json").write_bytes(bundle.encode(dict(original, locale=locale)))
    publish_game(tmp_path, {key: {"method": "cn_override", "source": "甲", "en-US": "One",
                                  "ko-KR": "하나", "zh-Hant": "甲"}}, {}, {})
    doc = json.loads((folder / "en-US.json").read_bytes())
    assert doc["ui"] == original["ui"]
    assert doc["game"]["messages"] == {}
    assert doc["game"]["overrides"] == {key: ["甲", "One"]}


def test_translator_file_and_legacy_chinese_alias(tmp_path):
    from tools.i18n.language_pack import template
    template(tmp_path, "fr-FR")
    file, = tmp_path.iterdir()
    doc = json.loads(file.read_bytes())
    assert file.name == "fr-FR.json" and doc["format_version"] == 2
    assert doc["ui"]["messages"] and not RETIRED_KEYS.intersection(doc["ui"]["messages"])
    for group in ("messages", "overrides"):
        assert doc["game"][group]
        assert all(v == "" for _, v in doc["game"][group].values())
    ui, _, _ = custom()
    file.write_bytes(bundle.encode(dict(ui, locale="zh-TW")))
    files = LocaleFiles(ROOT / "assets/locales", tmp_path / "patches")
    assert files.install(file).locale == "zh-Hant"
    assert files.load("zh-Hant").render("settings.language.file_title") == "Choisir"


def test_split_assets_are_not_a_language_pack(tmp_path, monkeypatch):
    from src.integrations.preferences import game_text as lookup, locale_files

    directory = tmp_path / "assets/locales"
    directory.mkdir(parents=True)
    (directory / "zh-CN.json").write_bytes((ROOT / "assets/locales/zh-CN.json").read_bytes())
    ui, game, _ = custom()
    ui["locale"] = game["locale"] = "en-US"
    old_ui = tmp_path / "docs/examples/locales/en-US.json"
    old_game = tmp_path / "assets/game_locales/en-US.json"
    for path, data in ((old_ui, ui), (old_game, game)):
        path.parent.mkdir(parents=True)
        path.write_bytes(bundle.encode(data))
    monkeypatch.setattr(locale_files, "bundled_root", lambda: tmp_path)
    monkeypatch.setattr(lookup, "bundled_root", lambda: tmp_path)
    files = LocaleFiles(directory, tmp_path / "installed")
    assert files.bundled("en-US") is None
    with pytest.raises(CatalogError):
        files.install(old_game)
    assert not files.patch_dir.exists()
    (directory / "en-US.json").write_bytes(old_ui.read_bytes())
    with pytest.raises(CatalogError, match="invalid_schema"):
        files.bundled("en-US")
    lookup._messages.cache_clear()
    try:
        assert lookup.game_value("en-US", "character", "1", "name_zh", "甲") == "甲"
    finally:
        lookup._messages.cache_clear()
