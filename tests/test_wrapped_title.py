"""长名字折成两行的标题（英文客户端「Take'em Down Down / Down」）：用真实 OCR 读合成画面。"""

import numpy as np
import pytest

from lolhex import cloud
from lolhex.vision import detector as D
from lolhex.vision.capture import mask_drawn
from lolhex.vision.detector import AugmentDetector, Calibration
from lolhex.vision.matcher import NameMatcher
from lolhex.vision.window import Rect

W, H = 1920, 1080
WIN = Rect(0, 0, W, H)
NAMES = {"1": "Take'em Down Down Down", "2": "Heavy Is The Crown", "3": "Shrink Ray", "4": "Crimson Cobalt",
         "5": "Stats!", "6": "Stats on Stats on Stats!", "7": "Stats on Stats!"}
WRAPPED = ("Take'em Down Down", "Down")


def draw(cards):
    import cv2
    img = np.full((H, W, 3), 12, np.uint8)
    for box, card in zip(Calibration.default(W, H, len(cards)).pixel_boxes(W, H), cards):
        lines = (card,) if isinstance(card, str) else card
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        for k, text in enumerate(reversed(lines)):
            (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_DUPLEX, 0.68, 1)
            y = cy - k * D.TITLE_LINE_H * H
            cv2.putText(img, text, (round(cx - tw / 2), round(y + th / 2)), cv2.FONT_HERSHEY_DUPLEX, 0.68,
                        (235, 235, 235), 1, cv2.LINE_AA)
    return img


def make(count):
    det = AugmentDetector(NameMatcher(NAMES, min_margin=6.0))
    det.calibration = Calibration.default(W, H, count)
    det._layout_changed()
    return det


def read(det, img, drawn=()):
    r = det.strip_rect(WIN)
    strip = img[r.top:r.top + r.height, r.left:r.left + r.width].copy()
    mask_drawn(strip, r, drawn)
    return det.check_strip(strip, WIN)


@pytest.mark.parametrize("cards,want", [
    ([WRAPPED, "Heavy Is The Crown", "Shrink Ray", "Crimson Cobalt"], ["1", "2", "3", "4"]),
    (["Heavy Is The Crown", WRAPPED, "Shrink Ray"], ["2", "1", "3"]),
    # 最后一行正好是另一个海克斯的名字：不能认成它
    ([("Stats on Stats on", "Stats!"), "Heavy Is The Crown", "Shrink Ray"], ["6", "2", "3"]),
    (["Stats!", "Heavy Is The Crown", "Shrink Ray"], ["5", "2", "3"]),
])
def test_strip_and_full_scan_read_wrapped_title(cards, want):
    img = draw(cards)
    offer = read(make(len(cards)), img)
    assert offer.slots == want
    full = make(len(cards)).scan_full(img)
    assert full.slots == want
    for o in (offer, full):
        for card, up in zip(cards, o.raised):
            if not isinstance(card, str):
                assert up == round(D.TITLE_LINE_H * H)
    assert [bool(v) for v in full.raised] == [not isinstance(c, str) for c in cards]


def test_single_line_titles_are_not_read_twice():
    det = make(3)
    offer = read(det, draw(["Heavy Is The Crown", "Shrink Ray", "Crimson Cobalt"]))
    assert offer.slots == ["2", "3", "4"] and offer.raised == (0, 0, 0)
    assert "title_upper" not in det.cost and det.cost["strip_ocr"] == 3


def test_reroll_into_wrapped_title_hidden_by_old_badge():
    """刷新出两行标题时，旧标签还盖着上面那行：先让标签让开，下一轮就能认出。"""
    det = make(3)
    read(det, draw(["Crimson Cobalt", "Heavy Is The Crown", "Shrink Ray"]))
    img = draw([WRAPPED, "Heavy Is The Crown", "Shrink Ray"])
    a, b, c, d = det.calibration.pixel_boxes(W, H)[0]
    badge = Rect(a, b - 60, c - a, 68)
    for _ in range(3):
        offer = read(det, img, [badge])
    assert offer.slots[0] is None and offer.raised[0] > 0
    moved = Rect(a, badge.top - offer.raised[0], badge.width, badge.height)
    for _ in range(2):
        offer = read(det, img, [moved])
    assert offer.slots == ["1", "2", "3"]
    # 画面不动时走缓存；定期复查也不会变回未知
    assert read(det, img, [moved]).source == "cache"
    for cell in det._cells:
        cell["at"] -= 100
    assert [read(det, img, [moved]).slots for _ in range(4)][-1] == ["1", "2", "3"]


def test_unknown_text_above_does_not_invent_a_name():
    offer = read(make(3), draw([("Damage", "Qwertyuiop"), "Heavy Is The Crown", "Shrink Ray"]))
    assert offer.slots == [None, "2", "3"]


def test_switch_off(monkeypatch):
    real = cloud.feature
    monkeypatch.setattr(cloud, "feature", lambda n, default=True: False if n == "wrapped_title" else real(n, default))
    det = make(3)
    offer = read(det, draw([WRAPPED, "Heavy Is The Crown", "Shrink Ray"]))
    assert offer.slots == [None, "2", "3"] and offer.raised == (0, 0, 0)


@pytest.mark.parametrize("position", ["top", "bottom"])
def test_badge_leaves_upper_line_visible(position):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from lolhex.ui.overlay import BadgeLayer
    layer = BadgeLayer()
    layer.target_h = H
    boxes = Calibration.default(W, H).pixel_boxes(W, H)
    slot = {"index": 0, "verdict": "unknown", "augment_id": None}
    def rect(raised):
        snap = {"evaluation": {"slots": [slot], "hero_id": "1"}, "settings": {"badge_position": position},
                "offer": {"boxes": boxes, "padded": True, "raised": raised}}
        return layer._badge_layout(snap)[0][4]
    up = round(D.TITLE_LINE_H * H)
    before, after = rect((0, 0, 0)), rect((up, 0, 0))
    if position == "bottom":
        assert after == before
    else:
        assert after.y() < before.y() and after.bottom() <= D._title_line(boxes[0], H, 1)[1]
    assert app is not None


def test_chinese_titles_never_trigger_the_extra_read():
    assert not D._can_wrap("完全不认识的新卡") and D._can_wrap("Down") and D._can_wrap("のかけら")
