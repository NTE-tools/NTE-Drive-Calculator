# 生成译者模板，检查并打包 UI、游戏词库和国服差异译文。
from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if not __package__:
    sys.path.insert(0, str(ROOT))

from src.domain.localization.catalog import RETIRED_KEYS, make_catalog, valid_locale
from src.integrations.preferences import language_bundle as bundle
from src.integrations.preferences.locale_files import BUNDLED_PATCHES, bundled_text_catalog, read_catalog_file


def parts(doc):
    ui, layers = bundle.split(doc)
    if not layers:
        raise ValueError("expected v2 language file")
    return ui, *layers


def sources(locale):
    ui, game, overrides = parts(read_catalog_file(ROOT / "assets/locales" / f"{locale}.json"))
    if ui["locale"] != locale:
        raise ValueError(locale)
    for key in RETIRED_KEYS:
        ui["messages"].pop(key, None)
    return ui, game, overrides


def serialize(doc):
    # UI 键保持旧版每行四个空格的缩进，避免迁移时重写贡献者的译文行。
    head = {k: v for k, v in doc.items() if k not in ("ui", "game")}
    text = json.dumps(head, ensure_ascii=False, indent=2)[:-2]
    text += ',\n  "ui": ' + json.dumps(doc["ui"], ensure_ascii=False, indent=2)
    text += ',\n  "game": ' + json.dumps(doc["game"], ensure_ascii=False, indent=1) + '\n}\n'
    data = text.encode()
    if len(data) > bundle.LIMIT or bundle.parse(data) != doc:
        raise ValueError("invalid output")
    return data


def template(output, locale):
    if not valid_locale(locale) or locale in {"zh-CN", "qps-ploc", "zh-TW"}:
        raise ValueError(locale)
    ui, game, overrides = sources("zh-CN")
    ui.update(display_name=locale, locale=locale)
    for layer in (game, overrides):
        for pair in layer["messages"].values():
            pair[1] = ""
    output.mkdir(parents=True, exist_ok=True)
    with (output / f"{locale}.json").open("xb") as stream:
        stream.write(serialize(bundle.unified(ui, game, overrides)))


def validate(ui, game, overrides):
    base = bundled_text_catalog()
    if ui["locale"] == "zh-CN":
        if make_catalog(ui).messages != base.messages:
            raise ValueError("base mismatch")
        bundle.attach(base, (game, overrides))
        if any(a != b for layer in (game, overrides) for a, b in layer["messages"].values()):
            raise ValueError("base game source mismatch")
        return ui["locale"]
    catalog = make_catalog(ui, base=base)
    if catalog.locale in {"qps-ploc", "zh-TW"}:
        raise ValueError(catalog.locale)
    bundle.attach(catalog, (game, overrides))
    expected = set(base.messages) - RETIRED_KEYS
    problems = sorted(expected.symmetric_difference(set(ui["messages"]) - RETIRED_KEYS))
    check_han = catalog.locale.split("-")[0] not in {"zh", "ja", "yue"}
    for key, value in ui["messages"].items():
        if key in RETIRED_KEYS or "ocr" in key or key.startswith("identification."):
            continue
        if (not value.strip() or (check_han and re.search("[一-鿿]", value))
                or value.startswith(("PASSIVE_HIT|", "PASSIVE_ANY_HIT|", "(?:"))):
            problems.append(key)
    for layer, reference in zip((game, overrides), sources("zh-CN")[1:], strict=True):
        rows = layer["messages"]
        problems.extend(sorted(set(reference["messages"]).symmetric_difference(rows)))
        for key, pair in rows.items():
            if (key in reference["messages"] and pair[0] != reference["messages"][key][0]
                    or check_han and re.search("[一-鿿]", pair[1])):
                problems.append(key)
    if problems:
        raise ValueError((len(problems), problems[:12]))
    return catalog.locale


def acceptance(output):
    def run(tool, *args, scale="1"):
        subprocess.run([sys.executable, "-B", "-X", "utf8", tool, *args], cwd=ROOT, check=True,
                       env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_SCALE_FACTOR": scale})

    run("tools/i18n/export_key_context.py", "--output", output / "context.csv",
        "--candidates", output / "pending.json")
    run("tools/quality/check_ui_text_coverage.py")
    run("tools/quality/locale_diff.py", "--strict", *BUNDLED_PATCHES.values())
    for scale in ("1", "1.25", "1.5", "2"):
        pattern = "localization/test*.py" if scale == "1" else "localization/test_inline_languages.py"
        run("tools/quality/run_tests.py", "full", "--pattern", pattern, scale=scale)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "build/language-packs")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--acceptance", action="store_true")
    action.add_argument("--template")
    action.add_argument("--source", type=Path)
    action.add_argument("--check", type=Path)
    args = parser.parse_args()
    if args.template:
        return template(args.output, args.template)
    for source in (args.source, args.check):
        if source and source.suffix.lower() != ".json":
            parser.error("only .json files are supported")
    if args.check:
        print(validate(*parts(read_catalog_file(args.check))), "OK")
        return
    if args.acceptance:
        validate(*parts(read_catalog_file(ROOT / "assets/locales/zh-CN.json")))
        acceptance(args.output.resolve())
    files = [args.source] if args.source else [ROOT / path for path in BUNDLED_PATCHES.values()]
    for path in files:
        doc = read_catalog_file(path)
        ui, game, overrides = parts(doc)
        locale = validate(ui, game, overrides)
        if not args.source and path.stem != locale:
            raise ValueError("locale mismatch")
        args.output.mkdir(parents=True, exist_ok=True)
        dest = args.output / f"{locale}.json"
        if dest.resolve().is_relative_to((ROOT / "assets").resolve()):
            raise ValueError("cannot overwrite bundled assets")
        dest.write_bytes(serialize(doc))
        print(locale, *(len(part["messages"]) for part in (ui, game, overrides)))


if __name__ == "__main__":
    main()
