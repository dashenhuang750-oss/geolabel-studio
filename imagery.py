"""GeoTIFF ingestion. Only integer windows are cropped; display transforms never touch source pixels."""
import hashlib
import io
import math
import re
import shutil

import numpy as np
from PIL import Image
import rasterio
from rasterio.enums import MaskFlags, Resampling
from rasterio.windows import Window


def require(condition, message):
    if not condition:
        raise ValueError(message)


def identifier(value, label="图块编号"):
    require(isinstance(value, str) and re.fullmatch(r"[\w-]{1,48}", value)
            and not re.fullmatch(r"COM[1-9]|LPT[1-9]|AUX|CON|PRN|NUL", value, re.I),
            label + "请用 1–48 位汉字、字母、数字、下划线或短横线，避免系统保留名。")
    return value


def geotiff(path):
    with path.open("rb") as src:
        require(src.read(4) in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+"), "文件不是 TIFF。")
    try:
        return rasterio.open(path, driver="GTiff")
    except rasterio.errors.RasterioError as exc:
        raise ValueError("GeoTIFF 无法读取。请检查文件是否完整。") from exc


def describe(src):
    t = src.transform
    require(src.crs and not t.is_identity, "影像缺少内嵌坐标系或仿射变换，请在 GIS 中正确导出 GeoTIFF。")
    require(t.a > 0 and t.e < 0 and not t.b and not t.d and all(map(math.isfinite, t)),
            "只接受北向上、无旋转的网格，请先做几何校正。")
    require(src.count <= 32 and all(np.dtype(d).kind in "uif" for d in src.dtypes),
            "支持 1–32 个整数或浮点实数波段。")
    require(src.width * src.height <= 2_000_000_000, "单景超过 20 亿像元，请先分幅。")
    epsg = src.crs.to_epsg()
    return dict(width=src.width, height=src.height, count=src.count, dtype=src.dtypes[0],
                crs=f"EPSG:{epsg}" if epsg else src.crs.to_string().split("[")[0][:60],
                grid=list(t.to_gdal()), units=src.crs.linear_units if src.crs.is_projected else "degree",
                bands=[1, 2, 3] if src.count >= 3 else [1, 1, 1], stretch=src.dtypes[0] != "uint8")


def rgb_image(src, bands, stretch, limit=None):
    require(isinstance(bands, list) and len(bands) == 3 and
            all(type(b) is int and 1 <= b <= src.count for b in bands), "显示波段编号越界。")
    factor = min(1, limit / max(src.width, src.height)) if limit else 1
    size = (max(1, round(src.height * factor)), max(1, round(src.width * factor)))
    # Nearest is for the overview only. No downsampling for annotation or export.
    a = src.read(bands, out_shape=(3, *size), resampling=Resampling.nearest).astype("float32")
    valid = src.read_masks(1, out_shape=size) != 0
    if stretch:
        for plane in a:
            values = plane[valid & np.isfinite(plane)]
            if values.size:
                lo, hi = np.percentile(values, (2, 98))
                if hi > lo:
                    plane[:] = (plane - lo) * (255.0 / (hi - lo))
    rgb = np.clip(np.nan_to_num(a), 0, 255).astype(np.uint8).transpose(1, 2, 0)
    rgb[~valid] = (23, 26, 31)
    return np.ascontiguousarray(rgb)


def png(rgb):
    buf = io.BytesIO()
    Image.fromarray(rgb).save(buf, "PNG", compress_level=2)
    return buf.getvalue()


def fingerprint(src):
    d = hashlib.sha256()
    d.update(str(src.transform.to_gdal()).encode())
    d.update(src.read().tobytes())
    return d.hexdigest()


def make_tile(source, target, options):
    with geotiff(source) as src:
        meta = describe(src)
        x, y, w, h = (options.get(k) for k in ("x", "y", "width", "height"))
        require(all(type(i) is int for i in (x, y, w, h)) and 0 < w <= 2048 and 0 < h <= 2048
                and x >= 0 and y >= 0 and x + w <= src.width and y + h <= src.height,
                "原像素窗口须完全在图幅内，单边不超过 2048 像素。")
        require(w * h * src.count * np.dtype(src.dtypes[0]).itemsize <= 192 * 1024**2,
                "所选芯片超过 192 MiB，请缩小窗口。")
        if (w, h) == (src.width, src.height):
            shutil.copyfile(source, target)
        else:
            win = Window(x, y, w, h)
            with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True), rasterio.open(
                target, "w", driver="GTiff", count=src.count, dtype=src.dtypes[0],
                crs=src.crs, width=w, height=h, transform=src.window_transform(win),
                nodata=src.nodata, compress="deflate", tiled=True
            ) as dst:
                dst.write(src.read(window=win))
                # A dataset mask overrides each band's individual nodata predicate in GDAL.
                flags = src.mask_flag_enums[0]
                if MaskFlags.per_dataset in flags and MaskFlags.alpha not in flags:
                    dst.write_mask(src.read_masks(1, window=win))
                dst.scales, dst.offsets, dst.descriptions = src.scales, src.offsets, src.descriptions
                dst.colorinterp = src.colorinterp
                dst.update_tags(**src.tags())
                for i in src.indexes:
                    dst.update_tags(i, **src.tags(i))
                    if src.units[i-1]:
                        dst.set_band_unit(i, src.units[i-1])
        with geotiff(target) as chip:
            valid = chip.read_masks(1) != 0
            require(valid.any(), "窗口内全为无效像元，请换一个位置。")
            require(chip.transform == src.window_transform(Window(x, y, w, h)) and chip.crs == src.crs
                    and all(np.array_equal(chip.read_masks(i), src.read_masks(i, window=Window(x,y,w,h)))
                            for i in src.indexes),
                    "裁块的网格或有效区读回不一致。")
            require(all(np.array_equal(chip.read(i), src.read(i, window=Window(x,y,w,h)), equal_nan=True)
                        for i in src.indexes), "裁块后原始波段值发生变化，已取消导入。")
            result = describe(chip)
            result["bands"], result["stretch"] = options["bands"], bool(options.get("stretch"))
            rgb_image(chip, result["bands"], result["stretch"], 100)
            result["pixel_id"] = fingerprint(chip)
        return dict(result, valid_count=int(valid.sum()), window=[x, y, w, h], source_shape=[meta["height"], meta["width"]])
