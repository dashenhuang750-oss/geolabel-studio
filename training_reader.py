"""地景智标 1.0 导出目录的独立读取器；不重采样、不拉伸、不改变波段顺序。

    x, y, meta = load_tile(directory)   # 原始 CHW、int64 HW，损失函数设 ignore_index=255
    report = inspect_bundle(directory)  # 教学包只查格式，不返回样本
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

import numpy as np
from PIL import Image
import rasterio
from rasterio.crs import CRS

CLASSES = {"0": "水体", "1": "林木", "2": "草地", "3": "人工地表",
           "4": "耕地", "5": "裸地", "255": "忽略"}


def _require(ok, why):
    if not ok:
        raise ValueError(why)


def _manifest(folder):
    meta = json.loads((folder / "manifest.json").read_text(encoding="utf-8-sig"))
    _require(isinstance(meta, dict) and meta.get("format_version") == "1.0",
             "清单不是地景智标 1.0 格式。")
    tile = meta.get("tile_id")
    _require(isinstance(tile, str) and re.fullmatch(r"[\w-]+", tile)
             and not re.fullmatch(r"COM[1-9]|LPT[1-9]|AUX|CON|PRN|NUL", tile, re.I),
             "清单的图块编号不合法。")
    _require(meta.get("mode") in ("training", "draft"), "包类型缺失或未知。")
    _require(meta.get("classes") == CLASSES and meta.get("ignored_value") == 255,
             "类别字典不符：0 是水体，255 是忽略值。")
    _require(meta.get("vector") == "labels.gpkg" and (folder / "labels.gpkg").is_file(),
             "缺少配套的 labels.gpkg。")
    return meta


def _read_pair(folder, meta):
    tile = meta["tile_id"]
    names = {"image": f"images/{tile}.tif", "mask": f"masks/{tile}.tif",
             "mask_png": f"masks_png/{tile}.png"}
    for key, name in names.items():
        _require(meta.get(key) == name and (folder / name).is_file(), f"缺少或路径错误：{name}")

    with rasterio.open(folder / names["image"]) as src, rasterio.open(folder / names["mask"]) as mask:
        _require(src.driver == mask.driver == "GTiff", "影像和标签必须是 GeoTIFF。")
        _require(src.crs and src.crs == mask.crs and isinstance(meta.get("crs_wkt"), str)
                 and src.crs == CRS.from_wkt(meta["crs_wkt"]), "影像、掩膜及清单的 CRS 不同。")
        tr = src.transform
        _require(tr.a > 0 and tr.e < 0 and tr.b == tr.d == 0 and tr == mask.transform
                 and list(tr.to_gdal()) == meta.get("grid")
                 and src.shape == mask.shape and list(src.shape) == meta.get("shape"),
                 "宽高、原点或像元网格不一致；请勿重采样标签来补救。")
        _require(mask.count == 1 and mask.dtypes == ("uint8",) and mask.nodata == 255,
                 "掩膜必须为单波段 UInt8，NoData=255。")
        x, valid = src.read(), src.read_masks(1) != 0
        y = mask.read(1)
        _require(np.array_equal(mask.read_masks(1) != 0, y != 255), "掩膜有效区与 255 编码不符。")

    _require(np.all((y <= 5) | (y == 255)), "类别码非法：不得含未标值 254 或其他未知值。")
    _require(np.all(y[~valid] == 255), "影像第一波段无效区须标 255。")
    valid_fraction = float(np.mean(y != 255))
    _require(valid_fraction > 0, "全图忽略：没有可参与监督的像元。")
    _require(meta.get("unlabeled_pixels") == 0 and meta.get("valid_fraction") == valid_fraction,
             "清单的未标像元数或有效像元比例与掩膜不一致。")
    src_hash = sha256(str((x.shape, x.dtype)).encode("ascii"))
    src_hash.update(x.tobytes())
    src_hash.update(valid.tobytes())
    _require(src_hash.hexdigest() == meta.get("source_pixels_sha256"), "影像像素或有效区哈希不匹配。")
    _require(sha256(y.tobytes()).hexdigest() == meta.get("mask_pixels_sha256"), "掩膜像素哈希不匹配。")
    with Image.open(folder / names["mask_png"]) as png:
        _require(png.format == "PNG" and png.mode == "L" and png.size == y.shape[::-1]
                 and np.array_equal(np.asarray(png), y), "单通道 PNG 与 GeoTIFF 类别值不一致。")
    return x, y


def load_tile(directory: str | Path) -> tuple[np.ndarray, np.ndarray, dict]:
    """读取非练习完整包；通过只表示格式符合，不代替人工裁决、来源授权或空间分组。"""
    folder = Path(directory)
    meta = _manifest(folder)
    _require(meta["mode"] == "training", "草稿不能用于训练；请完成标注并重新导出完整包。")
    provenance = meta.get("provenance")
    _require(meta.get("practice") is False and isinstance(provenance, dict)
             and provenance.get("practice", False) is False, "练习片或用途不明的包不能用于训练。")
    _require(meta.get("training_eligible") is True, "包未通过训练格式检查。")
    x, y = _read_pair(folder, meta)
    return x, y.astype(np.int64), meta


def inspect_bundle(directory: str | Path) -> dict:
    """只返回格式检查结果；草稿没有配对栅格，仅检查清单与矢量文件是否存在。"""
    folder = Path(directory)
    meta = _manifest(folder)
    report = {key: meta.get(key) for key in ("tile_id", "mode", "practice", "review_status")}
    if meta["mode"] == "draft":
        return dict(report, result="草稿：仅检查清单和矢量文件存在性，无训练栅格。")
    x, y = _read_pair(folder, meta)
    return dict(report, result="栅格配对与格式一致；未判断地物类别及训练用途。",
                image_chw=list(x.shape), image_dtype=str(x.dtype), valid_pixels=int((y != 255).sum()),
                pixels={code: int((y == int(code)).sum()) for code in CLASSES})


def main():
    parser = argparse.ArgumentParser(description="检查一个已解压的地景智标导出目录，不运行训练。")
    parser.add_argument("directory", type=Path, help="包含 manifest.json 的目录")
    parser.add_argument("--inspect", action="store_true", help="只检查格式，允许查看教学包和草稿信息")
    args = parser.parse_args()
    try:
        if args.inspect:
            print(json.dumps(inspect_bundle(args.directory), ensure_ascii=False, indent=2))
        else:
            x, y, meta = load_tile(args.directory)
            print(f"{meta['tile_id']} 读取通过：影像 {x.shape} {x.dtype}，标签 {y.shape} {y.dtype}，"
                  f"有效像元 {(y != 255).sum():,}，ignore_index=255。")
            print("仅验证格式和配对，正式训练前仍须核对人工裁决、授权及空间分组。")
    except (OSError, ValueError, rasterio.errors.RasterioError) as exc:
        parser.exit(1, f"读取失败：{exc}\n")


if __name__ == "__main__":
    main()
