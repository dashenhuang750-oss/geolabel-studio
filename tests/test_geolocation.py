"""Offline coordinate lookup on synthetic projected and geographic rasters."""
from contextlib import contextmanager
import json

import numpy as np
import pytest
import rasterio
from rasterio.io import MemoryFile
from rasterio.transform import from_origin
from rasterio.warp import transform
from rasterio.windows import Window

import geolocation as geo


UTM = from_origin(499993.75, 10.5, 2.5, 3.0)
DEGREES = from_origin(108.9991, 34.99123, 0.000013, 0.000027)


@contextmanager
def _image(crs="EPSG:32649", affine=UTM):
    values = np.ones((2, 7, 11), dtype="uint8")
    values[0, 1, 3] = 0
    values[1, 3, 2] = 0
    with MemoryFile() as mem:
        with mem.open(driver="GTiff", width=11, height=7, count=2, dtype="uint8",
                      nodata=0, crs=crs, transform=affine) as dst:
            dst.write(values)
        with mem.open() as src:
            yield src


def test_utm_central_meridian_and_first_band_nodata():
    with _image() as src:
        center = geo.locate(src, "pixel", 2, 3)
        assert center == dict(col=2, row=3, x=500000, y=0, lon=pytest.approx(111),
                              lat=pytest.approx(0), crs="EPSG:32649", valid=True)
        assert geo.locate(src, "wgs84", 111, 0) == center
        assert geo.locate(src, "native", 500001.24, -1.49) == center
        assert geo.locate(src, "pixel", 3, 1)["valid"] is False
        assert center["valid"] is True
        json.dumps(center, allow_nan=False)


@pytest.mark.parametrize(("crs", "affine"), [
    ("EPSG:4326", DEGREES),
    ("EPSG:32649", from_origin(319332.88, 3800462.91, 3.0, 1.25)),
])
def test_round_trip_pixel_center_and_half_open_edges(crs, affine):
    with _image(crs, affine) as src:
        for col, row in [(0, 0), (1, 3), (3, 1), (10, 6)]:
            center = geo.locate(src, "pixel", col, row)
            assert (center["x"], center["y"]) == pytest.approx(src.xy(row, col), abs=1e-10)
            assert geo.locate(src, "native", center["x"], center["y"]) == center
            assert geo.locate(src, "wgs84", center["lon"], center["lat"]) == center
            if crs == "EPSG:4326":
                assert center["lon"] == center["x"] and center["lat"] == center["y"]
            # Upper-left corner belongs to the cell on its right and below.
            left, top = affine @ (col, row)
            lons, lats = transform(src.crs, "EPSG:4326", [left], [top])
            assert geo.locate(src, "native", left, top) == center
            assert geo.locate(src, "wgs84", lons[0], lats[0]) == center
        for col, row in [(-0.00001, 1), (1, -0.00001), (11, 5), (2, 7)]:
            x, y = affine @ (col, row)
            with pytest.raises(ValueError, match="超出影像范围"):
                geo.locate(src, "native", x, y)
            lons, lats = transform(src.crs, "EPSG:4326", [x], [y])
            with pytest.raises(ValueError, match="超出影像范围"):
                geo.locate(src, "wgs84", lons[0], lats[0])


def test_chip_and_whole_scene_use_same_geographic_position():
    with _image() as scene, _image(affine=scene.window_transform(Window(4, 2, 7, 5))) as chip:
        info = geo.locate(scene, "pixel", 7, 5)
        hit = geo.locate(chip, "wgs84", info["lon"], info["lat"])
        assert hit == {**info, "col": 3, "row": 3}


@pytest.mark.parametrize(("mode", "x", "y", "error"), [
    ("latlon", 1, 1, "坐标类型"),
    ("native", None, 1, "数值"), ("native", True, 1, "数值"),
    ("pixel", "1", 0, "数值"), ("pixel", 1.3, 1, "整数"),
    ("pixel", 11, 0, "超出"), ("pixel", -1, 0, "超出"),
    ("pixel", 2, 7, "超出"), ("pixel", 2, -1, "超出"),
    ("native", float("inf"), 0, "有限"), ("native", 1, float("nan"), "有限"),
    ("wgs84", 10**400, 0, "过大"), ("wgs84", 34.3, 109, "经纬顺序"),
    ("wgs84", -181, 2, "经度"), ("wgs84", 109, -91, "纬度"),
])
def test_invalid_input(mode, x, y, error):
    with _image() as src, pytest.raises(ValueError, match=error):
        geo.locate(src, mode, x, y)


def test_missing_crs_and_rotation():
    with _image(crs=None) as src, pytest.raises(ValueError, match="缺少内嵌坐标系"):
        geo.locate(src, "pixel", 0, 0)
    rotated = UTM @ rasterio.Affine.rotation(30)
    with _image(affine=rotated) as src, pytest.raises(ValueError, match="北向上"):
        geo.locate(src, "pixel", 0, 0)


def test_failed_projection_never_fabricates_a_coordinate(monkeypatch):
    def broken(*args):
        raise RuntimeError("Synthetic PROJ failure")

    with _image() as src:
        monkeypatch.setattr(geo, "transform", broken)
        with pytest.raises(ValueError, match="坐标转换失败"):
            geo.locate(src, "pixel", 0, 0)
        monkeypatch.setattr(geo, "transform", lambda *args: ([float("inf")], [99]))
        with pytest.raises(ValueError, match="坐标转换失败"):
            geo.locate(src, "wgs84", 111, 0)
