"""按原景打包已保存的图块；批次只增加索引，不改变单块的坐标、尺寸和类别。"""
from __future__ import annotations

import base64
import csv
from contextlib import nullcontext
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import uuid
from zipfile import ZIP_DEFLATED, ZipFile

from batch_shapes import BatchShapes
from exporter import export_bundle
from imagery import identifier, make_tile, require
from training_reader import CLASSES, inspect_bundle, load_tile

FORMAT = "geolabel.grid.v1"
_GRID_FIELDS = ("id", "source_name", "source_sha256", "width", "height", "size", "rows", "cols",
                "grid", "crs", "count", "dtype", "bands", "stretch", "practice", "group",
                "total_cells", "valid_cells")


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False)


def _pack(pixels):
    return base64.b64encode(pixels.tobytes()).decode("ascii")


def write_bundle(stage: Path, tile_id: str, snapshot: tuple, full: bool, *,
                 review=None, shapefile=False) -> dict:
    """写出并读回单块目录。仅整景已审批次传入由调用方核验的签认。"""
    path, meta, valid, rev, state, labels, reasons = snapshot
    provenance = {**meta, "draft_revision": rev, "dictionary": "地表覆盖分类 · v0.1",
                  "core_512": valid.shape == (512, 512), "rasterization": "pixel-center",
                  "display_only": "2–98%" if meta["stretch"] else "clip 0–255"}
    report = export_bundle(path, stage, tile_id, state, labels, reasons, valid,
                           training=full, provenance=provenance, shapefile=shapefile)
    if review is not None:
        report["review"] = _signed(review, rev)
        if full:
            report["review_status"] = "教学样例已复核，不可用于训练" if report["practice"] else "已复核"
    if not full:
        backup = dict(meta=meta, state=state, revision=rev, labels=_pack(labels), reasons=_pack(reasons))
        (stage / "draft.json").write_text(json.dumps(backup, ensure_ascii=False), encoding="utf-8")
        report["draft"] = "draft.json"
    if state.get("language"):
        record = dict(schema="geolabel.scene.v1", tile_id=tile_id, annotator=state["annotator"],
                      version=state["version"], image=report.get("image"), mask=report.get("mask"),
                      practice=report["practice"], review_status=report["review_status"],
                      source_pixels_sha256=report["source_pixels_sha256"],
                      provenance="human_input", **state["language"])
        (stage / "text.jsonl").write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
        report["text"] = "text.jsonl"
    if not full or state.get("language") or review is not None:
        (stage / "manifest.json").write_text(_json(report), encoding="utf-8")
    inspect_bundle(stage)
    return report


def _signed(review, revision):
    require(isinstance(review, dict) and type(review.get("revision")) is int
            and review["revision"] == revision, "本版本还未通过复核，或复核后已修改。")
    require(all(isinstance(review.get(k), str) and review[k].strip()
                for k in ("reviewer", "reviewed_at")), "缺少复核人或复核时间。")
    return {k: review[k] for k in ("reviewer", "reviewed_at", "revision")}


def _check_cell(grid, tile, meta):
    require(meta.get("id") == tile and meta.get("grid_id") == grid["id"]
            and meta.get("source_sha256") == grid["source_sha256"], "图块与原景编号或摘要不匹配。")
    require(meta.get("practice") is grid["practice"], "练习图块与正式图块不能混合打包。")
    row, col = meta.get("row_idx"), meta.get("col_idx")
    require(type(row) is int and type(col) is int
            and 0 <= row < grid["rows"] and 0 <= col < grid["cols"], "图块行列号越界。")
    size = grid["size"]
    x, y = col * size, row * size
    window = [x, y, min(size, grid["width"] - x), min(size, grid["height"] - y)]
    require(meta.get("window") == window and window[2:] == [meta.get("width"), meta.get("height")],
            "图块的原景窗口或边缘尺寸不匹配。")
    return row, col


def _selection(grid, actor, item, snapshot, full):
    _, meta, valid, rev, state, *_ = snapshot
    _check_cell(grid, item["id"], meta)
    require(state.get("annotator") == actor, "标注员与批次不一致。")
    require(type(item.get("revision")) is int and item["revision"] == rev and rev > 0,
            "草稿版本已变化或尚未保存，请刷新网格再导出。")
    require(valid.shape == (meta["height"], meta["width"]), "图块的实际尺寸和登记尺寸不一致。")
    if full:
        return _signed(item.get("review"), rev)
    return None


def _index_row(stage, report):
    info, review = report["provenance"], report.get("review", {})
    return dict(tile_id=report["tile_id"], directory="tiles/" + report["tile_id"],
                grid_id=info["grid_id"], source_name=info["source_name"], group=info.get("group", ""),
                row_idx=info["row_idx"], col_idx=info["col_idx"], window=info["window"],
                annotator=report["annotator"], revision=info["draft_revision"], version=report["version"],
                review_status=report["review_status"], reviewer=review.get("reviewer", ""),
                reviewed_at=review.get("reviewed_at", ""), mode=report["mode"], practice=report["practice"],
                unlabeled_pixels=report["unlabeled_pixels"], valid_fraction=report["valid_fraction"],
                source_sha256=info["source_sha256"], source_pixels_sha256=report["source_pixels_sha256"],
                mask_pixels_sha256=report.get("mask_pixels_sha256"),
                manifest_sha256=hashlib.sha256((stage / "manifest.json").read_bytes()).hexdigest())


def _index_csv(rows):
    # CSV is for spreadsheet users; keep arbitrary file/group names as literal text.
    def literal(value):
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    keys = list(rows[0])
    offset = keys.index("window")
    keys[offset:offset+1] = ["x", "y", "width", "height"]
    writer.writerow(keys)
    for row in rows:
        rec = dict(row, **dict(zip(("x", "y", "width", "height"), row["window"])))
        writer.writerow(literal(rec[key]) for key in keys)
    return buf.getvalue().encode("utf-8-sig")


def _write_chip(z, stage, source, grid, item):
    tile = item["id"]
    path = stage / f"{tile}.tif"
    params = {k: item[k] for k in ("x", "y", "width", "height")}
    meta = make_tile(source, path, dict(params, bands=grid["bands"], stretch=grid["stretch"]))
    meta.update(id=tile, grid_id=grid["id"], source_sha256=grid["source_sha256"],
                practice=grid["practice"], row_idx=item["row_idx"], col_idx=item["col_idx"])
    _check_cell(grid, tile, meta)
    require(item["valid_count"] == meta["valid_count"], "裁出切片有效像元数与网格不一致。")
    relpath = "images/" + path.name
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    z.write(path, relpath)
    return dict(tile_id=tile, image=relpath, grid_id=grid["id"], group=grid.get("group",""),
                row_idx=item["row_idx"], col_idx=item["col_idx"], window=meta["window"],
                valid_count=meta["valid_count"], practice=grid["practice"],
                source_sha256=grid["source_sha256"], file_sha256=digest)


def write_batch(exports: Path, grid: dict, actor: str, selections: list[dict], current, *,
                mode: str, shapefile=False) -> dict:
    """逐块锁定所选版本并写 ZIP64；中途任一块失败，不发布半成品。"""
    require(mode in ("draft", "training", "images"), "批量导出类型必须为 draft、training 或 images。")
    require(type(shapefile) is bool and not (shapefile and mode == "images"), "原图包不能附带 Shapefile。")
    require(isinstance(selections, list) and selections, "没有可打包的图块。")
    gid = identifier(grid["id"], "原景编号")
    identifier(actor, "标注员代号")
    require(type(grid.get("practice")) is bool and grid.get("source_sha256"), "缺少原景用途或摘要。")
    full, practice = mode == "training", grid["practice"]
    tag = ("practice" if practice else "dataset") if full else mode
    name = f"{gid}_{actor}_batch_{tag}_{uuid.uuid4().hex[:8]}.zip"
    target = Path(exports) / name
    rows, seen, coords = [], set(), set()
    truncated = 0
    with tempfile.TemporaryDirectory(dir=exports) as tmp:
        tmp = Path(tmp)
        archive = tmp / "batch.zip"
        with ZipFile(archive, "x", ZIP_DEFLATED, compresslevel=3, allowZip64=True) as z:
            shape_dir = tmp / "shapefile"
            with (BatchShapes(shape_dir) if shapefile else nullcontext()) as merged:
                for item in selections:
                    require(isinstance(item, dict), "图块选择项错误。")
                    tile = identifier(item.get("id"))
                    require(tile.casefold() not in seen, f"图块重复：{tile}")
                    seen.add(tile.casefold())
                    try:
                        snapshot = current(tile)
                        with tempfile.TemporaryDirectory(dir=tmp) as folder:
                            stage = Path(folder)
                            if mode == "images":
                                row = _write_chip(z, stage, snapshot, grid, item)
                                require(current(tile) == snapshot, "裁切中原景发生变化。")
                                rows.append(row)
                                continue
                            review = _selection(grid, actor, item, snapshot, full)
                            report = write_bundle(stage, tile, snapshot, full, review=review, shapefile=shapefile)
                            if merged is not None:
                                merged.add(stage / "shapefile")
                                truncated += report["shapefile"]["truncated_fields"]
                            del snapshot
                            row = _index_row(stage, report)
                            cell = row["row_idx"], row["col_idx"]
                            require(cell not in coords, "批次内同一网格出现多份标注。")
                            coords.add(cell)
                            rows.append(row)
                            for path in sorted(stage.rglob("*")):
                                if path.is_file():
                                    z.write(path, row["directory"] + "/" + path.relative_to(stage).as_posix())
                    except ValueError as exc:
                        raise ValueError(f"{tile}：{exc}") from exc
            manifest = dict(format_version=FORMAT, mode=mode, practice=practice, annotator=actor,
                            grid={k: grid[k] for k in _GRID_FIELDS if k in grid},
                            training_eligible=full and not practice, classes=CLASSES, ignored_value=255,
                            exported=datetime.now().astimezone().isoformat(timespec="seconds"),
                            count=len(rows), index="index.csv", tiles=rows)
            if merged is not None:
                manifest["shapefile"] = dict(layers={k: f"shapefile/{k}.shp" for k in merged.counts},
                                             counts=merged.counts, encoding="UTF-8", truncated_fields=truncated,
                                             crs=grid["crs"], dissolved=False)
                for path in sorted(shape_dir.iterdir()):
                    z.write(path, "shapefile/" + path.name)
            z.writestr("index.csv", _index_csv(rows))
            z.writestr("manifest.json", _json(manifest))
        # Windows rename and POSIX hardlink both fail rather than overwrite if a name is taken.
        if os.name == "nt":
            archive.rename(target)
        else:
            os.link(archive, target)
    result = dict(filename=name, count=len(rows), mode=mode, practice=practice)
    if shapefile:
        result["shapefile"] = manifest["shapefile"]
    return result


def iter_dataset(directory: Path):
    """遍历已解压、非练习的已审批次；逐块返回原始 CHW、int64 HW 和清单，不拼接或补边。"""
    root = Path(directory).resolve()
    batch = json.loads((root / "manifest.json").read_text(encoding="utf-8-sig"))
    require(isinstance(batch, dict) and batch.get("format_version") == FORMAT, "不是已解压的地景智标整景批次。")
    grid, rows = batch.get("grid"), batch.get("tiles")
    require(batch.get("mode") == "training" and batch.get("practice") is False
            and batch.get("training_eligible") is True and isinstance(grid, dict)
            and grid.get("practice") is False, "草稿、练习包或用途不明的批次不能用于训练。")
    require(batch.get("classes") == CLASSES and batch.get("ignored_value") == 255, "批次类别字典不符。")
    require(isinstance(rows, list) and rows and batch.get("count") == len(rows), "批次索引为空或数量不一致。")
    seen, coords = set(), set()
    for row in rows:
        require(isinstance(row, dict), "批次图块索引格式不正确。")
        tile = identifier(row.get("tile_id"))
        require(tile.casefold() not in seen and row.get("directory") == "tiles/" + tile, "图块编号重复或路径错误。")
        seen.add(tile.casefold())
        stage = (root / "tiles" / tile).resolve()
        require(stage.is_relative_to(root), "图块目录不在数据集内。")
        digest = hashlib.sha256((stage / "manifest.json").read_bytes()).hexdigest()
        require(row.get("manifest_sha256") == digest, f"{tile}：图块清单摘要不匹配。")
        image, mask, report = load_tile(stage)
        details = report["provenance"]
        cell = _check_cell(grid, tile, details)
        require(cell not in coords and report["annotator"] == batch["annotator"], "网格重复或标注员不一致。")
        coords.add(cell)
        _signed(report.get("review"), details["draft_revision"])
        require(row == _index_row(stage, report), f"{tile}：图块与批次索引不一致。")
        yield image, mask, report
