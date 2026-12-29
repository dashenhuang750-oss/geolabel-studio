"""将像元级判读结果导出为原网格语义分割包或仅供续标的矢量草稿。"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
from datetime import datetime
from numbers import Integral
from pathlib import Path

import fiona
import numpy as np
import rasterio
from PIL import Image
from rasterio.features import rasterize, shapes
from shapely import make_valid
from shapely.geometry import mapping, shape


CLASSES = {0: "水体", 1: "林木", 2: "草地", 3: "人工地表", 4: "耕地", 5: "裸地", 255: "忽略"}
REASONS = ("ok", "shadow", "cloud", "nodata", "uncertain")
SUBTYPES = {5: "roof", 6: "road", 7: "bridge", 8: "paving"}
COMMON = {"tile_id": "str", "annotator": "str", "version": "str"}
SCHEMAS = {
    "cover": {"geometry": "Polygon", "properties": {
        **COMMON, "class_id": "int", "reason": "str", "subtype": "str"}},
    "prompts": {"geometry": "Point", "properties": {
        **COMMON, "object_id": "str", "prompt": "str", "note": "str"}},
    "issues": {"geometry": "Point", "properties": {
        **COMMON, "issue_id": "str", "question": "str", "resolved": "int", "note": "str"}},
}

# DBF 字段名不超过 10 个 ASCII 字符；宽度按 UTF-8 字节计算。gpkg_fid 对应本块同名原始图层。
_SHP_COMMON = {"tile_id": "str:192", "annotator": "str:192", "version": "str:192",
               "gpkg_fid": "int:9"}
SHAPEFILE_SCHEMAS = {
    "cover": {"geometry": "Polygon", "properties": {
        **_SHP_COMMON, "class_id": "int:3", "class_name": "str:12",
        "reason": "str:10", "subtype": "str:6"}},
    "prompts": {"geometry": "Point", "properties": {
        **_SHP_COMMON, "object_id": "str:192", "prompt": "str:3", "note": "str:254",
        "truncated": "int:1"}},
    "issues": {"geometry": "Point", "properties": {
        **_SHP_COMMON, "issue_id": "str:192", "question": "str:254", "resolved": "int:1",
        "note": "str:254", "truncated": "int:1"}},
}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_arrays(labels: np.ndarray, reasons: np.ndarray, valid: np.ndarray) -> None:
    """共同约束；草稿允许 254/0，但源数据无效区始终锁定为 255/nodata。"""
    _require(all(isinstance(a, np.ndarray) and a.ndim == 2 and a.size
                 for a in (labels, reasons, valid)), "标签、原因和有效区须为非空二维数组")
    _require(labels.shape == reasons.shape == valid.shape, "标签、原因和有效区尺寸不一致")
    _require(labels.dtype == reasons.dtype == np.uint8 and valid.dtype == np.bool_,
             "标签和原因须为 UInt8，有效区须为布尔数组")
    allowed = (((labels <= 5) & (reasons <= 1))
               | ((labels == 3) & (reasons >= 5) & (reasons <= 8))
               | ((labels == 255) & (reasons >= 1) & (reasons <= 4))
               | ((labels == 254) & (reasons == 0)))
    if not allowed.all():
        y, x = np.unravel_index(allowed.argmin(), allowed.shape)
        raise ValueError(f"列 {x} 行 {y} 的类别/原因不合法：{labels[y, x]}/{reasons[y, x]}")
    _require(not np.any(~valid & ((labels != 255) | (reasons != 3))),
             "原图第一波段无效区必须为 255/nodata")


def _text(value, field):
    _require(isinstance(value, str) and value.strip() and "\0" not in value, f"{field} 不能为空或含空字符")
    return value.strip()


def _points(state, layer, common, transform, size, training):
    points = state.get(layer, [])
    _require(isinstance(points, list), f"{layer} 应为点列表")
    seen = set()
    rows = []
    for point in points:
        _require(isinstance(point, dict), f"{layer} 点记录格式错误")
        x, y = point.get("x"), point.get("y")
        _require(all(isinstance(i, Integral) and not isinstance(i, bool) for i in (x, y))
                 and 0 <= x < size[1] and 0 <= y < size[0], f"{layer} 点须为图内整数列、行")
        note = point.get("note") or ""
        _require(isinstance(note, str) and "\0" not in note, "点备注应为文本")
        fields = {**common, "note": note}
        if layer == "prompts":
            _require(point.get("prompt") in ("pos", "neg"), "提示点类型须为 pos 或 neg")
            fields.update(object_id=_text(point.get("object_id"), "对象编号"), prompt=point["prompt"])
        else:
            issue = _text(point.get("issue_id"), "疑点编号")
            _require(issue not in seen, f"疑点编号重复：{issue}")
            seen.add(issue)
            resolved = point.get("resolved", False)
            _require(isinstance(resolved, bool), "疑点状态须为布尔值")
            _require(not training or resolved, f"疑点 {issue} 尚未解决，请先复核再导出")
            fields.update(issue_id=issue, question=_text(point.get("question"), "疑点问题"),
                          resolved=int(resolved))
        rows.append({"properties": fields, "geometry": {
            "type": "Point", "coordinates": rasterio.transform.xy(transform, y, x)}})
    return rows


def _polygons(geometry):
    # 4 连通斑块仍可能在拐角自接触。只保留修复后的面，不使用缓冲或简化改变像元边界。
    if geometry.geom_type == "Polygon":
        if not geometry.is_empty:
            yield geometry
    elif geometry.geom_type in ("MultiPolygon", "GeometryCollection"):
        for part in geometry.geoms:
            yield from _polygons(part)


def _cover_rows(encoded, transform, common):
    for geo, value in shapes(encoded, mask=encoded != 2540, connectivity=4, transform=transform):
        code, reason = divmod(int(value), 10)
        fields = {**common, "class_id": code, "reason": REASONS[reason] if reason < 5 else "ok",
                  "subtype": SUBTYPES.get(reason)}
        geom = shape(geo)
        for part in _polygons(geom if geom.is_valid else make_valid(geom)):
            _require(part.is_valid and part.area > 0, "像元转面后几何无效，请核查斑块")
            yield {"geometry": mapping(part), "properties": fields}


def _check_cover(faces, src, encoded):
    subtype_codes = {v: k for k, v in SUBTYPES.items()}

    def read_faces(collection):
        for feature in collection:
            fields = feature.properties
            reason = (subtype_codes[fields["subtype"]] if fields["subtype"]
                      else REASONS.index(fields["reason"]))
            yield feature.geometry, fields["class_id"] * 10 + reason

    if len(faces):
        burned = rasterize(read_faces(faces), out_shape=encoded.shape, fill=2540,
                           transform=src.transform, all_touched=False, dtype="uint16")
        _require(np.array_equal(burned, encoded), "矢量回烧后类别、原因或子类与原标注不一致")
    else:
        _require(np.all(encoded == 2540), "已标像元未能写入面层")


def _write_vectors(path, src, common, encoded, prompts, issues):
    layers = {"cover": _cover_rows(encoded, src.transform, common),
              "prompts": prompts, "issues": issues}
    for layer, rows in layers.items():
        with fiona.open(path, "w", driver="GPKG", layer=layer, schema=SCHEMAS[layer],
                        crs_wkt=src.crs.to_wkt(), GEOMETRY_NAME="geom") as dst:
            dst.writerecords(rows)
    for layer, points in (("prompts", prompts), ("issues", issues)):
        with fiona.open(path, layer=layer) as check:
            _require(len(check) == len(points), f"{layer} 点回读数量不一致")
    with fiona.open(path, layer="cover") as faces:
        _require(rasterio.crs.CRS.from_wkt(faces.crs_wkt) == src.crs, "矢量回读坐标系不一致")
        _check_cover(faces, src, encoded)
        return len(faces)


def _shp_rows(records, layer, report):
    for record in records:
        fields = dict(record.properties, gpkg_fid=int(record.id))
        if layer == "cover":
            fields["class_name"] = CLASSES[fields["class_id"]]
        else:
            key = "object_id" if layer == "prompts" else "issue_id"
            _require(len(fields[key].encode("utf-8")) <= 192, f"{key} 超出 Shapefile 编号长度")
            fields["truncated"] = 0
            for name in ("note", "question"):
                raw = (fields.get(name) or "").encode("utf-8")
                if len(raw) > 254:
                    # 只在 DBF 预览字段缩短，省略号占三个字节。GPKG 保存完整原文。
                    fields[name] = raw[:251].decode("utf-8", errors="ignore") + "…"
                    fields["truncated"] = 1
                    report["truncated_fields"] += 1
        yield {"geometry": record.geometry, "properties": fields}


def _write_shapefiles(output, src, common, encoded, prompts, issues):
    """从已核验的 GPKG 逐要素转写，避免二次提取面或改变投影。"""
    folder = output / "shapefile"
    folder.mkdir()
    report = {"layers": {}, "encoding": "UTF-8", "truncated_fields": 0,
              "text_policy": "点层 truncated=1 表示有超过 254 字节的 DBF 预览文本；"
                             "按 gpkg_fid 在本图块 labels.gpkg 同名图层查阅完整原文。"}
    # 图块内这三项恒定。按实际字节数设置字段，避免碎斑多时 DBF 大量填充空格。
    widths = {key: len(value.encode("utf-8")) for key, value in common.items()}
    _require(max(widths.values()) <= 192, "图块编号、标注人或版本超出 Shapefile 编号长度")
    for layer, spec in SHAPEFILE_SCHEMAS.items():
        path = folder / f"{layer}.shp"
        props = {**spec["properties"], **{k: f"str:{v}" for k, v in widths.items()}}
        with fiona.open(output / "labels.gpkg", layer=layer) as records:
            count = len(records)
            with fiona.open(path, "w", driver="ESRI Shapefile", encoding="UTF-8",
                            schema={**spec, "properties": props}, crs_wkt=src.crs.to_wkt(),
                            **{"2GB_LIMIT": "YES"}) as dst:
                dst.writerecords(_shp_rows(records, layer, report))
        _require(all(path.with_suffix(ext).is_file() for ext in (".shp", ".shx", ".dbf", ".prj", ".cpg"))
                 and path.with_suffix(".cpg").read_text(encoding="ascii").strip().upper() == "UTF-8",
                 f"{layer} 缺少 Shapefile 配套文件或字符编码不正确")
        with fiona.open(path) as check:
            _require(check.crs_wkt and rasterio.crs.CRS.from_wkt(check.crs_wkt) == src.crs,
                     f"{layer}.prj 无法保持原坐标系，请改用 GeoPackage")
            _require(len(check) == count and set(check.schema["properties"]) == set(props),
                     f"{layer}.shp 要素数或字段回读不一致")
            if layer == "cover":
                _check_cover(check, src, encoded)
            else:
                points = prompts if layer == "prompts" else issues
                for feature, point in zip(check, points, strict=True):
                    _require(tuple(feature.geometry.coordinates) == tuple(point["geometry"]["coordinates"]),
                             f"{layer}.shp 点位与像元中心不一致")
        report["layers"][layer] = path.relative_to(output).as_posix()
    return report


def _source_digest(src):
    # 与读取端的 C×H×W 字节顺序一致，逐波段读取，避免复制整块多光谱影像。
    shape_dtype = ((src.count, src.height, src.width), np.dtype(src.dtypes[0]))
    digest = hashlib.sha256(str(shape_dtype).encode("ascii"))
    for band in src.indexes:
        digest.update(src.read(band))
    digest.update(src.read_masks(1) != 0)
    return digest.hexdigest()


def _write_training(source, output, src, labels, manifest):
    tile = manifest["tile_id"]
    image = output / "images" / f"{tile}.tif"
    mask = output / "masks" / f"{tile}.tif"
    png = output / "masks_png" / f"{tile}.png"
    for path in (image, mask, png):
        path.parent.mkdir()
    # 复制源文件本身而非预览图；不做拉伸、重采样、波段裁减或数据类型转换。
    shutil.copyfile(source, image)
    for suffix in (".msk", ".aux.xml"):
        extra = Path(str(source) + suffix)
        if extra.is_file():
            shutil.copyfile(extra, Path(str(image) + suffix))
    with rasterio.open(image) as read:
        _require(read.crs == src.crs and read.transform == src.transform
                 and _source_digest(read) == manifest["source_pixels_sha256"],
                 "影像副本的地理参考或像素不一致，请将外部地理参考内嵌到 GeoTIFF")
    with rasterio.open(mask, "w", driver="GTiff", width=src.width, height=src.height,
                       count=1, dtype="uint8", nodata=255, crs=src.crs,
                       transform=src.transform, compress="lzw") as dst:
        dst.write(labels, 1)
    with rasterio.open(mask) as read:
        _require(read.crs == src.crs and read.transform == src.transform and read.nodata == 255
                 and read.dtypes == ("uint8",) and np.array_equal(read.read(1), labels),
                 "GeoTIFF 标签回读未通过，请检查网格和像元")
    Image.fromarray(labels).save(png)
    with Image.open(png) as read:
        _require(read.mode == "L" and np.array_equal(np.asarray(read), labels), "PNG 类别码回读不一致")
    area = (abs(src.transform.a * src.transform.e) * src.crs.linear_units_factor[1] ** 2
            if src.crs.is_projected else None)
    count = int((labels <= 5).sum())
    with (output / "quality.csv").open("x", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["tile_id", "class_id", "类别", "像元数", "全图占比", "有效区内占比",
                         "平面面积_m2", "全图有效比例"])
        for code, name in CLASSES.items():
            n = int((labels == code).sum())
            writer.writerow([tile, code, name, n, n / labels.size, n / count if code != 255 else "NA",
                             n * area if area is not None else "NA", count / labels.size])
    manifest.update(image=image.relative_to(output).as_posix(), mask=mask.relative_to(output).as_posix(),
                    mask_png=png.relative_to(output).as_posix(),
                    mask_pixels_sha256=hashlib.sha256(labels.tobytes()).hexdigest())


def export_bundle(source: Path, output: Path, tile_id: str, state: dict, labels: np.ndarray,
                  reasons: np.ndarray, valid: np.ndarray, *, training: bool, provenance: dict,
                  shapefile: bool = False) -> dict:
    """在空的暂存目录生成单图块包。调用方只应在函数成功返回后发布该目录。"""
    validate_arrays(labels, reasons, valid)
    _require(isinstance(tile_id, str) and re.fullmatch(r"[\w-]+", tile_id)
             and not re.fullmatch(r"(?i:COM[1-9]|LPT[1-9]|AUX|CON|PRN|NUL)", tile_id),
             "图块编号须为汉字、字母、数字、下划线或短横线，不能使用系统保留名称")
    _require(isinstance(state, dict) and isinstance(provenance, dict), "缺少标注或来源信息")
    _require(isinstance(training, bool) and isinstance(provenance.get("practice", False), bool),
             "导出类型和教学标记须为布尔值")
    _require(isinstance(shapefile, bool), "Shapefile 导出选项须为布尔值")
    common = {"tile_id": tile_id, "annotator": _text(state.get("annotator"), "标注人"),
              "version": _text(state.get("version"), "版本")}
    pending = int((labels == 254).sum())
    if training:
        _require(not pending, f"还有 {pending:,} 个未标像元，不能导出训练格式")
        _require(np.any(labels <= 5), "整幅均为忽略，不能导出训练格式")
    source, output = Path(source), Path(output)
    practice = provenance.get("practice", False)
    try:
        _require(output.is_dir() and not any(output.iterdir()), "导出目标必须为空目录，已有成果不会覆盖")
        with rasterio.open(source) as src:
            t = src.transform
            _require(src.driver == "GTiff" and src.crs and t.a > 0 and t.e < 0 and t.b == t.d == 0,
                     "需要带坐标系、北向上且无旋转的 GeoTIFF")
            _require(src.shape == labels.shape and np.array_equal(src.read_masks(1) != 0, valid),
                     "标注尺寸或有效区与参考影像不一致")
            prompts = _points(state, "prompts", common, t, src.shape, training)
            issues = _points(state, "issues", common, t, src.shape, training)
            manifest = {**common, "format_version": "1.0", "mode": "training" if training else "draft",
                        "practice": practice, "training_eligible": training and not practice,
                        "review_status": ("草稿，禁止训练" if not training else
                                          "教学样例，不可用于训练" if practice else "待人工复核"),
                        "exported": datetime.now().astimezone().isoformat(timespec="seconds"),
                        "provenance": provenance, "ai_history": state.get("history", []), "vector": "labels.gpkg",
                        "classes": {str(k): v for k, v in CLASSES.items()}, "ignored_value": 255,
                        "grid": list(t.to_gdal()), "shape": list(src.shape), "crs_wkt": src.crs.to_wkt(),
                        "source_pixels_sha256": _source_digest(src), "valid_fraction": float((labels <= 5).mean()),
                        "unlabeled_pixels": pending, "issue_count": len(issues), "prompt_count": len(prompts)}
            # 合并编码保留相邻同类面间的原因和子类边界，2540 表示未标。
            encoded = labels.astype("uint16") * 10 + reasons
            manifest["cover_count"] = _write_vectors(output / "labels.gpkg", src, common,
                                                      encoded, prompts, issues)
            if shapefile:
                manifest["shapefile"] = _write_shapefiles(output, src, common, encoded, prompts, issues)
            if training:
                _write_training(source, output, src, labels, manifest)
            with (output / "manifest.json").open("x", encoding="utf-8") as file:
                json.dump(manifest, file, indent=2, ensure_ascii=False, allow_nan=False)
            return manifest
    except Exception as error:
        raise ValueError(f"导出失败：{error}") from error
