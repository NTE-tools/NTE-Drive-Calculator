# 封装 wududev 赞助下载渠道的版本目录、只读 Key 查验与一次性票据领取。
from __future__ import annotations

import json
import re
from time import monotonic
import urllib.error
import urllib.request
import uuid

from src.app.version import version_order_key
from src.domain.localization.catalog import localized_text
from src.integrations.updates.mirror import (
    UPDATE_CHECK_TIMEOUT_SECONDS,
    UpdateDownloadCancelled,
    _CHUNK_SIZE,
    _MAX_METADATA_BYTES,
    _checkpoint,
    _open,
    _read,
    is_newer_version,
)


WUDUDEV_SHORT_KEY_RE = re.compile(r"WD-(?:[0-9A-HJKMNP-TV-Z]{5}-){3}[0-9A-HJKMNP-TV-Z]{5}")
_DOWNLOAD_PATH_RE = re.compile(r"/api/download/[0-9a-f]{64}")
_VERSION_FALLBACK_RE = re.compile(r"\d+\.\d+\.\d+(?:\.(?:T\d{6}|(?:\d{8}|\d{12})T))?", re.IGNORECASE)
_TEST_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+\.(?:T\d{6}|(?:\d{8}|\d{12})T)$", re.IGNORECASE)

WUDUDEV_FAILURE_MESSAGE = "赞助下载服务请求失败，请稍后重试。"
WUDUDEV_ERROR_MESSAGES: dict[str, tuple[str, str]] = {
    "KEY_INVALID": (
        "ui.settings.wududev.err.key_invalid",
        "赞助 Key 无效，请输入 26 位新 Key。",
    ),
    "NO_DOWNLOAD_RIGHT": (
        "ui.settings.wududev.err.no_download_right",
        "当前赞助 Key 尚未包含本期下载权益，请前往赞助页续期或赞助后重试。",
    ),
    "DOWNLOAD_LIMIT": (
        "ui.settings.wududev.err.download_limit",
        "已达到该版本或今日下载次数上限，请稍后再试。",
    ),
    "DOWNLOAD_LINKS_PENDING": (
        "ui.settings.wududev.err.links_pending",
        "待使用的下载链接过多，请稍等链接过期后再重试。",
    ),
    "LIFETIME_REFUND_PENDING": (
        "ui.settings.wududev.err.refund_pending",
        "当前长久赞助正在退款处理中，暂时无法领取下载链接。",
    ),
    "VERSION_RETIRED": (
        "ui.settings.wududev.err.version_retired",
        "该版本已下架停止下载，请重新检查更新后再试。",
    ),
    "VERSION_NOT_FOUND": (
        "ui.settings.wududev.err.version_not_found",
        "暂时找不到当前可下载的安装包，请稍后重试。",
    ),
    "LINK_EXPIRED": (
        "ui.settings.wududev.err.link_expired",
        "下载链接已失效，请重新点击赞助下载。",
    ),
    "RATE_LIMITED": (
        "ui.settings.wududev.err.rate_limited",
        "操作过于频繁，请稍等几秒再试。",
    ),
    "VERSION_CREDIT_CONFIRM": (
        "ui.settings.wududev.err.credit_confirm",
        "当前版本需要消耗 1 个未来版本名额解锁。",
    ),
}


def normalize_sponsor_key(raw: object) -> str:
    return str(raw or "").strip().upper()


def is_valid_sponsor_key_format(raw: object) -> bool:
    key = normalize_sponsor_key(raw)
    return key.isascii() and bool(WUDUDEV_SHORT_KEY_RE.fullmatch(key))


def _error_message(code: str, http_status: int = 0) -> str:
    entry = WUDUDEV_ERROR_MESSAGES.get(code)
    if entry is not None:
        return localized_text(None, entry[0], entry[1])
    if http_status == 429:
        return localized_text(None, "ui.settings.wududev.err.rate_limited", "操作过于频繁，请稍等几秒再试。")
    return localized_text(None, "ui.settings.wududev.err.generic", WUDUDEV_FAILURE_MESSAGE)


def _read_json_stream(response, cancel_check, deadline) -> dict:
    chunks, size = [], 0
    while True:
        _checkpoint(cancel_check, deadline)
        block = _read(response, min(_CHUNK_SIZE, _MAX_METADATA_BYTES + 1 - size))
        _checkpoint(cancel_check, deadline)
        if not block:
            break
        size += len(block)
        if size > _MAX_METADATA_BYTES:
            raise ValueError("response too large")  # ui-text: internal
        chunks.append(block)
    payload = json.loads(b"".join(chunks).decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("response not object")  # ui-text: internal
    return payload


def _request_json(
    url: str,
    app_version: str,
    *,
    method: str = "GET",
    body: dict | None = None,
    timeout: float = UPDATE_CHECK_TIMEOUT_SECONDS,
    cancel_check=None,
) -> tuple[int, dict]:
    deadline = monotonic() + timeout
    _checkpoint(cancel_check, deadline)
    headers = {
        "User-Agent": f"NTE-Drive-Calc/{app_version}",
        "Accept": "application/json",
    }
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _open(request, timeout) as response:
            return int(getattr(response, "status", 200) or 200), _read_json_stream(response, cancel_check, deadline)
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        try:
            payload = _read_json_stream(exc, cancel_check, deadline)
        except Exception:
            payload = {}
        finally:
            try:
                exc.close()
            except Exception:
                pass
        return status, payload


def _extract_version(entry: dict) -> str:
    explicit = str(entry.get("version") or "").strip()
    if explicit:
        return explicit
    matched = _VERSION_FALLBACK_RE.search(str(entry.get("title") or ""))
    return matched.group(0) if matched else ""


def _extract_channel(entry: dict, version: str) -> str:
    channel = str(entry.get("channel") or "").strip().lower()
    if channel in {"stable", "test"}:
        return channel
    return "test" if _TEST_VERSION_RE.fullmatch(version) else "stable"


def fetch_wududev_versions(
    api_base: str,
    app_version: str,
    *,
    timeout: float = UPDATE_CHECK_TIMEOUT_SECONDS,
    cancel_check=None,
) -> dict:
    """读取赞助渠道公开版本清单（不携带 Key，不触发任何权益消耗）。"""
    base = str(api_base).rstrip("/")
    try:
        status, payload = _request_json(
            f"{base}/api/versions",
            app_version,
            method="GET",
            timeout=timeout,
            cancel_check=cancel_check,
        )
        if status != 200:
            code = str(payload.get("code") or f"HTTP_{status}")
            return {"has_release": False, "newer": False, "code": code, "error": _error_message(code, status)}
        versions = payload.get("versions")
        if not isinstance(versions, list):
            raise ValueError("missing versions list")  # ui-text: internal
        # 服务端可按发布时间或管理顺序返回；只选每个渠道的最高有效版，不回放历史。
        releases = {}
        for entry in versions:
            if not isinstance(entry, dict) or entry.get("status") != "active":
                continue
            uid = str(entry.get("id") or "").strip()
            latest = _extract_version(entry).removeprefix("v").removeprefix("V")
            if not uid or len(latest) > 48 or not _VERSION_FALLBACK_RE.fullmatch(latest):
                continue
            channel = _extract_channel(entry, latest)
            candidate = {
                "has_release": True, "version_id": uid, "latest": latest,
                "title": str(entry.get("title") or latest).strip(),
                "channel": channel, "is_test": channel == "test",
                "newer": is_newer_version(latest, app_version),
                "message": str(entry.get("release_note") or "").strip() if channel == "test" else "",
                "published_at": entry.get("published_at"),
            }
            if channel not in releases or is_newer_version(latest, releases[channel]["latest"]):
                releases[channel] = candidate
        if not releases:
            return {"has_release": False, "newer": False, "code": "VERSION_NOT_FOUND", "error": _error_message("VERSION_NOT_FOUND")}
        latest = max(releases.values(), key=lambda r: (version_order_key(r["latest"]), not r["is_test"]))
        return dict(latest, stable=releases.get("stable"), beta=releases.get("test"))
    except UpdateDownloadCancelled:
        raise
    except (ValueError, UnicodeDecodeError, urllib.error.URLError, TimeoutError, OSError) as exc:
        return {
            "has_release": False,
            "newer": False,
            "code": "NETWORK_ERROR",
            "error": localized_text(
                None,
                "ui.settings.wududev.err.request_failed",
                "赞助更新请求失败（{name}）。",
                name=f"{type(exc).__name__}",
            ),
        }


def lookup_wududev_key(
    api_base: str,
    sponsor_key: str,
    app_version: str,
    *,
    timeout: float = UPDATE_CHECK_TIMEOUT_SECONDS,
    cancel_check=None,
) -> dict:
    """只读校验赞助 Key 是否真实存在及权益状态；不扣次数，不触发长久赞助退款截止。"""
    key = normalize_sponsor_key(sponsor_key)
    if not is_valid_sponsor_key_format(key):
        return {"status": "invalid", "code": "KEY_INVALID", "error": _error_message("KEY_INVALID")}
    base = str(api_base).rstrip("/")
    try:
        status, payload = _request_json(
            f"{base}/api/keys/lookup",
            app_version,
            method="POST",
            body={"key": key},
            timeout=timeout,
            cancel_check=cancel_check,
        )
        if status == 200:
            owned = payload.get("owned_versions")
            owned_ids = frozenset(
                str(item.get("id") or "").strip()
                for item in (owned if isinstance(owned, list) else ())
                if isinstance(item, dict) and str(item.get("status") or "") == "active" and str(item.get("id") or "").strip()
            )
            credits_raw = payload.get("version_credits_remaining")
            credits = int(credits_raw) if isinstance(credits_raw, int) and not isinstance(credits_raw, bool) and credits_raw > 0 else 0
            return {
                "status": "valid",
                "is_lifetime": bool(payload.get("is_lifetime")),
                "lifetime_until": str(payload.get("lifetime_until") or "").strip(),
                "owned_version_ids": owned_ids,
                "version_credits_remaining": credits,
            }
        code = str(payload.get("code") or f"HTTP_{status}")
        if status == 404 or code == "KEY_INVALID":
            return {"status": "invalid", "code": "KEY_INVALID", "error": _error_message("KEY_INVALID")}
        return {"status": "error", "code": code, "error": _error_message(code, status)}
    except UpdateDownloadCancelled:
        raise
    except (ValueError, UnicodeDecodeError, urllib.error.URLError, TimeoutError, OSError) as exc:
        return {
            "status": "error",
            "code": "NETWORK_ERROR",
            "error": localized_text(
                None,
                "ui.settings.wududev.err.request_failed",
                "赞助更新请求失败（{name}）。",
                name=f"{type(exc).__name__}",
            ),
        }


def key_has_version_right(lookup_result: dict, version_id: str) -> bool:
    if not isinstance(lookup_result, dict) or lookup_result.get("status") != "valid":
        return False
    if lookup_result.get("is_lifetime"):
        return True
    owned = lookup_result.get("owned_version_ids") or ()
    if version_id and version_id in owned:
        return True
    return int(lookup_result.get("version_credits_remaining") or 0) > 0


def redeem_wududev_download(
    api_base: str,
    sponsor_key: str,
    version_id: str,
    app_version: str,
    *,
    client_request_id: str | None = None,
    use_version_credit: bool = False,
    timeout: float = 15,
    cancel_check=None,
) -> dict:
    """凭赞助 Key 领取当前版本的一次性下载票据，仅在用户主动点击下载时调用。"""
    key = normalize_sponsor_key(sponsor_key)
    request_id = str(client_request_id or uuid.uuid4())
    if not is_valid_sponsor_key_format(key):
        return {"ok": False, "code": "KEY_INVALID", "client_request_id": request_id, "error": _error_message("KEY_INVALID")}
    base = str(api_base).rstrip("/")
    try:
        status, payload = _request_json(
            f"{base}/api/redeem",
            app_version,
            method="POST",
            body={
                "key": key,
                "version_id": str(version_id).strip(),
                "client_request_id": request_id,
                "use_version_credit": bool(use_version_credit),
            },
            timeout=timeout,
            cancel_check=cancel_check,
        )
        if status != 200:
            code = str(payload.get("code") or f"HTTP_{status}")
            return {
                "ok": False,
                "code": code,
                "client_request_id": request_id,
                "error": _error_message(code, status),
            }
        download_path = str(payload.get("download_url") or "").strip()
        sha256 = str(payload.get("sha256") or "").strip().lower()
        size_bytes = payload.get("size_bytes")
        if (
            not _DOWNLOAD_PATH_RE.fullmatch(download_path)
            or len(sha256) != 64
            or any(c not in "0123456789abcdef" for c in sha256)
            or isinstance(size_bytes, bool)
            or not isinstance(size_bytes, int)
            or size_bytes <= 0
        ):
            raise ValueError("invalid redeem payload")  # ui-text: internal
        return {
            "ok": True,
            "code": "OK",
            "client_request_id": request_id,
            "url": base + download_path,
            "sha256": sha256,
            "size_bytes": size_bytes,
            "filename": str(payload.get("filename") or "").strip(),
            "expires_at": payload.get("expires_at"),
        }
    except UpdateDownloadCancelled:
        raise
    except (ValueError, UnicodeDecodeError, urllib.error.URLError, TimeoutError, OSError) as exc:
        return {
            "ok": False,
            "code": "NETWORK_ERROR",
            "client_request_id": request_id,
            "error": localized_text(
                None,
                "ui.settings.wududev.err.request_failed",
                "赞助更新请求失败（{name}）。",
                name=f"{type(exc).__name__}",
            ),
        }
