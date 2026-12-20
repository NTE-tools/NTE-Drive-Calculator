# 审计两份静态库的游戏文本，以正式键和原文核对国际服译文。
from __future__ import annotations

import argparse
import ast
import collections
import csv
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[2]
if not __package__:
    sys.path.insert(0, str(ROOT))
from src.domain.localization.game_format import PARAM as PARAM, compatible_format
from src.integrations.preferences.game_text import CLONE_LABELS

from src.integrations.preferences.locale_files import LANGUAGE_SOURCES as LANG
HAN = re.compile("[一-鿿]")
EXTRA = {
    ("feast_stage", "mechanism_category_title"),
    ("localized_term_name", "display_name"),
    ("monster_boss_support", "description"),
}
SKIP = {"application_setting_default", "reference_character"}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError(f"duplicate key: {k}")
        result[k] = v
    return result


def global_text(root):
    meta = json.loads((root / "nte-global.json").read_bytes())
    result = {}
    for lang in ("zh-CN", *LANG.values()):
        rel = f"HT/Content/Localization/Game/{lang}/game.json"
        if sha(root / rel) != meta["Files"][rel].lower():
            raise ValueError(rel)
        result[lang] = json.loads((root / rel).read_bytes(), object_pairs_hook=unique)
    return meta, result


def flatten(obj):
    if isinstance(obj, list):
        for item in obj:
            yield from flatten(item)
    elif isinstance(obj, dict):
        if obj.get("TableId") and obj.get("Key") and obj.get("SourceString"):
            yield obj["TableId"], obj["Key"], obj["SourceString"]
        for value in obj.values():
            yield from flatten(value)


def text_id(t, pk, field):
    return json.dumps([t, *map(str, pk), field], separators=(",", ":"), ensure_ascii=False)


def recommendation_desc(data, row):
    entries = data.get("RecommendForkList") or ()
    ordinal = row["ordinal"]
    if 0 <= ordinal < len(entries) and entries[ordinal].get("ForkItemId") == row["fork_id"]:
        return entries[ordinal].get("Desc")
    return None


def collect(path, source, audit, other):
    c = sqlite3.connect(path.resolve().as_uri() + "?immutable=1", uri=True)
    c.row_factory = sqlite3.Row
    files = {
        r[0]: (r[1], r[2], r[3])
        for r in c.execute(
            "select source_row_id,relative_path,row_key,sha256 from source_row join source_file using(source_file_id)"
        )
    }
    # 已知源文件缺失或跨版本时保留审计结果，但禁止用残缺输入覆盖发行词库。
    for rel, digest in c.execute(
        "SELECT relative_path,sha256 FROM source_file WHERE relative_path LIKE 'DataTable/%' "
        "OR relative_path LIKE 'DataAssets/%'"
    ):
        file = (source / rel).resolve()
        if not file.is_relative_to(source.resolve()) or not file.is_file() or sha(file) != digest.lower():
            other.append([path.parent.name, "source_file", rel, "source_mismatch"])
    evidence = {}
    abilities = dict(c.execute("select ability_id,source_row_id from gameplay_ability_catalog"))
    terms = {
        (r[0], r[1]): (r[2], r[3])
        for r in c.execute("select entity_kind,canonical_id,text_table,text_key from localized_term")
    }
    guides = dict(c.execute("select character_id, source_row_id from character_cultivation_guide"))
    stages = dict(c.execute("select stage_id, source_row_id from feast_stage"))
    for (t,) in c.execute("select name from sqlite_master where type='table' order by name"):
        cols = list(c.execute(f'pragma table_info("{t}")'))
        pk = [x[1] for x in sorted(cols, key=lambda x: x[5]) if x[5]]
        visible = [x[1] for x in cols if x[1].endswith("_zh") or (t, x[1]) in EXTRA]
        for _, name, typ, *_ in cols:
            if typ.upper() == "TEXT" and name not in visible:
                count = c.execute(f'''select count(*) from "{t}" where "{name}" glob '*[一-鿿]*' ''').fetchone()[0]
                if count:
                    other.append([path.parent.name, t, name, count])
        if not visible:
            continue
        for r in c.execute(f'select * from "{t}"'):
            row = dict(r)
            ident = [row[x] for x in pk]
            for field in visible:
                value = row[field]
                if not value or not value.strip():
                    continue
                if t == "gameplay_ability_level_hint" and field == "value_description_zh" and not HAN.search(value):
                    other.append([path.parent.name, t, field, "numeric_format"])
                    continue
                uid = text_id(t, ident, field)
                if t in SKIP or (t == "monster_boss_support" and value == "测试"):
                    other.append([path.parent.name, t, field, "internal"])
                    continue
                prefix = field.removesuffix("_zh")
                table, key = row.get(prefix + "_text_table"), row.get(prefix + "_text_key")
                if t == "localized_term_name":
                    table, key = terms.get((row["entity_kind"], row["canonical_id"]), (None, None))
                if t == "feast_mechanism_detail":
                    table, key = row.get("text_table"), row.get("text_key")
                if t == "feast_mechanism_detail" and key:
                    table = Path(files[row["text_source_row_id"]][0]).stem
                if t == "divination_buff" and field == "description_zh":
                    table, key = "ST_Divnationbuff", row["buff_id"]
                method = "db" if key else "unbound"
                sid = row.get("source_row_id") or abilities.get(row.get("ability_id"))
                if t in ("catalog_outer_realm_season", "outer_realm_season_buff"):
                    sid = row["season_source_row_id" if field == "season_name_zh" else "buff_source_row_id"]
                if t == "character_cultivation_fork_recommendation":
                    sid = guides.get(row["character_id"])
                if t.startswith("feast_stage"):
                    sid = stages.get(row["stage_id"])
                if not key and sid in files:
                    rel, rk, digest = files[sid]
                    if rel not in evidence:
                        p = (source / rel).resolve()
                        rows = {}
                        if p.is_relative_to(source.resolve()) and p.is_file() and sha(p) == digest.lower():
                            for export in json.loads(p.read_bytes()):
                                rows.update(export.get("Rows", {}))
                        evidence[rel] = rows
                    data = evidence[rel].get(rk, {})
                    if t == "character_cultivation_fork_recommendation":
                        # 推荐说明在角色级数组中，序号和弧盘 ID 同时一致才允许取键。
                        data = recommendation_desc(data, row)
                    if t == "gameplay_ability_description" and data:
                        part = {
                            "title_zh": "DescriptionTitle",
                            "short_description_zh": "ShortDescription",
                            "description_zh": "Description",
                            "unlock_description_zh": "UnlockDesc",
                        }[field]
                        data = data["AbilityDescription"][row["ordinal"]].get(part)
                    if t == "gameplay_ability_level_hint" and data:
                        part = "Desc" if field == "description_zh" else "DescValue"
                        data = data["GALevelUpArray"][row["ordinal"]].get(part)
                    if t in ("feast_stage", "feast_stage_mechanism_option") and field in (
                        "category_name_zh",
                        "mechanism_category_title",
                    ):
                        data = data.get("MechanismCategoryTitle")
                    if t == "fork_item" and field == "description_zh":
                        data = data.get("Description")
                    if t == "abyss_monster_pool_entry" and data:
                        data = data["MonsterPoolArray"][row["monster_ordinal"]]["MonsterName"]
                    if t == "equipment_attribute":
                        data = {
                            "display_name_zh": data.get("AttributeText"),
                            "filter_name_zh": data.get("AttributeFilterData", {}).get("FilterViewName"),
                            "random_attribute_name_zh": data.get("EquipmentRandomAttributeName"),
                        }[field]
                    candidates = {(a, b) for a, b, z in flatten(data) if z == value}
                    if len(candidates) == 1:
                        table, key = candidates.pop()
                        method = "source"
                item = audit.setdefault(uid, {"source": value, "table": table, "key": key, "method": method, "db": []})
                if (item["source"], item["table"], item["key"]) != (value, table, key):
                    item["method"] = "conflict"
                item["db"].append(path.parent.name)
    c.close()


def inspect_code(names, output):
    risks = []
    for p in sorted([*(ROOT / "src").rglob("*.py"), *(ROOT / "tools/game_data").rglob("*.py")]):
        tree = ast.parse(p.read_text("utf-8-sig"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Compare, ast.Subscript, ast.Call, ast.Dict, ast.Constant)):
                continue
            if isinstance(node, ast.Constant):
                if not isinstance(node.value, str) or node.value not in names:
                    continue
                kind = "literal"
            elif isinstance(node, ast.Call):
                method = getattr(node.func, "attr", "")
                if method in ("currentText", "findText", "setCurrentText"):
                    kind = "display_read"
                elif method in ("get", "startswith", "endswith", "replace", "index"):
                    kind = "lookup"
                else:
                    continue
            else:
                kind = type(node).__name__
            if kind != "display_read":
                if not any(
                    isinstance(x, ast.Constant) and isinstance(x.value, str) and HAN.search(x.value)
                    for x in ast.walk(node)
                ):
                    continue
            risks.append([p.relative_to(ROOT).as_posix(), node.lineno, kind, ast.unparse(node)[:160]])
    csv_write(output / "dependencies.csv", ["path", "line", "kind", "expression"], risks)
    return dict(collections.Counter(r[2] for r in risks))


def csv_write(p, headers, rows):
    with p.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(rows)


# 仅接纳核对过的跨表迁移。表、字段、原路径、键、简中原文必须同时匹配。
_FEAST_UI = "/Game/Text/UI/ST_UI_wzj.ST_UI_wzj"
_CLONE_UI = "/Game/Text/ST_UI_lsh.ST_UI_lsh"
_MOVED_KEYS = {
    ("feast_stage", "mechanism_category_title", _FEAST_UI, "diyBoss_goal_txt"),
    ("feast_stage_mechanism_option", "category_name_zh", _FEAST_UI, "diyBoss_goal_txt"),
    ("clone_activity", "name_zh", _CLONE_UI, "UI_SurvivalGamePlay_Title"),
    ("clone_activity", "name_zh", _CLONE_UI, "UI_TankBattle_01"),
}


def resolve(item, index, langs, *, identity=()):
    key, zh, table = item["key"], item["source"], item["table"]
    if re.search(r"ellie|nimo|绘梨|绘莉|霓默", f"{key} {table} {zh}", re.I):
        return None, "deferred"
    if item["method"] == "conflict":
        return None, "conflicting_sources"
    # 玛门活动变体没有本地 TextName；采用同一 Boss 在 DT_MonsterStaticData_Clone 的正式角色键。
    if (not key and len(identity) == 6 and identity[0:2] == ("feast_stage_difficulty", "DiyBossStage8")
            and identity[3:] == ("monster_static_big_world", "boss_17_BP_DiyBoss", "boss_name_zh")
            and zh == "玛门" and langs["zh-CN"].get("ST_ActorName", {}).get("boss_17_Name") == zh):
        item.update(key="boss_17_Name", table="ST_ActorName", method="verified_boss")
        key, table = item["key"], item["table"]
    if not key:
        return None, "no_binding"
    ns = (table or "").split(".")[-1]
    matches = [n for n in index[key] if langs["zh-CN"][n][key] == zh]
    if ns in index[key]:
        if ns not in matches:
            return None, "source_changed"
    elif (identity and (identity[0], identity[-1], table, key) in _MOVED_KEYS
          and matches == ["NewStringTable"]):
        ns = "NewStringTable"
        item["method"] = "verified_namespace"
    elif table == "/Game/Text/ST_Fork.ST_Fork" and "" in matches:
        ns = ""
    elif len(matches) == 1 and matches[0].casefold() == ns.casefold():
        ns = matches[0]
    else:
        return None, "namespace" if index[key] else "missing_key"
    item["namespace"] = ns
    return ns, "ok"


def divination_caption(buff_id, title, source, translated):
    # 国服把赐福标题从描述末行拆出；仅接受同一 buff 的独立效果行，禁止跨行取名。
    def last_line(text):
        match = re.fullmatch(r"<Green>([^<>]+)</>", text.rstrip().split("\n")[-1])
        return match[1] if match else ""

    original, result = last_line(source), last_line(translated)
    aliases = {
        "Buff_Divination_DamageUpGeneralBase": ("通用伤害提升15%", "伤害增加15%"),
        "Buff_Divination_GetEfficiencyBase": ("蓄质速率提升20%", "蓄质速率增加20%"),
    }
    if title != original and aliases.get(buff_id) != (title, original):
        return ""
    if re.findall(r"\d+%?", original) != re.findall(r"\d+%?", result):
        return ""
    return result


# 国服差异仅匹配已复核的身份、表、键、两侧原文。国际服追平后正常绑定优先。
_CN_VARIANTS = {
    tuple(row["identity"]): (row["table"], row["key"], row["source"], row["international"], row["translations"])
    for row in json.loads(Path(__file__).with_name("cn_variants.json").read_bytes(), object_pairs_hook=unique)
}

def cn_variant(identity, item, langs):
    if identity == ("outer_realm_season_buff", "Abyss_14", "description_zh"):
        identity = ("catalog_outer_realm_season", *identity[1:])
    variant = _CN_VARIANTS.get(identity)
    if variant:
        table, key, source, old, values = variant
        if ((item["table"], item["key"], item["source"]) == (table, key, source)
                and langs["zh-CN"].get(table.split(".")[-1], {}).get(key) == old):
            return values
    return {}


def player_scope(identity, source, playable):
    table, *ids, field = identity
    if (table, field) in {("monster_boss_support", "description"), ("combat_effect_constant", "description_zh")}:
        return "diagnostic", ""
    if source == "1" and identity in {
        ("gameplay_ability_description", "GA_Chiichan073_Skill", "1", "short_description_zh"),
        ("gameplay_ability_description", "GA_Radio072_Skill", "1", "short_description_zh"),
        ("gameplay_ability_catalog", "GA_Lacrimosa_Evade", "name_zh"),
    }:
        return "placeholder", ""
    if table == "clone_activity" and field == "name_zh":
        if ids[0] in {"DLC_BossRush_FB", "DLC_SpookHouse_FB"} and ids[0] not in playable:
            return "no_difficulty", ""
        if (ids[0], source) in CLONE_LABELS:
            return "ui", CLONE_LABELS[ids[0], source][0]
    if table == "localized_term_name" and field == "display_name":
        key = {
            ("character_acquisition_type", "free", "zh-CN", "免费获取"): "catalog.acquisition.free",
            ("outer_realm_fight_stage", "EAbyssFightStage::FirstHalf", "zh-CN", "上半场"): "teams.report.scope.first",
            ("outer_realm_fight_stage", "EAbyssFightStage::SecondHalf", "zh-CN", "下半场"): "teams.report.scope.second",
        }.get((*ids, source))
        if key:
            return "ui", key
    return "game", ""


def player_report(out, headers, rows, playable):
    base = json.loads((ROOT / "assets/locales/zh-CN.json").read_bytes())["ui"]["messages"]
    patches = {l: json.loads((ROOT / "assets/locales" / (l + ".json")).read_bytes())["ui"]["messages"]
               for l in LANG}
    counts, scopes = collections.Counter(), collections.Counter()
    classified, gaps = [], []
    for row in rows:
        scope, key = player_scope(tuple(json.loads(row[0])), row[2], playable)
        scopes[scope] += 1
        status = list(row[7:])
        if scope == "ui":
            for i, locale in enumerate(LANG):
                value = patches[locale].get(key, "")
                status[i] = "ui" if value.strip() and compatible_format(base[key], value) else "ui_missing"
        result = [scope, key, *row[:7], *status]
        classified.append(result)
        if scope not in ("game", "ui"):
            continue
        counts["total"] += 1
        for locale, reason in zip(LANG, status):
            counts[locale] += int(reason in ("ok", "ui"))
        if any(reason not in ("ok", "ui") for reason in status):
            gaps.append(result)
    columns = ["scope", "ui_key", *headers]
    csv_write(out / "classification.csv", columns, classified)
    csv_write(out / "player_missing.csv", columns, gaps)
    return dict(counts), dict(scopes)


def run(args):
    out = args.output
    out.mkdir(parents=True, exist_ok=True)
    meta, langs = global_text(args.global_text)
    index = collections.defaultdict(list)
    for ns, values in langs["zh-CN"].items():
        for key in values:
            index[key].append(ns)
    playable = set()
    audit, other, sources = {}, [], {}
    for p in (ROOT / "data/game_static.sqlite3", ROOT / "data/role_catalog/game_static.sqlite3"):
        sources[p.parent.name] = sha(p)
        collect(p, args.source, audit, other)
        db = sqlite3.connect(p.resolve().as_uri() + "?immutable=1", uri=True)
        try:
            playable.update(r[0] for r in db.execute("SELECT DISTINCT clone_id FROM clone_activity_difficulty"))
        finally:
            db.close()
    print("source", sources, meta["Request"]["Release"]["Version"], flush=True)
    counts, coverage = {}, collections.defaultdict(collections.Counter)
    rows, gaps = [], []
    for uid, item in sorted(audit.items()):
        ns, reason = resolve(item, index, langs, identity=tuple(json.loads(uid)))
        if re.search("ellie|nimo", uid, re.I):
            reason, ns = "deferred", None
        t, *ids, field = json.loads(uid)
        zh = item["source"]
        derived = (t, field, reason) == ("divination_buff", "name_zh", "no_binding")
        if derived:
            desc = audit.get(text_id(t, ids, "description_zh"), {})
            if (desc and desc.get("method") != "conflict"
                    and desc.get("source") == langs["zh-CN"].get("ST_Divnationbuff", {}).get(ids[0])):
                ns, reason = "ST_Divnationbuff", "ok"
                item.update(method="verified_effect_line", key=ids[0], table=ns)
        if reason == "deferred":
            other.append(["+".join(item["db"]), t, uid, "deferred"])
            continue
        variant = cn_variant((t, *ids, field), item, langs) if reason == "source_changed" else {}
        if variant:
            item["method"] = "cn_override"
            reason = "ok"
        stats = coverage[(t, field)]
        stats["total"] += 1
        statuses = []
        for locale, code in LANG.items():
            value = langs[code].get(ns, {}).get(item["key"], "") if ns is not None else ""
            if variant:
                value = variant.get(locale, "")
            if derived and ns is not None:
                value = divination_caption(ids[0], zh, desc["source"], value)
            status = reason
            if status == "ok":
                if not value.strip():
                    status = "blank"
                elif not compatible_format(zh, value):
                    status = "format"
                elif HAN.search(zh) and zh == value and not code.startswith("zh"):
                    status = "same_chinese"
                elif zh.strip() in ("0", "1", "-", "无内容"):
                    status = "placeholder"
            if status == "ok":
                stats[locale] += 1
                item[locale] = value
            statuses.append(status)
        row = [uid, "+".join(item["db"]), zh, item["method"], item["table"], ns, item["key"], *statuses]
        rows.append(row)
        if statuses != ["ok"] * len(LANG):
            gaps.append(row)
    headers = ["id", "db", "zh-CN", "origin", "table", "namespace", "key", *LANG]
    csv_write(out / "other.csv", ["db", "table", "column", "count_or_reason"], other)
    csv_write(out / "fields.csv", headers, rows)
    csv_write(out / "missing.csv", headers, gaps)
    csv_write(
        out / "coverage.csv",
        ["table", "field", "total", *LANG],
        [[t, k, z["total"], *(z[l] for l in LANG)] for (t, k), z in sorted(coverage.items())],
    )
    counts["player_visible"], counts["scopes"] = player_report(out, headers, rows, playable)
    counts["language_gaps"] = {l: dict(collections.Counter(r[7 + i] for r in rows)) for i, l in enumerate(LANG)}
    counts["all"] = dict(sum(coverage.values(), collections.Counter()))
    counts["methods"] = dict(collections.Counter(r[3] for r in rows))
    counts["dependencies"] = inspect_code({v["source"] for v in audit.values() if len(v["source"]) < 35}, out)
    counts["sources"] = sources
    counts["release"] = meta["Request"]["Release"]
    counts["manifest"] = sha(args.global_text / "nte-global.json")
    (out / "summary.json").write_text(json.dumps(counts, indent=2), encoding="utf8")
    print(counts, flush=True)
    if args.publish:
        if any(r[-1] == "source_mismatch" for r in other):
            raise ValueError("source_mismatch")
        if not all(counts["all"].get(locale) for locale in LANG):
            raise ValueError("empty_locale")
        publish_game(ROOT, audit, counts["release"], sources)


def publish_game(root, audit, release, sources):
    from tools.i18n.language_pack import serialize
    from src.integrations.preferences.locale_files import read_catalog_file
    from src.integrations.preferences.json_store import atomic_bytes

    pending = {}
    for locale in ("zh-CN", *LANG):
        dest = root / "assets/locales" / f"{locale}.json"
        data = read_catalog_file(dest)
        if data["locale"] != locale or data["format_version"] != 2:
            raise ValueError("wrong language file")
        game = dict(messages={}, overrides={}, release=release, sources=sources)
        for uid, item in sorted(audit.items()):
            if locale == "zh-CN":
                if not any(lang in item for lang in LANG):
                    continue
                value = item["source"]
            elif locale in item:
                value = item[locale]
            else:
                continue
            section = "overrides" if item["method"] == "cn_override" else "messages"
            game[section][uid] = [item["source"], value]
        data["game"] = game
        pending[dest] = serialize(data)
    for dest, content in pending.items():
        atomic_bytes(dest, content)
        print(dest, sha(dest))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--global-text", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--publish", action="store_true")
    run(parser.parse_args())
