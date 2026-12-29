"""用真实导出器生成临时样本，独立训练读回，避免仅验证手写清单。"""
import json

import numpy as np
from PIL import Image
import pytest
import rasterio
from rasterio.transform import from_origin

from exporter import export_bundle
from training_reader import inspect_bundle, load_tile


def _bundle(tmp_path, *, bands=4, practice=False, draft=False):
    source, out = tmp_path / "src.tif", tmp_path / "样本"
    out.mkdir()
    h, w = 13, 19
    data = np.arange(1, bands * h * w + 1, dtype="uint16").reshape(bands, h, w)
    data[:, 0, 0] = 0
    with rasterio.open(source, "w", driver="GTiff", width=w, height=h, count=bands,
                       dtype=data.dtype, crs="EPSG:32649", nodata=0,
                       transform=from_origin(333000, 3735000, 1.25, 1.25)) as ds:
        ds.write(data)
    labels = np.zeros((h, w), dtype="uint8")
    labels[:, 7:] = 3
    labels[0, 0] = 255
    if draft:
        labels[-1] = 254
    reasons = np.zeros_like(labels)
    reasons[0, 0] = 3
    state = dict(annotator="A", version="v0.1", issues=[], prompts=[])
    export_bundle(source, out, "T01", state, labels, reasons, data[0] != 0,
                  training=not draft, provenance=dict(practice=practice, source_name="src.tif"))
    return out, data, labels


@pytest.mark.parametrize("bands", [1, 4])
def test_read_native_grid_and_dtype(tmp_path, bands):
    out, data, labels = _bundle(tmp_path, bands=bands)
    x, y, meta = load_tile(out)
    assert x.dtype == np.uint16 and np.array_equal(x, data)
    assert y.dtype == np.int64 and np.array_equal(y, labels)
    assert meta["tile_id"] == "T01" and meta["ignored_value"] == 255
    report = inspect_bundle(out)
    assert report["valid_pixels"] == y.size - 1
    assert report["pixels"]["0"] == 13 * 7 - 1  # 水体不是背景


@pytest.mark.parametrize("draft", [False, True])
def test_inspect_only(tmp_path, draft):
    out, _, _ = _bundle(tmp_path, practice=not draft, draft=draft)
    with pytest.raises(ValueError, match="草稿" if draft else "练习片"):
        load_tile(out)
    report = inspect_bundle(out)
    assert ("valid_pixels" in report) == (not draft)
    assert report["mode"] == ("draft" if draft else "training")


@pytest.mark.parametrize(("kind", "message"), [
    ("image", "影像像素"), ("mask", "掩膜像素"), ("png", "PNG"), ("unknown", "254"),
    ("invalid", "无效区"), ("transform", "网格"), ("crs", "CRS"), ("dictionary", "字典"),
    ("statistics", "有效像元比例"),
])
def test_reject_corrupt_pair(tmp_path, kind, message):
    out, _, labels = _bundle(tmp_path)
    if kind == "png":
        Image.fromarray(np.zeros_like(labels)).save(out / "masks_png/T01.png")
    elif kind in ("dictionary", "statistics"):
        path = out / "manifest.json"
        meta = json.loads(path.read_text(encoding="utf-8"))
        if kind == "dictionary":
            meta["classes"]["0"] = "背景"
        else:
            meta["valid_fraction"] = 1.0
        path.write_text(json.dumps(meta), encoding="utf-8")
    else:
        path = out / ("images" if kind == "image" else "masks") / "T01.tif"
        with rasterio.open(path, "r+") as ds:
            if kind == "transform":
                ds.transform = from_origin(333001, 3735000, 1.25, 1.25)
            elif kind == "crs":
                ds.crs = "EPSG:32648"
            else:
                arr = ds.read(1)
                if kind == "invalid":
                    arr[0, 0] = 1
                else:
                    arr[2, 2] = 254 if kind == "unknown" else 1
                ds.write(arr, 1)
    with pytest.raises(ValueError, match=message):
        load_tile(out)
