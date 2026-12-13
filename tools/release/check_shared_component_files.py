# 只比较离线暂存的四个共用 DLL，不替代任何发行渠道的验签。
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re

from src.integrations.components._shared_approval_binding import _bounded_digest, _plain
from src.integrations.components._shared_market_offer import SHARED_PROXY_PATHS
from src.integrations.components.native_plugin_bundle import (
    NativePluginBundleInspection, SPLIT_PLUGIN_LAYOUT, inspect_native_plugin_bundle,
)

_FULL_MARKET_COMMIT = re.compile(r'[0-9a-f]{40}')


def _check_file(path: Path, size: int, expected: str) -> bool:
    observed = _plain(path)
    if observed.st_size != size:
        return False
    # 读取量由可信清单限定；读完还须核对长度与同一描述符上的状态。
    with path.open('rb') as stream:
        before = os.fstat(stream.fileno())
        if before.st_size != size or not os.path.samestat(observed, before):
            return False
        actual = _bounded_digest(stream, size)
        after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            return False
        if not os.path.samestat(after, _plain(path)):
            return False
    return actual == expected


def _reference_bundle(reference: Path, market_source_commit: str | None) -> NativePluginBundleInspection:
    bundle = inspect_native_plugin_bundle(reference)
    if not bundle.ready or bundle.layout != SPLIT_PLUGIN_LAYOUT:
        raise ValueError('reference component bundle did not pass inspection')
    if market_source_commit is not None:
        if not _FULL_MARKET_COMMIT.fullmatch(market_source_commit) or market_source_commit == '0' * 40:
            raise ValueError('expected the full UETools commit from the verified market catalog')
        if market_source_commit != bundle.source_commits['capture']:
            raise ValueError('Calc and market declare different UETools source commits')
    if not set(SHARED_PROXY_PATHS) <= set(bundle.deployment_paths.values()):
        raise ValueError('reference lacks the complete shared DLL set')
    return bundle


def _component_facts(bundle: NativePluginBundleInspection) -> dict[str, tuple[int, str]]:
    facts = {}
    for role, relative in bundle.deployment_paths.items():
        if relative not in SHARED_PROXY_PATHS:
            continue
        source = bundle.roles[role]
        size = bundle.file_sizes[source]
        facts[relative] = (size, bundle.files[source])
    return facts


def check_shared_component_files(
    reference: Path, staged_game_files: Path, *, market_source_commit: str | None = None,
) -> int:
    """A 阶段：只对照独立暂存目录字节，不校验归档来源或运行能力。"""
    facts = _component_facts(_reference_bundle(reference, market_source_commit))

    stage = staged_game_files.absolute()
    _plain(stage, directory=True)
    # 仅核对独立暂存位置，不接受真实游戏目录；不遍历子目录。
    try:
        (stage / 'HTGame.exe').lstat()
    except FileNotFoundError:
        pass
    else:
        raise ValueError('expected a staging directory, not a game installation')
    _plain(stage / 'plugins', directory=True)

    expected_paths = set(facts)
    seen = set()
    for directory, prefix in ((stage, ''), (stage / 'plugins', 'plugins/')):
        for path in directory.iterdir():
            if path.suffix.casefold() not in {'.dll', '.sig'}:
                continue
            relative = prefix + path.name
            if relative not in expected_paths:
                raise ValueError('unexpected staging component or noncanonical filename')
            seen.add(relative)
    if seen != expected_paths:
        raise ValueError('staging is missing one or more canonical component files')

    for relative, (size, sha256) in facts.items():
        if not _check_file(stage / relative, size, sha256):
            raise ValueError(f'staging size or SHA-256 differs from reference: {relative}')
    return len(seen)


def main() -> int:
    parser = argparse.ArgumentParser(description='Compare an offline staging directory with a trusted Calc reference.')
    parser.add_argument('--reference', type=Path, required=True, help='Calc application root with reviewed provenance')
    parser.add_argument('--staged-game-files', type=Path, required=True)
    parser.add_argument('--market-source-commit')
    args = parser.parse_args()
    count = check_shared_component_files(args.reference, args.staged_game_files,
                                         market_source_commit=args.market_source_commit)
    print(f'{count} shared DLLs match the reference; offline byte comparison only')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
