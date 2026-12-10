# 离线比较已经审查过来源的 Calc 整包与另一渠道暂存的游戏组件，不加载任何程序。
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from src.integrations.components._shared_approval_binding import (
    ApprovalExpectation, _bounded_digest, _plain, match_signed_approval, read_bounded_proof_file,
)
from src.integrations.components._shared_approval_signature import APPROVAL_SIGNATURE_BYTES, MAX_APPROVAL_PAYLOAD
from src.integrations.components._shared_market_offer import (
    MARKET_COMMIT as _FULL_MARKET_COMMIT,
    MARKET_SHA256 as _MARKET_SHA256,
    MAX_MARKET_ARCHIVE as _MAX_MARKET_ARCHIVE,
    MAX_MARKET_CATALOG,
    SHARED_PROXY_PATHS,
    VerifiedSharedMarketOffer,
    parse_verified_shared_market_offer,
)
from src.integrations.components.shared_catalog_discovery import (
    VerifiedSharedDirectory, inspect_shared_catalogs_in_directory,
)
from src.integrations.components.native_plugin_bundle import (
    NativePluginBundleInspection,
    SPLIT_PLUGIN_LAYOUT,
    TRAINING_DEPLOYMENT_PATHS,
    inspect_native_plugin_bundle,
)


_RSA3072_SIGNATURE_BYTES = 384


@dataclass(frozen=True)
class ApprovalReview:
    payload: Path
    detached_signature: Path
    calc_client: tuple[str, Path, Path]
    toolkit_client: tuple[str, Path]


@dataclass(frozen=True)
class MarketComponentParity:
    member_count: int
    publisher_pairs_sha256: str
    approval_payload_sha256: str | None = None
    market_catalog_signature_verified: bool = False


def publisher_pairs_sha256(facts: dict[str, tuple[int, str]]) -> str:
    """与独立验签夹具对表，摘要仅标识已比对的插件和签名字节。"""
    parts = ['nte.publisher-pairs.v1\n']
    parts.extend(f'{name} {digest}\n' for name, (_size, digest) in sorted(facts.items())
                 if name.startswith('plugins/'))
    return hashlib.sha256(''.join(parts).encode('ascii')).hexdigest()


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
    if not TRAINING_DEPLOYMENT_PATHS.keys() <= bundle.deployment_paths.keys():
        raise ValueError('reference lacks the signed Training pair required for shared release')
    return bundle


def _component_facts(bundle: NativePluginBundleInspection) -> dict[str, tuple[int, str]]:
    facts = {}
    for role, relative in bundle.deployment_paths.items():
        if relative not in SHARED_PROXY_PATHS:
            continue
        source = bundle.roles[role]
        size = bundle.file_sizes[source]
        if relative.endswith('.sig') and size != _RSA3072_SIGNATURE_BYTES:
            raise ValueError(f'invalid signature length in reference: {relative}')
        facts[relative] = (size, bundle.files[source])
    return facts


def _match_approval(proof, candidate, facts, market_sha256, calc_client, toolkit_client) -> str:
    return match_signed_approval(
        proof, ApprovalExpectation(candidate.source_commits['capture'], market_sha256, facts,
                                   candidate.capture_protocol_version, candidate.native_capabilities),
        calc_client, toolkit_client,
    )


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


def check_verified_market_archive(
    reference: Path, baseline: Path, archive: Path, *, market_source_commit: str, market_sha256: str,
    approval: ApprovalReview | None = None,
) -> MarketComponentParity:
    """B 阶段：用 Toolkit 成功回执绑定原归档；不代替其验签和实机验证。"""
    candidate, facts = _candidate_facts(reference, baseline, market_source_commit)
    _check_market_archive(archive, facts, market_sha256)
    digest = None
    if approval is not None:
        proof = (
            read_bounded_proof_file(approval.payload, limit=MAX_APPROVAL_PAYLOAD),
            read_bounded_proof_file(approval.detached_signature, limit=APPROVAL_SIGNATURE_BYTES, exact_size=True),
        )
        digest = _match_approval(proof, candidate, facts, market_sha256, approval.calc_client, approval.toolkit_client)
    return MarketComponentParity(len(facts), publisher_pairs_sha256(facts), digest)


def check_signed_market_archive(
    reference: Path, baseline: Path, archive: Path, catalog: Path, *,
    calc_client: tuple[str, Path, Path], toolkit_client: tuple[str, Path],
) -> MarketComponentParity:
    """直接用同一签名目录取得原归档事实及 Calc 证明，不接受外部填写的摘要。"""
    offer = parse_verified_shared_market_offer(read_bounded_proof_file(catalog, limit=MAX_MARKET_CATALOG))
    candidate, facts = _candidate_facts(reference, baseline, offer.source_commit)
    if offer.members != facts:
        raise ValueError('signed market offer does not cover the exact Calc reference members')
    digest = _match_approval(
        (offer.approval_payload, offer.approval_signature), candidate, facts, offer.archive_sha256,
        calc_client, toolkit_client,
    )
    _check_market_archive(archive, facts, offer.archive_sha256, offer=offer)
    return MarketComponentParity(len(facts), publisher_pairs_sha256(facts), digest, market_catalog_signature_verified=True)


def _candidate_facts(
    reference: Path, baseline: Path, market_source_commit: str,
) -> tuple[NativePluginBundleInspection, dict[str, tuple[int, str]]]:
    candidate = _reference_bundle(reference, market_source_commit)
    legacy = _reference_bundle(baseline, None)
    missing = legacy.native_capabilities - candidate.native_capabilities
    if missing:
        raise ValueError('candidate omits Calc baseline capabilities: ' + ', '.join(sorted(missing)))
    return candidate, _component_facts(candidate)


def _check_market_archive(
    archive: Path, facts: dict[str, tuple[int, str]], market_sha256: str, *,
    offer: VerifiedSharedMarketOffer | None = None,
) -> None:
    if not _MARKET_SHA256.fullmatch(market_sha256):
        raise ValueError('expected the archive SHA-256 from the verified market catalog')
    observed = _plain(archive)
    with archive.open('rb') as stream:
        before = os.fstat(stream.fileno())
        if not os.path.samestat(observed, before) or not (0 < before.st_size <= _MAX_MARKET_ARCHIVE):
            raise ValueError('market archive is not a bounded regular file')
        if offer is not None and before.st_size != offer.archive_size:
            raise ValueError('market archive size differs from the signed market offer')
        if _bounded_digest(stream, before.st_size) != market_sha256:
            raise ValueError('market archive differs from the verified SHA-256')
        with ZipFile(stream) as packaged:
            entries = packaged.infolist()
            if len(entries) != len(facts) or {entry.orig_filename for entry in entries} != facts.keys():
                raise ValueError('market archive does not contain the exact canonical member set')
            for entry in entries:
                size, sha256 = facts[entry.orig_filename]
                if entry.file_size != size:
                    raise ValueError(f'market member size differs from reference: {entry.orig_filename}')
                with packaged.open(entry) as member:
                    if _bounded_digest(member, size) != sha256:
                        raise ValueError(f'market member SHA-256 differs from reference: {entry.orig_filename}')
        after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError('market archive changed while being read')
        if not os.path.samestat(after, _plain(archive)):
            raise ValueError('market archive was replaced while being read')


def main() -> int:
    parser = argparse.ArgumentParser(description='Compare an offline staging directory with a trusted Calc reference.')
    parser.add_argument('--reference', type=Path, required=True, help='Calc application root with reviewed provenance')
    input_mode = parser.add_mutually_exclusive_group(required=True)
    input_mode.add_argument('--staged-game-files', type=Path, help='A: extracted host and plugins, not a game directory')
    input_mode.add_argument('--market-archive', type=Path, help='B: original archive from the verified market')
    input_mode.add_argument('--staged-shared-directory', type=Path,
                            help='C: offline copy with the fixed local signed market catalog slots')
    parser.add_argument('--calc-baseline', type=Path, help='B: trusted Calc reference for the existing formal capabilities')
    parser.add_argument('--market-catalog', type=Path, help='B: original signed market catalog with the Calc approval')
    parser.add_argument('--market-sha256', help='B: archive SHA-256 from the separately verified signed market catalog')
    parser.add_argument('--market-source-commit', help='Full UETools commit from the separately verified signed market catalog')
    parser.add_argument('--approval-payload', type=Path, help='B: original approval bytes copied after market verification')
    parser.add_argument('--approval-signature', type=Path, help='B: detached Calc publisher signature of the original approval')
    parser.add_argument('--calc-client', nargs=3, metavar=('VERSION', 'DESKTOP_EXE', 'CAPTURE_CORE_EXE'))
    parser.add_argument('--toolkit-client', nargs=2, metavar=('VERSION', 'DESKTOP_EXE'))
    args = parser.parse_args()
    calc = (args.calc_client[0], Path(args.calc_client[1]), Path(args.calc_client[2])) if args.calc_client else None
    toolkit = (args.toolkit_client[0], Path(args.toolkit_client[1])) if args.toolkit_client else None
    detached_review = (args.approval_payload, args.approval_signature)
    manual_proof = (*detached_review, calc, toolkit)
    approval = None
    if args.staged_shared_directory is not None:
        if calc is None or toolkit is None:
            parser.error('--staged-shared-directory needs both client builds for offline review')
        if any(value is not None for value in (*detached_review, args.calc_baseline, args.market_catalog,
                                                args.market_source_commit, args.market_sha256)):
            parser.error('--staged-shared-directory reads the fixed local catalog slots only')
    elif args.market_catalog is not None:
        if args.market_archive is None or args.calc_baseline is None or calc is None or toolkit is None:
            parser.error('--market-catalog requires --market-archive, --calc-baseline and both client builds')
        if any(value is not None for value in (*detached_review, args.market_source_commit, args.market_sha256)):
            parser.error('--market-catalog derives both signed identities; do not supply outside proof fields')
    elif any(value is not None for value in manual_proof):
        if args.market_archive is None or not all(manual_proof):
            parser.error('approval comparison requires market-archive mode and all four approval/client arguments')
        approval = ApprovalReview(args.approval_payload, args.approval_signature, calc, toolkit)
    parity = None
    local: VerifiedSharedDirectory | None = None
    try:
        if args.staged_shared_directory is not None:
            stage = args.staged_shared_directory.absolute()
            _plain(stage, directory=True)
            # 离线工具只碰存量文件的独立副本，实际客户端另行管理游戏进程边界。
            if any(path.name.casefold() == 'htgame.exe' for path in stage.iterdir()):
                raise ValueError('expected a staged copy, not a game installation')
            local = inspect_shared_catalogs_in_directory(
                stage, inspect_native_plugin_bundle(args.reference), calc_client=calc, toolkit_client=toolkit,
            )
            count = len(local.market_offer.members)
            checks = 'local market catalog and Calc approval signatures, client identities and actual component bytes'
        elif args.market_archive is not None:
            if args.market_catalog is not None:
                parity = check_signed_market_archive(
                    args.reference, args.calc_baseline, args.market_archive, args.market_catalog,
                    calc_client=calc, toolkit_client=toolkit,
                )
            else:
                if args.calc_baseline is None or not args.market_sha256 or not args.market_source_commit:
                    parser.error('--market-archive requires --calc-baseline, --market-sha256 and --market-source-commit')
                parity = check_verified_market_archive(
                    args.reference, args.calc_baseline, args.market_archive,
                    market_source_commit=args.market_source_commit, market_sha256=args.market_sha256, approval=approval,
                )
            count = parity.member_count
            checks = 'source commit, archive/member SHA-256 and Calc baseline declarations'
        else:
            if args.calc_baseline is not None or args.market_sha256 is not None:
                parser.error('--calc-baseline and --market-sha256 are only used with --market-archive')
            count = check_shared_component_files(
                args.reference, args.staged_game_files, market_source_commit=args.market_source_commit,
            )
            checks = 'source commit, size/SHA-256' if args.market_source_commit is not None else 'size/SHA-256 only'
    except OSError:
        parser.exit(1, 'Component file parity failed: staging I/O error\n')
    except (BadZipFile, NotImplementedError, RuntimeError):
        parser.exit(1, 'Component file parity failed: cannot read the verified market archive\n')
    except ValueError as error:
        parser.exit(1, f'Component file parity failed: {error}\n')
    print(f'Component file parity passed: {count} files ({checks}; runtime not checked)')
    if local is not None:
        print(f'local_catalog={local.catalog_name}')
        print(f'approval_payload_sha256={local.approval_payload_sha256}')
        print('Market archive was not opened; individual plugin signatures not checked.')
    if parity is not None:
        print(f'publisher_pairs_sha256={parity.publisher_pairs_sha256}')
        if parity.approval_payload_sha256 is None:
            print('Publisher signatures not verified by this byte-parity check.')
        else:
            print(f'approval_payload_sha256={parity.approval_payload_sha256}')
            print('Calc publisher approval signature verified; components and both client builds match.')
            if parity.market_catalog_signature_verified:
                print('Toolkit market catalog signature verified; individual plugin signatures not checked.')
            else:
                print('Individual plugin signatures and market catalog signature not verified by this check.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
