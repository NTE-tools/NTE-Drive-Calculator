# 验证原生格块复核只消费给定坐标，不接受同形 UID 重叠或错误方向。
import pytest

from src.domain.equipment.geometry.native_drive_blocks import validate_drive_blocks


def test_native_blocks_bind_each_same_shape_uid_and_reject_overlap():
    board = [["H_2", "H_2", "H_2", "H_2"]]
    shapes = {"a": "H_2", "b": "H_2"}
    matrices = {"H_2": [[1, 1]]}
    blocks = [{"uid": "a", "shape_id": "H_2", "cells": [[1, 1], [1, 2]]},
              {"uid": "b", "shape_id": "H_2", "cells": [[1, 3], [1, 4]]}]
    assert validate_drive_blocks(blocks, board, shapes, matrices) == {"a": ((1, 1), (1, 2)), "b": ((1, 3), (1, 4))}
    blocks[1]["cells"] = [[1, 2], [1, 4]]
    with pytest.raises(ValueError, match="occupancy"):
        validate_drive_blocks(blocks, board, shapes, matrices)
