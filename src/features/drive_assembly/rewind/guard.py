# 倒带只检查弹窗和主页面；不采集整帧日志，不分类动画。
from __future__ import annotations

from typing import Any

import numpy as np

from src.integrations.vision.recognition.ocr.task_session import OcrTaskSession
from src.integrations.vision.window_capture import WindowRect, game_content_rect, scale_region


def inspect_frame(image: Any, rect: WindowRect, ocr: OcrTaskSession) -> bool:
    """确认主页面返回 True，过渡画面返回 False；遮挡或截图异常必须中止。"""
    frame = np.asarray(image)
    w, h = rect.width, rect.height
    if (frame.ndim != 3 or frame.shape[:2] != (h, w) or frame.shape[2] not in (3, 4)
            or frame.dtype != np.uint8 or min(w, h) < 320):
        raise RuntimeError("倒带画面无法核对，已停止操作。")
    canvas = game_content_rect(w, h)

    def crop(x1, y1, x2, y2, step=1):
        a, b, c, d = scale_region((x1, y1, x2, y2), w, h, (2560, 1440), content_rect=canvas)
        return frame[b:d:step, a:c:step]

    # 弹窗覆盖底图时仍能看到投币器，必须先排除横幅；仅疑似弹窗调用已有 OCR。
    body = crop(450, 590, 2100, 850, 12)[:, :, :3]
    if (body.min(axis=2) > 175).mean() > 0.80 and crop(780, 440, 1780, 550, 8)[:, :, :3].mean() < 105:
        text = "".join("".join(ocr.extract_text(crop(760, 650, 1800, 790))).split())
        if "背包" in text and ("空间" in text or "清理" in text):  # ui-text: internal
            raise RuntimeError("背包空间不足，倒带已停止。请先清理背包。")
        raise RuntimeError("检测到未确认的弹窗，倒带已停止。")

    # 只采样两侧色环、中央投币槽与高亮栏，避开价格、背景和文字。
    def pink(region):
        b, g, r = np.moveaxis(region[:, :, :3], 2, 0)
        return ((r > 155) & (g < 105) & (b > 45) & (b < 185)).mean() > 0.48

    def slot(x, left):
        ring = crop(x-108, 993, x-98, 1065)
        if left:
            b, g, r = np.moveaxis(ring[:, :, :3], 2, 0)
            colored = ((g > 70) & (b > 55) & (r < 65)).mean() > 0.48
        else:
            colored = pink(ring)
        center = crop(x-4, 996, x+4, 1060)[:, :, :3]
        side = crop(x+20, 1025, x+46, 1060)[:, :, :3]
        return colored and side.mean() - center.mean() > 75

    tabs = sum(pink(crop(x-180, 1275, x+180, 1325, 4)) for x in (780, 1280, 1780))
    return bool(tabs == 1 and slot(814, True) and slot(1768, False))
