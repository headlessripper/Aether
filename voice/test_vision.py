"""Act mode's eyes: box parsing and screenshot sizing (no model needed)."""
from PIL import Image

import vision


def test_parse_box():
    assert vision.parse_box('```json\n[{"bbox_2d": [10, 20, 110, 60], "label": "Send"}]\n```') == (10, 20, 110, 60)
    assert vision.parse_box("[300, 40, 200, 10]") == (200, 10, 300, 40)
    assert vision.parse_box("[]") is None
    assert vision.parse_box("I can't see it.") is None


def test_fit_stays_inside_the_token_budget():
    for wh in [(1400, 900), (1920, 1080), (800, 600), (400, 300), (3840, 2160), (500, 1600)]:
        img, sx, sy = vision.fit(Image.new("RGB", wh))
        w, h = img.size
        assert w % 28 == 0 and h % 28 == 0
        assert vision.MIN_TOKENS <= (w // 28) * (h // 28) <= vision.MAX_TOKENS, (wh, img.size)
        assert abs(sx * w - wh[0]) < 1 and abs(sy * h - wh[1]) < 1
