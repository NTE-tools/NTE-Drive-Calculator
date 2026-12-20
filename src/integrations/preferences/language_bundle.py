# 单个语言 JSON 的分区校验，游戏译文只附着到本次目录快照。
from __future__ import annotations

from dataclasses import replace
import json
from types import MappingProxyType

from src.domain.localization.catalog import CatalogError, GameSource
from src.domain.localization.game_format import compatible_format
from src.integrations.preferences.json_store import decode_json, PreferencesError

LIMIT = 4 * 1024 * 1024


def encode(obj):
    try:
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
    except UnicodeError as exc:
        raise CatalogError("invalid_message") from exc


def parse(data):
    try:
        obj = decode_json(data)
        encode(obj)  # 拒绝 JSON 转义中无法重编码的孤立代理项。
        return obj
    except RecursionError as exc:
        raise CatalogError("invalid_json") from exc
    except PreferencesError as exc:
        raise CatalogError(exc.code) from exc


def attach(catalog, layers):
    if not layers:
        return catalog
    messages = {}
    for layer in layers:
        if (not isinstance(layer, dict) or set(layer) != {"version", "locale", "messages"}
                or type(layer["version"]) is not int or layer["version"] != 1
                or layer["locale"] != catalog.locale or not isinstance(layer["messages"], dict)
                or len(layer["messages"]) > 30000):
            raise CatalogError("invalid_schema")
        for key, pair in layer["messages"].items():
            try:
                identity = json.loads(key)
            except (ValueError, RecursionError) as exc:
                raise CatalogError("invalid_message") from exc
            if (not isinstance(identity, list) or not 3 <= len(identity) <= 12
                    or not all(isinstance(v, str) and v.strip() for v in identity)
                    or encode(identity).decode() != key
                    or not isinstance(pair, list) or len(pair) != 2
                    or not all(isinstance(v, str) and v.strip() and len(v) <= 65536 for v in pair)
                    or not compatible_format(*pair)
                    or (key in messages and pair[0] != messages[key][0])):
                raise CatalogError("invalid_message")
            messages[key] = tuple(pair)
    return replace(catalog, game_source=GameSource(catalog.locale, MappingProxyType(messages)))


def split(doc):
    """统一文件只在边界拆分，沿用旧 UI、游戏层的参数与身份校验。"""
    if not isinstance(doc, dict) or "ui" not in doc:
        return doc, ()
    ui, game = doc.get("ui"), doc.get("game")
    if (set(doc) != {"format_version", "catalog_id", "locale", "display_name", "ui", "game"}
            or type(doc["format_version"]) is not int or doc["format_version"] != 2
            or not isinstance(ui, dict) or set(ui) != {"messages"}
            or not isinstance(game, dict) or set(game) - {"messages", "overrides", "release", "sources"}
            or not all(isinstance(game.get(k), dict) for k in ("messages", "overrides"))
            or not all(isinstance(game.get(k, {}), dict) for k in ("release", "sources"))):
        raise CatalogError("invalid_schema")
    payload = dict(format_version=1, catalog_id=doc["catalog_id"], locale=doc["locale"],
                   display_name=doc["display_name"], messages=ui["messages"])
    layers = tuple(dict(version=1, locale=doc["locale"], messages=game[k])
                   for k in ("messages", "overrides"))
    return payload, layers


def unified(ui, game, overrides):
    return dict(format_version=2, catalog_id=ui["catalog_id"], locale=ui["locale"],
                display_name=ui["display_name"], ui={"messages": ui["messages"]},
                game={"messages": game["messages"], "overrides": overrides["messages"]})
