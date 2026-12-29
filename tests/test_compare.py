import json

import numpy as np
import pytest

from compare import compare_masks


def test_ignore_separate_from_semantic_disagreement():
    a = np.array([[0, 0, 1, 255, 255]], dtype="uint8")
    b = np.array([[1, 255, 1, 0, 255]], dtype="uint8")
    result = compare_masks(a, b)
    assert json.loads(json.dumps(result, allow_nan=False)) == {
        "total": 5, "common": 2, "disagree": 1, "validity_disagree": 2,
        "ignored_a": 2, "ignored_b": 2, "miou": .25, "bf1": None,
        "iou": [0.0, .5, None, None, None, None], "boundary_f1": [None] * 6,
    }


def test_constant_water_is_not_background_or_boundary():
    a = np.zeros((1, 1), dtype="uint8")
    result = compare_masks(a, a.copy())
    assert result["iou"] == [1., None, None, None, None, None]
    assert result["miou"] == 1 and result["bf1"] is None


@pytest.mark.parametrize(("offset", "expected"), [(0, 1.), (2, 1.), (3, 0.)])
def test_two_pixel_tolerance(offset, expected):
    a, b = np.zeros((2, 5, 10), dtype="uint8")
    a[:, 4:] = 1
    b[:, 4 + offset:] = 1
    result = compare_masks(a, b)
    assert result["disagree"] == 5 * offset
    assert result["boundary_f1"] == [expected, expected, None, None, None, None]
    assert result["bf1"] == expected
    assert result["miou"] == pytest.approx((4 / (4 + offset) + (6 - offset) / 6) / 2)


@pytest.mark.parametrize(("dx", "dy", "expected"), [(1, 1, 1.), (1, 2, 0.)])
def test_euclidean_not_square_or_manhattan(dx, dy, expected):
    a, b = np.zeros((2, 10, 10), dtype="uint8")
    a[3, 3] = 5
    b[3 + dy, 3 + dx] = 5
    assert compare_masks(a, b)["boundary_f1"][5] == expected


def test_one_sided_boundary_and_bidirectional_hits():
    a, b = np.zeros((2, 13, 13), dtype="uint8")
    a[3, 3] = 2
    a[9, 9] = 2
    assert compare_masks(a, b)["boundary_f1"] == [0., None, 0., None, None, None]
    b[3, 3] = 2
    result = compare_masks(a, b)
    assert result["boundary_f1"][2] == pytest.approx(2 / 3)
    assert result == compare_masks(b, a)


@pytest.mark.parametrize(("bad", "message"), [
    (np.array([[254]], dtype="uint8"), "未标"),
    (np.array([[6]], dtype="uint8"), "非法"),
    (np.array([[255]], dtype="uint8"), "共同有效"),
    (np.zeros((2, 1), dtype="uint8"), "尺寸"),
    (np.zeros((1, 1), dtype="int32"), "UInt8"),
    (np.zeros((1, 1, 1), dtype="uint8"), "二维"),
    (np.zeros((1, 0), dtype="uint8"), "非空"),
])
def test_reject_bad_input(bad, message):
    good = np.zeros((1, 1), dtype="uint8")
    with pytest.raises(ValueError, match=message):
        compare_masks(good, bad)
    with pytest.raises(ValueError, match=message):
        compare_masks(bad, good)
