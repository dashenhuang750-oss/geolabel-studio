"""导出契约、草稿隔离、点中心和矢栅互操作。所有标注均为合成测试图形。"""
import csv
import json

import fiona
import numpy as np
import pytest
import rasterio
from PIL import Image
from rasterio.features import rasterize
from rasterio.transform import from_origin
from shapely.geometry import shape
from shapely.ops import unary_union

from exporter import export_bundle, validate_arrays


@pytest.fixture()
def case(tmp_path):
    src, out = tmp_path / "原影像.tif", tmp_path / "成果"
    out.mkdir()
    grid = from_origin(330000.125, 3800000.75, 2.3, 2.8)
    labels = np.zeros((11, 15), dtype="uint8")
    reasons = np.zeros_like(labels)
    valid = np.ones(labels.shape, dtype=bool)
    valid[0, 0] = False
    with rasterio.open(src, "w", driver="GTiff", count=4, dtype="uint16", nodata=0,
                       transform=grid, crs="EPSG:32649", width=15, height=11) as ds:
        ds.write(np.stack([valid * n for n in (101, 102, 103, 4095)]).astype("uint16"))
        ds.set_band_description(4, "保留波段")
    labels[0, 0], reasons[0, 0] = 255, 3
    state = {"annotator": "甲", "version": "v01", "history": [{"model": "test", "pixels": 12}],
             "prompts": [{"x": 2, "y": 3, "object_id": "A", "prompt": "pos"},
                         {"x": 3, "y": 3, "object_id": "A", "prompt": "neg", "note": "排除邻物"}],
             "issues": [{"x": 4, "y": 3, "issue_id": "Q1", "question": "桥面？", "resolved": True}]}
    return dict(source=src, output=out, tile_id="测试_01", state=state, labels=labels, reasons=reasons,
                valid=valid, training=True, provenance={"practice": False, "source_name": src.name})


def test_grid_polygons_and_center_points(case):
    labels, reasons, out = case["labels"], case["reasons"], case["output"]
    labels[2:8, 2:8] = 3
    labels[4:6, 4:6] = 0  # 孔洞与角接触
    labels[6, 6] = 0
    reasons[2, 2:6] = [5, 6, 7, 8]
    labels[9, :4] = 255
    reasons[9, :4] = [1, 2, 3, 4]
    labels[10, :6] = np.arange(6)
    reasons[10, :6] = 1
    meta = export_bundle(**case)
    assert meta == json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert meta["training_eligible"] and meta["ai_history"] == case["state"]["history"]
    assert (out / meta["image"]).read_bytes() == case["source"].read_bytes()
    with rasterio.open(out / meta["image"]) as image, rasterio.open(out / meta["mask"]) as mask:
        assert image.descriptions[3] == "保留波段" and image.count == 4
        assert image.crs == mask.crs and image.transform == mask.transform
        assert mask.nodata == 255 and mask.dtypes == ("uint8",)
        assert np.array_equal(mask.read(1), labels)
        grid = image.transform
    with Image.open(out / meta["mask_png"]) as image:
        assert image.mode == "L" and np.array_equal(np.asarray(image), labels)
    package = out / "labels.gpkg"
    assert set(fiona.listlayers(package)) == {"cover", "prompts", "issues"}
    with fiona.open(package, layer="cover") as faces:
        assert faces.crs.to_epsg() == 32649
        rows = list(faces)
        assert len(rows) == meta["cover_count"]
        assert {f.properties["subtype"] for f in rows} == {None, "roof", "road", "bridge", "paving"}
        assert {f.properties["reason"] for f in rows} == {"shadow", "cloud", "nodata", "uncertain", "ok"}
        polygons = [shape(f.geometry) for f in rows]
        assert all(p.is_valid for p in polygons)
        area = labels.size * abs(grid.a * grid.e)
        assert sum(p.area for p in polygons) == pytest.approx(area)
        assert unary_union(polygons).area == pytest.approx(area)
        burned = rasterize([(f.geometry, f.properties["class_id"]) for f in rows],
                           out_shape=labels.shape, transform=grid, fill=254, dtype="uint8")
        assert np.array_equal(burned, labels)
    with fiona.open(package, layer="prompts") as prompts:
        rows = list(prompts)
        assert [p.properties["prompt"] for p in rows] == ["pos", "neg"]
        assert rows[0].geometry.coordinates == pytest.approx((grid.c + 2.5 * grid.a, grid.f + 3.5 * grid.e))
        assert rows[1].properties["note"] == "排除邻物"
    with fiona.open(package, layer="issues") as issues:
        issue, = issues
        assert issue.properties["resolved"] == 1 and issue.properties["question"] == "桥面？"
    with (out / "quality.csv").open(encoding="utf-8-sig", newline="") as file:
        stats = list(csv.DictReader(file))
    assert sum(int(row["像元数"]) for row in stats) == labels.size
    assert sum(float(row["平面面积_m2"]) for row in stats) == pytest.approx(area)


@pytest.mark.parametrize("empty", [False, True])
def test_draft_omits_unlabeled_pixels_and_has_no_training_files(case, empty):
    case["training"] = False
    case["state"]["issues"][0]["resolved"] = False
    case["labels"][case["valid"]] = 254
    if empty:
        # 全有效的新影像允许仅保存提示点、尚未有任何面。
        with rasterio.open(case["source"], "r+") as ds:
            ds.write_mask(np.full(ds.shape, 255, dtype="uint8"))
        case["valid"][:] = True
        case["labels"][:] = 254
        case["reasons"][:] = 0
    result = export_bundle(**case)
    assert result["mode"] == "draft" and not result["training_eligible"]
    assert result["unlabeled_pixels"] == int(case["valid"].sum())
    assert {p.name for p in case["output"].iterdir()} == {"labels.gpkg", "manifest.json"}
    with fiona.open(case["output"] / "labels.gpkg", layer="cover") as faces:
        assert len(faces) == (0 if empty else 1)
        assert all(f.properties["class_id"] != 254 for f in faces)


@pytest.mark.parametrize(("label", "reason"), [(254, 1), (6, 0), (255, 0), (0, 2), (1, 5), (3, 9)])
def test_invalid_reason_pairs(case, label, reason):
    case["labels"][1, 1], case["reasons"][1, 1] = label, reason
    with pytest.raises(ValueError, match="类别/原因"):
        validate_arrays(case["labels"], case["reasons"], case["valid"])


@pytest.mark.parametrize(("kind", "message"), [
    ("pending", "未标"), ("ignored", "整幅"), ("invalid_source", "无效区"),
    ("mismatch", "有效区"), ("unresolved", "尚未解决"), ("bad_point", "整数"),
    ("bad_tile", "图块编号"), ("reserved", "图块编号"), ("duplicate", "重复"),
    ("dtype", "UInt8"), ("shape", "尺寸"), ("blank", "标注人"),
])
def test_reject_invalid_before_writing(case, kind, message):
    if kind == "pending":
        case["labels"][1, 1] = 254
    elif kind == "ignored":
        case["labels"][:] = 255
        case["reasons"][:] = 3
    elif kind == "invalid_source":
        case["labels"][0, 0], case["reasons"][0, 0] = 1, 0
    elif kind == "mismatch":
        case["valid"][0, 0] = True
    elif kind == "unresolved":
        case["state"]["issues"][0]["resolved"] = False
    elif kind == "bad_point":
        case["state"]["prompts"][0]["x"] = 15
    elif kind in ("bad_tile", "reserved"):
        case["tile_id"] = "../越界" if kind == "bad_tile" else "COM1"
    elif kind == "duplicate":
        case["state"]["issues"] *= 2
    elif kind == "dtype":
        case["labels"] = case["labels"].astype("uint16")
    elif kind == "shape":
        case["valid"] = case["valid"][:-1]
    else:
        case["state"]["annotator"] = " "
    with pytest.raises(ValueError, match=message):
        export_bundle(**case)
    assert not any(case["output"].iterdir())


def test_practice_and_no_overwrite(case):
    case["provenance"]["practice"] = True
    result = export_bundle(**case)
    assert result["practice"] and not result["training_eligible"]
    assert "教学" in result["review_status"]
    before = (case["output"] / "manifest.json").read_bytes()
    with pytest.raises(ValueError, match="不会覆盖"):
        export_bundle(**case)
    assert (case["output"] / "manifest.json").read_bytes() == before
