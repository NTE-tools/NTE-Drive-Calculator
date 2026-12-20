# 主库和图鉴共用当前正式行补录，不改已审定种子或推测缺失日期。
from datetime import datetime
import sqlite3


def supplement_annotations(connection: sqlite3.Connection, characters: dict, memberships: set) -> None:
    qualities = {"EItemQuality::ITEM_QUALITY_ORANGE": "S", "EItemQuality::ITEM_QUALITY_PURPLE": "A"}
    remaining = connection.execute(
        "SELECT character_id, mainland_show_time, source_row_id FROM character "
        "WHERE character_id NOT IN (SELECT character_id FROM character_release_annotation)"
    ).fetchall()
    for identity, shown, source in remaining:
        row = characters.get(str(identity))
        if not row:
            continue
        quality = qualities.get(row.get("ItemQuality"))
        types = {kind for actor, kind in memberships if actor == identity}
        acquisition = next(iter(types)) if len(types) == 1 else None
        date = datetime.fromisoformat(shown).date().isoformat() if shown else None
        connection.execute(
            "INSERT INTO character_release_annotation VALUES (?,?,?,?,?,?,?,?)",
            (identity, quality, "official" if quality else None,
             acquisition, "official" if acquisition else None,
             date, "official" if date else None, source),
        )
