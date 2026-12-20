# 用合成画面验证倒带两次返回、弹窗拦截与未知状态停机。
from unittest.mock import Mock, call

import numpy as np
import pytest

from src.features.drive_assembly.rewind.execution import RewindExecutionRequest, execute_rewind_request
from src.integrations.vision.window_capture import WindowRect


def main_frame(tab=1):
    frame = np.zeros((1440, 2560, 3), np.uint8)
    for x, color in ((814, (100, 130, 0)), (1768, (90, 0, 200))):
        y, dx = np.ogrid[-125:125, -125:125]
        area = frame[905:1155, x-125:x+125]
        area[dx**2 + y**2 < 120**2] = color
        area[dx**2 + y**2 < 85**2] = 215
        area[70:180, 118:132] = 0
    x = (780, 1280, 1780)[tab]
    frame[1265:1335, x-210:x+210] = (130, 44, 250)
    return frame


def popup():
    image = main_frame()
    image[420:1020] = 25
    image[560:880] = 232
    image[910:990, 790:1240] = image[910:990, 1320:1770] = 218
    return image


def scenario(frames, text="背包没有足够的空间，请先清理背包", balance="1200"):
    rect = WindowRect(0, 0, 2560, 1440)
    backend = Mock()
    ocr = Mock()
    ocr.extract_text.side_effect = [[balance], [text]]
    images = iter([main_frame(), main_frame(), *frames])
    def run():
        return execute_rewind_request(
            RewindExecutionRequest(("purple",), "none"), backend=backend,
            capture=lambda: (next(images), rect), ocr_engine=ocr, should_stop=lambda: False)
    return run, backend, ocr


@pytest.mark.parametrize("late", [False, True])
def test_full_stops_without_extra_input(late):
    frames = [popup()]
    if late:
        frames.insert(0, np.full_like(frames[0], 70))
    run, backend, ocr = scenario(frames)
    with pytest.raises(RuntimeError, match="背包空间不足"):
        run()
    assert backend.press_key.call_count == int(late)
    assert backend.click.call_count == 3
    assert ocr.extract_text.call_count == 2


def test_unknown_dialog_is_not_dismissed():
    run, backend, _ = scenario([popup()], text="unknown")
    with pytest.raises(RuntimeError, match="弹窗"):
        run()
    backend.press_key.assert_not_called()


def test_no_return_never_retries_escape_or_click():
    run, backend, _ = scenario([np.full_like(main_frame(), 70)] * 4)
    with pytest.raises(RuntimeError, match="主页面"):
        run()
    assert backend.press_key.call_args_list == [call("esc"), call("esc")]
    assert backend.click.call_count == 3


def test_unchanged_home_does_not_escape_or_repeat():
    run, backend, _ = scenario([main_frame()])
    with pytest.raises(RuntimeError, match="结果"):
        run()
    backend.press_key.assert_not_called()
    assert backend.click.call_count == 3


@pytest.mark.parametrize("slow", [True, False])
def test_double_escape_no_regular_ocr(slow):
    frames = [np.full_like(main_frame(), 70)] * (2 + int(slow)) + [main_frame()]
    run, backend, ocr = scenario(frames, balance="600")
    assert run().ten_draws == 1
    assert backend.press_key.call_args_list == [call("esc"), call("esc")]
    assert ocr.extract_text.call_count == 1


@pytest.mark.parametrize("tab", [0, 1, 2])
def test_three_tab_positions_require_both_coin_slots(tab):
    from src.features.drive_assembly.rewind.guard import inspect_frame

    image = main_frame(tab)
    rect = WindowRect(0, 0, 2560, 1440)
    engine = Mock()
    assert inspect_frame(image, rect, engine)
    image[900:1150, 680:950] = 0
    assert not inspect_frame(image, rect, engine)
    engine.extract_text.assert_not_called()


def test_starting_with_full_prompt_never_clicks():
    backend = Mock()
    engine = Mock()
    engine.extract_text.return_value = ["背包没有足够的", "空间"]
    with pytest.raises(RuntimeError, match="背包空间不足"):
        execute_rewind_request(
            RewindExecutionRequest(), backend=backend, ocr_engine=engine, should_stop=lambda: False,
            capture=lambda: (popup(), WindowRect(0, 0, 2560, 1440)))
    backend.click.assert_not_called()
    backend.press_key.assert_not_called()


def test_full_on_last_recheck_blocks_next_draw():
    transition = np.full_like(main_frame(), 70)
    run, backend, _ = scenario([transition, transition, transition, popup()])
    with pytest.raises(RuntimeError, match="背包空间不足"):
        run()
    assert backend.press_key.call_args_list == [call("esc"), call("esc")]
    assert backend.click.call_count == 3
