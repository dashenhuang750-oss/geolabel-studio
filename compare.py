"""同一图块的两份已完成标注，只计算一致性，不代表模型精度。"""
import numpy as np


def _count(mask):
    # NumPy 版本间返回值可能是 np.int64；API 只返回标准 JSON 数值。
    return int(np.count_nonzero(mask))


def _boundaries(labels, common):
    """四邻域中两端均有效且异类的像元对，两端分别是本类内侧边界。"""
    edge = np.zeros_like(common)
    for axis in (0, 1):
        codes = np.swapaxes(labels, 0, axis)
        valid = np.swapaxes(common, 0, axis)
        sides = np.swapaxes(edge, 0, axis)
        different = valid[1:] & valid[:-1] & (codes[1:] != codes[:-1])
        sides[1:] |= different
        sides[:-1] |= different
    return edge


def _hits(edge, other):
    """edge 上距另一份同类边界欧氏距离不超过两个像元的点数。"""
    padded = np.pad(other, 2)
    near = np.zeros_like(edge)
    h, w = edge.shape
    for dy in range(-2, 3):
        for dx in range(-2, 3):
            if dx * dx + dy * dy <= 4:
                y, x = dy + 2, dx + 2
                near |= padded[y:y + h, x:x + w]
    return _count(edge & near)


def _mean_defined(values):
    defined = [value for value in values if value is not None]
    return sum(defined) / len(defined) if defined else None


def compare_masks(a: np.ndarray, b: np.ndarray) -> dict:
    """输入须已对齐至同一地理网格。按六类输出 IoU、边界 F1 及有定义类别的宏平均。"""
    for name, mask in (("A", a), ("B", b)):
        if not (isinstance(mask, np.ndarray) and mask.ndim == 2 and mask.size and mask.dtype == np.uint8):
            raise ValueError(f"{name} 标签须为非空的二维 UInt8 数组")
        if np.any(mask == 254):
            raise ValueError(f"{name} 仍有未标像元（254），请完成标注再对比")
        if np.any((mask > 5) & (mask != 255)):
            raise ValueError(f"{name} 标签含非法类别，仅允许 0–5 和 255")
    if a.shape != b.shape:
        raise ValueError("两份标签的尺寸不一致，请使用同一图块")
    valid_a, valid_b = a != 255, b != 255
    common = valid_a & valid_b
    n = _count(common)
    if not n:
        raise ValueError("两份标签共同有效像元为零，请核查忽略区并重审")

    edges_a, edges_b = _boundaries(a, common), _boundaries(b, common)
    iou, boundary_f1 = [], []
    for code in range(6):
        ca, cb = (a == code) & common, (b == code) & common
        union = _count(ca | cb)
        iou.append(_count(ca & cb) / union if union else None)
        ea, eb = ca & edges_a, cb & edges_b
        na, nb = _count(ea), _count(eb)
        if not na or not nb:
            boundary_f1.append(0.0 if na or nb else None)
            continue
        ma, mb = _hits(ea, eb), _hits(eb, ea)
        boundary_f1.append(2 / (na / ma + nb / mb) if ma and mb else 0.0)

    return {
        "total": int(a.size), "common": n, "disagree": _count(common & (a != b)),
        "validity_disagree": _count(valid_a ^ valid_b),
        "ignored_a": _count(~valid_a), "ignored_b": _count(~valid_b),
        "miou": _mean_defined(iou), "bf1": _mean_defined(boundary_f1),
        "iou": iou, "boundary_f1": boundary_f1,
    }
