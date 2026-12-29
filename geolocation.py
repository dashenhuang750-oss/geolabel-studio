"""Offline pixel/CRS/WGS84 lookup on the original grid of an open GeoTIFF."""
import math
from numbers import Integral, Real

import rasterio
from rasterio.warp import transform
from rasterio.windows import Window

from imagery import describe, require


WGS84 = "EPSG:4326"


def _reproject(source, target, x, y):
    # GDAL uses traditional GIS order here: x/y, or longitude/latitude in WGS84.
    try:
        with rasterio.Env(PROJ_NETWORK="OFF"):
            xs, ys = transform(source, target, [x], [y])
        result = float(xs[0]), float(ys[0])
    except Exception as exc:  # GDAL/PROJ may also raise private CPLE exceptions.
        raise ValueError("坐标转换失败，请检查影像坐标系、投影范围和本机坐标库。") from exc
    require(all(map(math.isfinite, result)), "坐标转换失败，结果不在有效投影范围内。")
    return result


def _check_lon_lat(lon, lat):
    require(-180 <= lon <= 180 and -90 <= lat <= 90,
            "WGS84 经度应在 -180 到 180 之间，纬度应在 -90 到 90 之间，请核对经纬顺序。")


def _index(position):
    require(math.isfinite(position), "坐标超出影像范围。")
    # Projecting a point on a grid line there and back can put it just to the
    # left/above that line. Snap numerical noise only; never clamp to a border.
    nearest = round(position)
    return nearest if abs(position - nearest) <= 1e-7 else math.floor(position)


def locate(src, mode, x, y):
    """Look up the containing pixel and report its center, even over NoData.

    Zero-based column/row, source x/y or WGS84 lon/lat are accepted. The
    north-up raster includes its west and north edges but not east and south.
    """
    require(mode in ("pixel", "native", "wgs84"), "坐标类型应为像素、原图坐标或 WGS84 经纬度。")
    require(all(isinstance(v, Real) and not isinstance(v, bool) for v in (x, y)),
            "请填写两个数值坐标。")
    try:
        require(math.isfinite(x) and math.isfinite(y), "坐标须为有限数值。")
    except OverflowError as exc:
        raise ValueError("坐标数值过大。") from exc

    meta = describe(src)  # Same embedded-CRS, north-up and affine checks as import.
    require(src.crs.is_geographic or src.crs.is_projected, "原图坐标系不能用于地理定位。")
    t = src.transform
    if mode == "pixel":
        require(isinstance(x, Integral) and isinstance(y, Integral), "像素列、行须为从 0 开始的整数。")
        col, row = int(x), int(y)
    else:
        if mode == "wgs84":
            _check_lon_lat(x, y)
            x, y = _reproject(WGS84, src.crs, x, y)
        col, row = _index((x - t.c) / t.a), _index((y - t.f) / t.e)

    require(0 <= col < src.width and 0 <= row < src.height, "坐标超出影像范围，请核对坐标系和输入顺序。")
    cx, cy = t @ (col + 0.5, row + 0.5)
    lon, lat = _reproject(src.crs, WGS84, cx, cy)
    _check_lon_lat(lon, lat)
    try:
        valid = bool(src.read_masks(1, window=Window(col, row, 1, 1))[0, 0])
    except rasterio.errors.RasterioError as exc:
        raise ValueError("无法读取定位处的第一波段有效掩膜。") from exc
    return dict(col=col, row=row, x=cx, y=cy, lon=lon, lat=lat, crs=meta["crs"], valid=valid)
