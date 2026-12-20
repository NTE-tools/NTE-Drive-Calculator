# 只读对照中文基线和外置语言补丁，按原始文件统计，不把中文回退当成译文。
"""运行示例：python tools/quality/locale_diff.py --previous old-zh.json en-US.json --json"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from src.domain.localization.catalog import RETIRED_KEYS, BASE_LOCALE, CatalogError, make_catalog
from src.integrations.preferences.locale_files import read_catalog_file
from src.integrations.preferences.language_bundle import split
from src.domain.localization.game_format import compatible_format


def game_diff(reference, translated, previous=False):
    report = {}
    for section, left, right in zip(("game", "overrides"), reference, translated, strict=True):
        now, raw = left["messages"], right["messages"]
        for rows in (now, raw):
            if any(not isinstance(p, list) or len(p) != 2 or not all(isinstance(v, str) for v in p)
                   for p in rows.values()):
                raise CatalogError("invalid_message")
        report[section + ("_added" if previous else "_missing")] = {
            k: now[k][0] for k in sorted(now.keys() - raw.keys())}
        report[section + ("_removed" if previous else "_obsolete")] = {
            k: raw[k][0] for k in sorted(raw.keys() - now.keys())}
        report[section + "_changed"] = {
            k: [raw[k][0], now[k][0]] for k in sorted(now.keys() & raw.keys()) if raw[k][0] != now[k][0]}
        if not previous:
            report[section + "_invalid"] = {
                k: p[0] for k, p in raw.items() if not p[1].strip() or not compatible_format(*p)}
    return report


def compare(current, previous=None, patch=None):
    current, reference = split(current)
    base = make_catalog(current)
    now = base.messages
    report = {}
    if previous is not None:
        previous, layers = split(previous)
        if reference and layers:
            report.update(game_diff(reference, layers, previous=True))
        old = make_catalog(previous).messages
        report["added"] = {k: now[k] for k in sorted(now.keys() - old.keys())}
        report["changed"] = {
            k: {"before": old[k], "after": now[k]}
            for k in sorted(now.keys() & old.keys()) if now[k] != old[k]
        }
        report["removed"] = {k: old[k] for k in sorted(old.keys() - now.keys())}
    if patch is None:
        return report
    patch, layers = split(patch)
    if reference and layers:
        report.update(game_diff(reference, layers))
    if not isinstance(patch, dict) or not isinstance(patch.get("messages"), dict):
        raise CatalogError("invalid_schema")
    # 分开验证补丁头和原始条目，避免加载器遇到首个旧键就中止，或为缺项补中文。
    make_catalog({**patch, "messages": {}}, base=base)
    raw = patch["messages"]
    standalone = make_catalog({**patch, "locale": BASE_LOCALE}) if raw else None
    report["missing"] = {k: now[k] for k in sorted(now.keys() - raw.keys() - RETIRED_KEYS)}
    report["obsolete"] = {k: raw[k] for k in sorted(raw.keys() - now.keys())}
    report["parameter_mismatch"] = {
        k: {"expected": sorted(base.parameters[k]), "actual": sorted(standalone.parameters[k])}
        for k in sorted(now.keys() & raw.keys())
        if standalone and standalone.parameters[k] != base.parameters[k]
    }
    return report


LABELS = {
    "added": "中文新增", "changed": "中文原文变化（需复核）", "removed": "中文移除",
    "missing": "补丁缺项", "obsolete": "补丁含已废弃或未知键", "parameter_mismatch": "命名参数不匹配",
}


def main(argv=None):
    parser = argparse.ArgumentParser(description="对比语言补丁；无旧中文目录时不推测原文变化。")
    parser.add_argument("patches", nargs="*", type=Path, help="一个或多个外置补丁 JSON")
    parser.add_argument("--base", type=Path, default=ROOT / "assets/locales/zh-CN.json")
    parser.add_argument("--previous", type=Path, help="与旧补丁同期的中文目录")
    parser.add_argument("--json", action="store_true", help="输出机器可读报告")
    parser.add_argument("--strict", action="store_true", help="任一差异返回 1")
    args = parser.parse_args(argv)
    if not args.previous and not args.patches:
        parser.error("至少提供一个补丁或 --previous")
    try:
        current = read_catalog_file(args.base)
        previous = read_catalog_file(args.previous) if args.previous else None
        reports = {}
        if args.previous:
            if previous is None:
                raise CatalogError("invalid_schema")
            reports["source"] = compare(current, previous)
        for path in args.patches:
            patch = read_catalog_file(path)
            if patch is None:
                raise CatalogError("invalid_schema")
            reports[str(path)] = compare(current, patch=patch)
    except CatalogError as exc:
        print(f"语言目录无效：{exc.code}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2))
    else:
        for name, groups in reports.items():
            print(name)
            for field, entries in groups.items():
                print(f"  {LABELS.get(field, field)}：{len(entries)}")
                for key, value in entries.items():
                    print(f"    {key}: {json.dumps(value, ensure_ascii=False)}")
    if any(g.get("game_invalid") or g.get("overrides_invalid") or g.get("obsolete") or g.get("parameter_mismatch") for g in reports.values()):
        return 2
    return int(args.strict and any(any(g.values()) for g in reports.values()))


if __name__ == "__main__":
    raise SystemExit(main())
