# 验收同一配装响应中的驱动格块：按格集合复核，不在 Python 重新摆盘。
from collections.abc import Mapping


CAPABILITY = "allocation_drive_blocks_v1"


def validate_drive_blocks(blocks, board, shapes_by_uid, matrices=None):
    """返回按真实 UID 索引的独立格块；传入矩阵时一并复核固定方向。"""
    if not isinstance(blocks, list) or len(blocks) != len(shapes_by_uid):
        raise ValueError("drive block identities")
    expected = {
        (r, c): shape
        for r, row in enumerate(board, 1) for c, shape in enumerate(row, 1)
        if shape != "XX" and not (type(shape) is int and shape < 0)
    }
    occupied, result = set(), {}
    for block in blocks:
        if not isinstance(block, Mapping) or set(block) != {"uid", "shape_id", "cells"}:
            raise ValueError("drive block fields")
        uid, shape, raw = block["uid"], block["shape_id"], block["cells"]
        if (not isinstance(uid, str) or uid in result or uid not in shapes_by_uid
                or shape != shapes_by_uid[uid] or not isinstance(raw, list) or not 1 <= len(raw) <= 20):
            raise ValueError("drive block binding")
        cells = []
        for cell in raw:
            if (not isinstance(cell, (tuple, list)) or len(cell) != 2
                    or any(type(index) is not int for index in cell)):
                raise ValueError("drive block coordinate")
            pair = tuple(cell)
            if pair in occupied or expected.get(pair) != shape:
                raise ValueError("drive block occupancy")
            occupied.add(pair)
            cells.append(pair)
        if matrices is not None:
            footprint = {(r, c) for r, row in enumerate(matrices[shape]) for c, value in enumerate(row)
                         if value == 1}
            if not footprint or _normalize(cells) != _normalize(footprint):
                raise ValueError("drive block footprint")
        result[uid] = tuple(sorted(cells))
    if occupied != expected.keys():
        raise ValueError("drive block coverage")
    return result


def _normalize(cells):
    top = min(r for r, _ in cells)
    left = min(c for _, c in cells)
    return {(r - top, c - left) for r, c in cells}
