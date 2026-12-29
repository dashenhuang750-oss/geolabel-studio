"""真实驱动写入及读回合成像素，核对地理坐标、DBF 字段和草稿隔离。"""
import json

import fiona
import numpy as np
import pytest
import rasterio
from rasterio.features import rasterize
from rasterio.transform import from_origin
from shapely.geometry import shape

from exporter import CLASSES, export_bundle
from training_reader import load_tile


def _case(tmp_path, epsg=32649):
    source, output = tmp_path / "原始图块.tif", tmp_path / "交付"
    output.mkdir()
    tr = (from_origin(111.0, 20.0, 0.000031, 0.000026) if epsg in (4326, 4490)
          else from_origin(500000.125, 2200000.75, 2.25, 2.8))
    labels = np.zeros((9, 13), dtype="uint8")
    with rasterio.open(source, "w", driver="GTiff", width=13, height=9, count=1,
                       dtype="uint16", crs=f"EPSG:{epsg}", transform=tr) as dst:
        dst.write(np.ones_like(labels, dtype="uint16"), 1)
    state = dict(annotator="判读员甲", version="v02",
                 prompts=[dict(object_id="水面甲", x=1, y=2, prompt="pos", note="左侧水面"),
                          dict(object_id="水面甲", x=3, y=3, prompt="neg", note="扣除小岛")],
                 issues=[dict(issue_id="疑点一", x=12, y=8, question="岸线？", resolved=True)])
    return dict(source=source, output=output, tile_id="合成_r001_c002", state=state,
                labels=labels, reasons=np.zeros_like(labels), valid=np.ones_like(labels, dtype=bool),
                training=True, provenance={"practice": False}, shapefile=True)


def _check_components(folder, report, epsg):
    shp = report["shapefile"]
    assert shp["encoding"] == "UTF-8"
    assert shp["layers"] == {layer: f"shapefile/{layer}.shp" for layer in ("cover", "prompts", "issues")}
    for name, rel in shp["layers"].items():
        path = folder / rel
        for ext in (".shp", ".shx", ".dbf", ".cpg", ".prj"):
            assert path.with_suffix(ext).stat().st_size > 0
        assert path.with_suffix(".cpg").read_text("ascii").strip() == "UTF-8"
        with fiona.open(path) as layer:
            assert layer.driver == "ESRI Shapefile"
            assert layer.schema["geometry"] == ("Polygon" if name == "cover" else "Point")
            assert all(k.isascii() and len(k) <= 10 for k in layer.schema["properties"])
            assert rasterio.crs.CRS.from_wkt(layer.crs_wkt) == rasterio.crs.CRS.from_epsg(epsg)


@pytest.mark.parametrize("epsg", [32649, 4326, 4490, 4547])
def test_pixel_grid_holes_and_point_centers(tmp_path, epsg):
    case = _case(tmp_path, epsg)
    y, r, out = case["labels"], case["reasons"], case["output"]
    y[1:8, 2:9] = 3
    y[3:5, 4:6] = 0
    y[5, 6] = 0
    r[1, 2:6] = [5, 6, 7, 8]
    y[7, 0], r[7, 0] = 255, 2
    y[8, :6], r[8, :6] = np.arange(6), 1
    report = export_bundle(**case)
    assert report == json.loads((out / "manifest.json").read_text("utf-8"))
    assert report["shapefile"]["truncated_fields"] == 0
    _check_components(out, report, epsg)
    with rasterio.open(case["source"]) as src:
        tr = src.transform
    with fiona.open(out / "shapefile/cover.shp") as shp:
        rows = list(shp)
    assert len(rows) == report["cover_count"]
    assert {p.properties["class_id"]: p.properties["class_name"] for p in rows} == CLASSES
    assert all(p.properties["annotator"] == "判读员甲" and p.properties["tile_id"] == case["tile_id"]
               and p.properties["version"] == "v02" for p in rows)
    assert {p.properties["subtype"] for p in rows} == {None, "roof", "bridge", "road", "paving"}
    assert {p.properties["reason"] for p in rows} == {"cloud", "ok", "shadow"}
    assert all(shape(p.geometry).is_valid for p in rows)
    burned = rasterize(((p.geometry, p.properties["class_id"]) for p in rows), out_shape=y.shape,
                       transform=tr, fill=254, dtype="uint8")
    np.testing.assert_array_equal(burned, y)
    np.testing.assert_array_equal(load_tile(out)[1], y)
    for layer in ("prompts", "issues"):
        with fiona.open(out / f"shapefile/{layer}.shp") as points:
            for p, src_point in zip(points, case["state"][layer], strict=True):
                center = tr @ (src_point["x"] + .5, src_point["y"] + .5)
                assert p.geometry.coordinates == pytest.approx(center, rel=0, abs=1e-9)
                assert p.properties["truncated"] == 0
                for key, val in src_point.items():
                    if key not in ("x", "y"):
                        assert p.properties[key] == val


@pytest.mark.parametrize("partial", [False, True])
def test_empty_layers_and_excluded_draft_pixels(tmp_path, partial):
    case = _case(tmp_path)
    case["state"].update(prompts=[], issues=[])
    case["training"] = False
    case["labels"].fill(254)
    if partial:
        case["labels"][0, :2] = [0, 255]
        case["reasons"][0, 1] = 3
    report = export_bundle(**case)
    out = case["output"]
    assert report["mode"] == "draft" and not report["training_eligible"]
    assert not (out / "masks").exists()
    _check_components(out, report, 32649)
    for name, path in report["shapefile"]["layers"].items():
        with fiona.open(out / path) as layer:
            assert len(layer) == (2 if partial and name == "cover" else 0)
            assert all(f.properties["class_id"] != 254 for f in layer)


def test_utf8_dbf_preview_with_lossless_gpkg(tmp_path):
    case = _case(tmp_path)
    long_text = "核实岸线及草坪" * 50
    exact = "水" * 84 + "OK"
    case["state"]["prompts"][0]["note"] = exact
    case["state"]["issues"][0].update(question=long_text, note=long_text, resolved=False)
    case["training"] = False
    report = export_bundle(**case)
    assert report["shapefile"]["truncated_fields"] == 2
    out = case["output"]
    with fiona.open(out / "shapefile/prompts.shp") as points:
        assert points[0].properties["note"] == exact and points[0].properties["truncated"] == 0
    with fiona.open(out / "shapefile/issues.shp") as issues, fiona.open(out / "labels.gpkg", layer="issues") as gpkg:
        issue, = issues
        props = issue.properties
        assert props["truncated"] == 1 and props["resolved"] == 0
        for field in ("question", "note"):
            assert props[field].endswith("…") and len(props[field].encode("utf-8")) <= 254
            assert long_text.startswith(props[field][:-1])
            assert gpkg[props["gpkg_fid"]].properties[field] == long_text


def test_option_is_explicit_and_boolean(tmp_path):
    case = _case(tmp_path)
    with pytest.raises(ValueError, match="布尔"):
        export_bundle(**{**case, "shapefile": "false"})
    del case["shapefile"]
    assert "shapefile" not in export_bundle(**case)
    assert not (case["output"] / "shapefile").exists()
