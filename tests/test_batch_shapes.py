"""由合成原景和实际单块导出器验证流式整批 Shapefile 汇总。"""
from tempfile import TemporaryDirectory
from pathlib import Path

import fiona
import numpy as np
import pytest
import rasterio
from rasterio.features import rasterize
from rasterio.transform import from_origin

import batch_shapes
from batch_shapes import BatchShapes
from exporter import export_bundle


def chip(root, tile, x=0, width=5, *, crs=32649, empty=False, points=False):
    grid = (from_origin(380000.125 + x * 2.5, 3800000.25, 2.5, 3.5) if crs == 32649
            else from_origin(108.2 + x * .0001, 34.7, .0001, .0001))
    source = root / (tile + ".tif")
    out = root / tile
    out.mkdir()
    labels = np.full((4, width), 254 if empty else 0, np.uint8)
    reasons = np.zeros_like(labels)
    if not empty:
        labels[1, 1] = 3
        reasons[1, 1] = 7
        labels[2, 1] = 254
    with rasterio.open(source, "w", driver="GTiff", crs=f"EPSG:{crs}", transform=grid,
                       count=1, width=width, height=4, dtype="uint8") as dst:
        dst.write(np.full_like(labels, 25), 1)
    state = dict(annotator="甲", version="第一版" if points else "v1")
    if points:
        state.update(prompts=[dict(x=1, y=1, object_id="目标甲", prompt="neg", note="排除桥面")],
                     issues=[dict(x=1, y=2, issue_id="疑问", question="阴影与水？" * 50, resolved=False)])
    export_bundle(source, out, tile, state, labels, reasons, np.ones_like(labels, dtype=bool),
                  training=False, provenance={}, shapefile=True)
    return out / "shapefile", labels, grid


def test_adjacent_ragged_tiles_keep_boundaries_and_center_points(tmp_path):
    dest = tmp_path / "批次"
    with BatchShapes(dest) as merged:
        # 关闭每个图块后立刻回收单块目录，模拟批次逐块打包过程。
        with TemporaryDirectory(dir=tmp_path) as folder:
            left, a, grid = chip(Path(folder), "A")
            merged.add(left)
        right, b, _ = chip(tmp_path, "右侧裁边块", x=5, width=3, points=True)
        merged.add(right)
        assert not dest.exists()
    assert merged.counts == {"cover": 4, "prompts": 1, "issues": 1}
    assert {p.name for p in dest.iterdir()} == {
        name + ext for name in ("cover", "prompts", "issues")
        for ext in (".shp", ".shx", ".dbf", ".prj", ".cpg")}
    for path in dest.glob("*.shp"):
        assert path.with_suffix(".cpg").read_text("ascii").strip() == "UTF-8"
        with fiona.open(path) as src:
            assert src.crs.to_epsg() == 32649
    with fiona.open(dest / "cover.shp") as faces:
        water = [f.properties for f in faces if f.properties["class_id"] == 0]
        assert [f["tile_id"] for f in water] == ["A", "右侧裁边块"]
        assert [f["version"] for f in water] == ["v1", "第一版"]
        assert all(f["class_name"] == "水体" and f["gpkg_fid"] for f in water)
        raster = rasterize(((f.geometry, f.properties["class_id"]) for f in faces),
                           out_shape=(4, 8), transform=grid, fill=254, dtype="uint8")
        np.testing.assert_array_equal(raster, np.hstack([a, b]))
    with fiona.open(dest / "prompts.shp") as pts:
        pt, = pts
        assert pt.properties["note"] == "排除桥面"
        assert pt.geometry.coordinates == grid @ (6.5, 1.5)
    with fiona.open(dest / "issues.shp") as issues:
        issue, = issues
        assert issue.properties["truncated"] == 1
        assert issue.properties["question"].endswith("…")
        assert issue.geometry.coordinates == grid @ (6.5, 2.5)


def test_empty_layers_keep_geographic_projection(tmp_path):
    src, _, _ = chip(tmp_path, "练习", crs=4326, empty=True)
    dest = tmp_path / "汇总"
    dest.mkdir()
    with BatchShapes(dest) as merged:
        merged.add(src)
    for layer in ("cover", "prompts", "issues"):
        with fiona.open(dest / f"{layer}.shp") as rows:
            assert len(rows) == 0 and rows.crs.to_epsg() == 4326
            assert "tile_id" in rows.schema["properties"]


@pytest.mark.parametrize(("cause", "message"), [
    ("crs", "坐标系"), ("sidecar", "配套文件"), ("limit", "2 GB"), ("lost", "回读不一致")])
def test_failed_batch_cannot_publish_files(tmp_path, cause, message, monkeypatch):
    left, _, _ = chip(tmp_path, "左")
    right, _, _ = chip(tmp_path, "右", x=5, crs=4326 if cause == "crs" else 32649)
    dest = tmp_path / "汇总"
    with pytest.raises(ValueError, match=message):
        with BatchShapes(dest) as merged:
            merged.add(left)
            if cause == "sidecar":
                (right / "issues.prj").rename(right / "hidden.prj")
            if cause == "limit":
                # 单块都可过，只有汇总后的几何文件超过模拟的上限。
                monkeypatch.setattr(batch_shapes, "_LIMIT",
                                    max(p.stat().st_size for p in right.iterdir()))
            if cause == "lost":
                # 模拟驱动未报错但漏写一条记录。
                write = fiona.Collection.writerecords
                def omit_first(dst, rows):
                    rows = iter(rows)
                    next(rows, None)
                    return write(dst, rows)
                monkeypatch.setattr(fiona.Collection, "writerecords", omit_first)
            merged.add(right)
    assert not dest.exists()


def test_existing_output_is_not_overwritten(tmp_path):
    old = tmp_path / "cover.shp"
    old.write_bytes(b"existing")
    with pytest.raises(ValueError, match="已有成果"):
        with BatchShapes(tmp_path):
            pytest.fail("nonempty directory should be rejected on entry")
    assert old.read_bytes() == b"existing"
