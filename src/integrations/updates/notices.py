# 处理计算器紧急公告的版本范围、有效时间和本机共享去重。
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from src.app.version import version_order_key

LIMIT = 32768
VERSION = re.compile(r"[0-9]{1,5}(?:\.[0-9]{1,5}){2}(?:\.(?:T[0-9]{6}|[0-9]{8}(?:[0-9]{4})?T))?")


def decode_notice(raw: bytes, version: str, now: int) -> dict | None:
    if not 0 < len(raw) <= LIMIT:
        return None
    try:
        data = json.loads(raw.decode("utf8"))
    except (ValueError, RecursionError):
        return None
    item = data.get("notice") if isinstance(data, dict) else None
    if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not re.fullmatch("[a-f0-9]{32}", item["id"]):
        return None
    for key, maximum in (("title", 40), ("body", 600)):
        text = item.get(key)
        if not isinstance(text, str) or not text.strip() or len(text) > maximum:
            return None
        if re.search(r"[\x00-\x09\x0b-\x1f\x7f<>\ud800-\udfff]", text) or (key == "title" and "\n" in text):
            return None
    start, end = item.get("starts_at"), item.get("ends_at")
    if type(start) is not int or not 0 < start <= now:
        return None
    if end is not None and (type(end) is not int or end <= now):
        return None
    if type(item.get("published_at")) is not int or not 0 < item["published_at"] <= now:
        return None
    scope = item.get("audience")
    if not VERSION.fullmatch(version):
        return None
    if scope == "exact":
        targets = item.get("versions", [item.get("version")])
        if not isinstance(targets, list) or not 1 <= len(targets) <= 32 or version not in targets:
            return None
        if not all(isinstance(v, str) and VERSION.fullmatch(v) for v in targets):
            return None
        item["versions"] = list(dict.fromkeys(targets))
    elif scope not in ("all", "stable" if version_order_key(version)[3] else "beta"):
        return None
    return item


def claim_once(config: Path, uid: str, *, present=None) -> bool:
    # 共用配置目录，不按账号和安装版本分库。可见前的最后一步以主键原子抢占，避免双开。
    with closing(sqlite3.connect(config / "calc_notices.sqlite3", timeout=0.03)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS shown(id TEXT PRIMARY KEY)")
        if not db.execute("INSERT OR IGNORE INTO shown VALUES(?)", (uid,)).rowcount:
            return False
        # 可见前保留事务锁；显示失败或进程退出时不留下永久已读记录。
        if present is not None and not present():
            db.rollback()
            return False
        return True
