# 读取发行中文目录，并在本机限定目录校验、安装纯文本语言补丁。
from __future__ import annotations

import json
from pathlib import Path, PureWindowsPath
from functools import lru_cache

from src.domain.localization.catalog import RETIRED_KEYS, BASE_LOCALE, CatalogError, TextCatalog, make_catalog, valid_locale
from src.integrations.preferences import language_bundle as bundle
from src.integrations.preferences.json_store import atomic_bytes
from src.integrations.runtime.bundled_resources import bundled_root

# 完整前端目录保留有限增长空间；输入仍有字节、条目和单条文本三重上限。
MAX_CATALOG_BYTES = bundle.LIMIT
MAX_LOCAL_CATALOGS = 64
# 发行只收录明确列出的语言，不扫描示例目录。
def _language_sources():
    sources = json.loads((bundled_root() / "assets/language_sources.json").read_bytes())
    if not sources or any(not valid_locale(k) or k in (BASE_LOCALE, "qps-ploc") or
                          not isinstance(v, str) or not v.replace("-", "").isalnum()
                          for k, v in sources.items()):
        raise CatalogError("invalid_locale")
    return sources


LANGUAGE_SOURCES = _language_sources()
BUNDLED_PATCHES = {key: f"assets/locales/{key}.json" for key in LANGUAGE_SOURCES}


def canonical_locale(locale: str) -> str:
    return "zh-Hant" if locale == "zh-TW" else locale


def _patch_payload(payload):
    # 旧补丁仅在读取时归一化，不改写用户原件或自定义名称。
    if isinstance(payload, dict) and payload.get("locale") == "zh-TW":
        payload["locale"] = "zh-Hant"
        if payload.get("display_name") == "繁體中文（台灣）":
            payload["display_name"] = payload["display_name"].split("（", 1)[0]
    return payload


@lru_cache(maxsize=1)
def bundled_text_catalog() -> TextCatalog:
    """独立窗口与测试消费同一发行中文基线，正常运行由组合根注入已冻结的活动目录。"""
    return _base_catalog(bundled_root() / "assets" / "locales" / "zh-CN.json")


@lru_cache(maxsize=1)
def literal_keys() -> dict[str, str]:
    """发行中文基线的「原文 → 稳定 key」索引；只收录无参数条目。"""

    base = bundled_text_catalog()
    keys: dict[str, str] = {}
    for key, text in sorted(
        base.messages.items(),
        key=lambda row: (not row[0].startswith("common."), len(row[0]), row[0]),
    ):
        if key in RETIRED_KEYS or key.startswith("home.short."):
            continue  # 独立短标题不得覆盖同名导航或说明。
        if text.strip() and not base.parameters[key]:
            keys.setdefault(base.render(key), key)
    return keys


def enum_text(catalog: TextCatalog | None, value):
    """把代码内说明表/表头的原文投影为当前目录译文；未登记时原样返回。

    服务层与展示层共用同一条投影规则，不依赖 Qt 或窗口对象。
    """

    active = catalog if catalog is not None else bundled_text_catalog()
    if isinstance(value, str):
        key = literal_keys().get(value)
        return active.render(key) if key is not None else value
    if isinstance(value, dict):
        return {key: enum_text(active, text) for key, text in value.items()}
    if isinstance(value, tuple):
        return tuple(enum_text(active, text) for text in value)
    if isinstance(value, list):
        return [enum_text(active, text) for text in value]
    return value


def read_catalog_file(path: Path) -> object:
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_CATALOG_BYTES + 1)
    except OSError as exc:
        raise CatalogError("catalog_unavailable") from exc
    if len(data) > MAX_CATALOG_BYTES:
        raise CatalogError("too_large")
    return bundle.parse(data)


def _base_catalog(path):
    ui, layers = bundle.split(read_catalog_file(path))
    if not layers:
        raise CatalogError("invalid_schema")
    return make_catalog(ui)


class LocaleFiles:
    def __init__(self, bundled_dir: Path, patch_dir: Path):
        self.bundled_dir = Path(bundled_dir).resolve()
        self.patch_dir = Path(patch_dir).absolute()
        self._allowed_root = self.patch_dir.parent.resolve()
        self._bundled = {}
        self._base: TextCatalog | None = None

    @property
    def base(self) -> TextCatalog:
        if self._base is None:
            self._base = _base_catalog(self.bundled_dir / f"{BASE_LOCALE}.json")
        return self._base

    def _target(self, locale: str) -> Path:
        if not valid_locale(locale) or locale == BASE_LOCALE or PureWindowsPath(f"{locale}.json").is_reserved():
            raise CatalogError("invalid_locale")
        # 本机补丁目录及目标解析后仍须在配置归属下；符号链接不能扩张写入范围。
        root = self.patch_dir.resolve()
        target = (root / f"{locale}.json").resolve()
        if root.parent != self._allowed_root or not target.is_relative_to(root):
            raise CatalogError("invalid_path")
        return target

    def bundled(self, locale: str) -> TextCatalog | None:
        locale = canonical_locale(locale)
        if locale == BASE_LOCALE:
            return self.base
        if locale not in BUNDLED_PATCHES:
            return None
        if locale not in self._bundled:
            path = self.bundled_dir / f"{locale}.json"
            if not path.is_file():
                return None
            # 内置资源只接受统一格式；旧 UI 补丁仅在用户导入边界兼容。
            ui, layers = bundle.split(read_catalog_file(path))
            if not layers:
                raise CatalogError("invalid_schema")
            catalog = bundle.attach(make_catalog(ui, base=self.base), layers)
            if catalog.locale != locale:
                raise CatalogError("locale_mismatch")
            self._bundled[locale] = catalog
        return self._bundled[locale]

    def load(self, locale: str) -> TextCatalog:
        locale = canonical_locale(locale)
        default = self.bundled(locale)
        if locale == BASE_LOCALE:
            return self.base
        path = self._target(locale)
        if locale == "zh-Hant" and not path.exists():
            path = self._target("zh-TW")
        if default and not path.exists():
            return default
        ui, layers = bundle.split(read_catalog_file(path))
        catalog = bundle.attach(make_catalog(_patch_payload(ui), base=default or self.base), layers)
        if catalog.locale != locale:
            raise CatalogError("locale_mismatch")
        return catalog

    def available(self) -> tuple[TextCatalog, ...]:
        catalogs = {BASE_LOCALE: self.base}
        for locale in BUNDLED_PATCHES:
            try:
                if default := self.bundled(locale):
                    catalogs[locale] = default
            except CatalogError:
                continue
        if self.patch_dir.exists() and self.patch_dir.resolve().parent == self._allowed_root:
            files = sorted(self.patch_dir.glob("*.json"))
            if len(files) <= MAX_LOCAL_CATALOGS:
                for path in files:
                    try:
                        catalogs[canonical_locale(path.stem)] = self.load(path.stem)
                    except CatalogError:
                        continue
        return tuple(catalogs.values())

    def install(self, source: str | Path) -> TextCatalog:
        source = Path(source)
        if source.suffix.casefold() != ".json":
            raise CatalogError("invalid_file_type")
        doc = read_catalog_file(source)
        payload, layers = bundle.split(doc)
        payload = _patch_payload(payload)
        catalog = make_catalog(payload, base=self.base)
        if default := self.bundled(catalog.locale):
            catalog = make_catalog(payload, base=default)
        target = self._target(catalog.locale)
        if not target.exists() and len(tuple(self.patch_dir.glob("*.json"))) >= MAX_LOCAL_CATALOGS:
            raise CatalogError("too_many_catalogs")
        # 旧版 UI JSON 不覆盖已经导入的游戏区。整份文件校验通过才原子替换。
        if not layers and target.is_file():
            try:
                previous = read_catalog_file(target)
                old_ui, old_layers = bundle.split(previous)
                if old_layers and old_ui["locale"] == catalog.locale:
                    bundle.attach(catalog, old_layers)
                    layers, doc = old_layers, previous
            except CatalogError:
                pass  # 允许新补丁修复损坏的旧文件。
        if layers:
            catalog = bundle.attach(catalog, layers)
            data = bundle.encode(dict(bundle.unified(payload, *layers), game=doc["game"]))
        else:
            data = bundle.encode(payload)
        if len(data) > MAX_CATALOG_BYTES:
            raise CatalogError("too_large")
        atomic_bytes(target, data)
        return catalog
