"""Local, deterministic region prompts. Region IDs are not class codes or model output."""
from io import BytesIO
from math import sqrt

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage as ndi
from skimage.measure import label
from skimage.segmentation import slic

MAX_REGIONS = 128
_ATLAS_SIDE = 1152
_NODATA = (24, 28, 35)


def _spatial_bins(valid, target):
    """Bounded, deterministic fallback for thin rasters or highly fragmented validity masks."""
    h, w = valid.shape
    cols = min(w, target, max(1, round(sqrt(target * w / h))))
    rows = max(1, min(h, target // cols))
    grid = (np.arange(h)[:, None] * rows // h) * cols + np.arange(w) * cols // w
    groups = np.zeros(valid.shape, dtype=np.uint16)
    # Empty cells have no prompt. A cell can contain several isolated valid pixels.
    groups[valid] = np.unique(grid[valid], return_inverse=True)[1] + 1
    return groups


def _partition(rgb, valid, target):
    # A sparse footprint can occupy a tiny fraction of a large chip. Work only on
    # its bounding rectangle; IDs are always written back on the *original* grid.
    clip = ndi.find_objects(valid.view(np.uint8), max_label=1)[0]
    mask = np.ascontiguousarray(valid[clip])
    h, w = mask.shape
    count = int(mask.sum())
    target = min(target, max(1, count // 36))
    if min(h, w) < 6:
        target = min(target, 20)
    if target == 1 or min(h, w) < 6 or count < mask.size * .15:
        parts = _spatial_bins(mask, target)
    else:
        # The displayed channels can be false colour. Do not assume sRGB or
        # convert to CIELAB. The Boolean mask excludes nodata from clustering.
        image = rgb[clip].astype(np.float32)
        sigma = min(1.0, sqrt(count / target) / 40)  # limit smoothing on small chips
        parts = slic(image, n_segments=target, compactness=.16, sigma=sigma,
                     min_size_factor=.25, convert2lab=False, start_label=1,
                     enforce_connectivity=True, mask=None if mask.all() else mask)
        parts[~mask] = 0
        # Masked SLIC can leave an isolated island unassigned. Split disconnected
        # pieces, so no ID silently spans a lake and an island in a normal tile.
        parts[mask & (parts <= 0)] = int(parts.max()) + 1
        parts = label(parts, connectivity=1, background=0)
        if parts.max() > MAX_REGIONS:
            parts = _spatial_bins(mask, target)
    result = np.zeros(valid.shape, dtype=np.uint16)
    result[clip] = parts
    return result


def _anchors(ids):
    """Use the centre of a largest interior disk, including for concave components."""
    for region_id, window in enumerate(ndi.find_objects(ids), 1):
        patch = np.pad(ids[window] == region_id, 1)
        distance = ndi.distance_transform_edt(patch)[1:-1, 1:-1]
        # Centre the text on a flat maximum instead of choosing a corner of a strip.
        y, x = np.nonzero(distance == distance.max())
        i = np.argmin((x - x.mean())**2 + (y - y.mean())**2)
        yield region_id, int(x[i] + window[1].start), int(y[i] + window[0].start)


def _draw_atlas(rgb, ids):
    h, w = ids.shape
    ratio = _ATLAS_SIDE / max(h, w)
    size = (max(1, round(w * ratio)), max(1, round(h * ratio)))
    image = Image.fromarray(rgb).resize(size, Image.Resampling.BILINEAR)
    labels = np.asarray(Image.fromarray(ids).resize(size, Image.Resampling.NEAREST))
    # A one-pixel bright contour with a soft dark outline stays visible over
    # both bright rooftops and dark water; it never enters the pixel-ID map.
    edges = np.zeros(labels.shape, dtype=bool)
    edges[:, 1:] |= labels[:, 1:] != labels[:, :-1]
    edges[1:, :] |= labels[1:, :] != labels[:-1, :]
    array = np.array(image)
    array[labels == 0] = _NODATA
    array[ndi.binary_dilation(edges)] //= 2
    array[edges] = (255, 228, 86)
    pad_x, pad_y = max(0, (64-size[0]+1)//2), max(0, (42-size[1]+1)//2)
    board = Image.new("RGB", (size[0]+2*pad_x, size[1]+2*pad_y), _NODATA)
    board.paste(Image.fromarray(array), (pad_x, pad_y))
    draw = ImageDraw.Draw(board)
    font = ImageFont.load_default(size=19)
    occupied = np.zeros((board.height, board.width), dtype=bool)

    for region_id, x, y in _anchors(ids):
        ax = pad_x + int((x + .5) * size[0] / w)
        ay = pad_y + int((y + .5) * size[1] / h)
        text = str(region_id)
        left, top, right, bottom = font.getbbox(text)
        rx, ry = (right - left + 1)//2 + 4, (bottom - top + 1)//2 + 4
        # Usually the anchor itself is ideal. For tiny edge regions, move the
        # number to a nearby free slot and attach a leader to its true pixel.
        for distance in range(0, max(board.size) + 30, 28):
            for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0), (-1, -1), (1, -1), (-1, 1), (1, 1)):
                cx = max(rx + 1, min(board.width - rx - 2, ax + dx * distance))
                cy = max(ry + 1, min(board.height - ry - 2, ay + dy * distance))
                rect = (cx-rx, cy-ry, cx+rx, cy+ry)
                if not occupied[cy-ry:cy+ry+1, cx-rx:cx+rx+1].any():
                    break
            else:
                continue
            break
        occupied[max(0, cy-ry-3):cy+ry+4, max(0, cx-rx-3):cx+rx+4] = True
        if distance or abs(cx-ax) > rx or abs(cy-ay) > ry:
            draw.line((ax, ay, cx, cy), fill="#142030", width=3)
            draw.line((ax, ay, cx, cy), fill="#fff8c5", width=1)
            draw.ellipse((ax-2, ay-2, ax+2, ay+2), fill="#fff8c5")
        draw.rounded_rectangle(rect, radius=5, fill="#101922", outline="#f8f8eb")
        draw.text((cx-(left+right)//2, cy-(top+bottom)//2), text, fill="white", font=font)
    output = BytesIO()
    board.save(output, "PNG", compress_level=3)
    return output.getvalue()


def segment(rgb: np.ndarray, valid: np.ndarray, target: int = 64) -> tuple[np.ndarray, bytes]:
    """Return uint16 original-grid IDs (1..N; invalid=0) and a separate numbered PNG."""
    if (not isinstance(rgb, np.ndarray) or rgb.ndim != 3 or rgb.shape[2] != 3
            or rgb.dtype != np.uint8 or not all(1 <= n <= 2048 for n in rgb.shape[:2])):
        raise ValueError("分区需要长宽均在 1–2048 像素内的三通道 UInt8 显示影像。")
    if (not isinstance(valid, np.ndarray) or valid.shape != rgb.shape[:2] or valid.dtype != np.bool_):
        raise ValueError("分区有效掩膜必须为同网格的布尔数组。")
    if not valid.any():
        raise ValueError("该图块没有有效像元。")
    if not isinstance(target, (int, np.integer)) or target not in (36, 64, 100):
        raise ValueError("分区目标仅支持 36、64 或 100。")
    visible = rgb.copy()
    visible[~valid] = _NODATA
    ids = _partition(visible, valid, int(target))
    return ids, _draw_atlas(visible, ids)
