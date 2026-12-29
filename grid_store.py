"""Whole-scene storage: persist a source once, index its pixels, cut original-grid chips on demand."""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
from threading import Lock

import numpy as np
from affine import Affine
from rasterio.enums import MaskFlags
from rasterio.windows import Window

from imagery import (describe, fingerprint, geotiff, identifier,
                     make_tile, png, require, rgb_image)


MAX_CELLS = 50_000  # The interactive overview loads the entire cell index in one request.


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _signature(path):
    try:
        s = path.stat()
    except OSError as exc:
        raise ValueError("整景副本不存在或不可读，请恢复原始文件。") from exc
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _valid_counts(src, size, rows, cols):
    """Count first-band valid pixels exactly; overview downsampling must not decide empty cells."""
    widths = np.minimum(size, src.width - np.arange(cols) * size)
    heights = np.minimum(size, src.height - np.arange(rows) * size)
    if MaskFlags.all_valid in src.mask_flag_enums[0]:
        return heights[:, None] * widths
    counts = np.zeros((rows, cols), dtype=np.int32)
    # Keep one read to at most 8 MiB of mask data, even on panoramic rasters.
    span = max(1, (8 * 1024**2) // (size * size))
    for row in range(rows):
        for col in range(0, cols, span):
            width = min(size * span, src.width - col * size)
            win = Window(col * size, row * size, width, int(heights[row]))
            mask = src.read_masks(1, window=win)
            by_column = np.count_nonzero(mask, axis=0)
            counts[row, col:col + span] = np.add.reduceat(by_column, np.arange(0, width, size))
    return counts


def _overlaps_sample(src, samples, tiles):
    """Match local practice tiles even if renamed, re-encoded or cropped."""
    for name, pixel_id in samples:
        path = tiles / (identifier(name) + ".tif")
        if not path.is_file():
            continue
        with geotiff(path) as sample:
            if src.crs != sample.crs or src.dtypes != sample.dtypes:
                continue
            offset = ~src.transform @ sample.transform
            col, row = round(offset.c), round(offset.f)
            if not offset.almost_equals(Affine.translation(col, row), precision=1e-6):
                continue
            x, y = max(col, 0), max(row, 0)
            w = min(col + sample.width, src.width) - x
            h = min(row + sample.height, src.height) - y
            if w <= 0 or h <= 0 or fingerprint(sample) != pixel_id:
                continue
            a, b = Window(x, y, w, h), Window(x-col, y-row, w, h)
            if (np.any(sample.read_masks(1, window=b))
                    and np.array_equal(src.read(window=a), sample.read(window=b), equal_nan=True)):
                return True
    return False


def _tile_id(key, row, col):
    return f"{key}_r{row+1:03d}_c{col+1:03d}"


class GridStore:
    """The grids and grid_cells tables are separate from the existing per-chip scenes table."""

    def __init__(self, data: Path, database):
        self.database = database
        self.tiles = data / "tiles"
        self.root = data / "grids"
        self.root.mkdir(parents=True, exist_ok=True)
        self.tiles.mkdir(parents=True, exist_ok=True)
        self._verified = {}
        self._hash_lock = Lock()
        self._cut_locks = [Lock() for _ in range(16)]
        with database() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS grids (id TEXT PRIMARY KEY, meta TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS grid_cells (
                    grid_id TEXT NOT NULL REFERENCES grids(id),
                    tile_id TEXT UNIQUE NOT NULL, row_idx INTEGER NOT NULL, col_idx INTEGER NOT NULL,
                    valid_count INTEGER NOT NULL, x INTEGER NOT NULL, y INTEGER NOT NULL,
                    width INTEGER NOT NULL, height INTEGER NOT NULL,
                    PRIMARY KEY (grid_id, row_idx, col_idx)
                );
            """)

    def is_practice_source(self, source, *, digest=None, chip=None):
        """Only user-designated practice images in this workspace affect imports."""
        with self.database() as db:
            grids = {row[0] for row in db.execute("""
                SELECT json_extract(meta, '$.source_sha256') FROM grids
                WHERE json_extract(meta, '$.practice') = 1
            """)}
            samples = db.execute("""
                SELECT id, json_extract(meta, '$.pixel_id') FROM scenes
                WHERE json_extract(meta, '$.practice') = 1 AND json_extract(meta, '$.grid_id') IS NULL
            """).fetchall()
        if grids and (digest or _digest(source)) in grids:
            return True
        if not samples:
            return False
        with geotiff(chip or source) as src:
            return _overlaps_sample(src, samples, self.tiles)

    def _publish(self, staged, target, reserve):
        # The writer lock covers only name reservation and publication, not raster processing.
        moved = False
        try:
            with self.database() as db:
                db.execute("BEGIN IMMEDIATE")
                if not reserve(db):
                    return  # Another worker has already published this very cell.
                require(not target.exists(), "编号对应的文件已存在，不覆盖原有数据，请换用新编号。")
                staged.rename(target)
                moved = True
        except BaseException:
            if moved:
                target.rename(staged)  # Return our own file to staging if the database commit failed.
            raise

    def register(self, path: Path, source_name: str, body: dict) -> dict:
        key = identifier(body.get("id"), "整景编号")
        require(len(key) <= 32, "整景编号请控制在 32 个字符内，以便追加行列号。")
        size = body.get("size", 512)
        require(type(size) is int and size in (256, 512, 1024, 2048), "切片边长只支持 256、512、1024、2048。")
        group = body.get("group", "")
        require(isinstance(group, str) and len(group) <= 100, "空间关联组请填写 100 字以内的文本。")
        require(all(type(body.get(field, False)) is bool for field in ("practice", "stretch")),
                "练习和显示拉伸选项必须为布尔值。")
        path = Path(path)
        with tempfile.TemporaryDirectory(dir=self.root, prefix=".new-") as tmp:
            stage = Path(tmp) / "grid"
            stage.mkdir()
            source = stage / "source.tif"
            before = _signature(path)
            shutil.copyfile(path, source)
            require(_signature(path) == before, "导入过程中影像发生变化，请重新选择原始影像。")
            digest = _digest(source)
            with geotiff(source) as src:
                meta = describe(src)
                rows = (src.height + size - 1) // size
                cols = (src.width + size - 1) // size
                require(rows * cols <= MAX_CELLS, f"单景网格超过 {MAX_CELLS:,} 格，请增大切片边长或先分幅。")
                nbytes = min(size, src.height) * min(size, src.width) * src.count * np.dtype(src.dtypes[0]).itemsize
                require(nbytes <= 192 * 1024**2, "单个切片超过 192 MiB，请改用更小的边长。")
                bands = body.get("bands", meta["bands"])
                stretch = body.get("stretch", meta["stretch"])
                rgb = rgb_image(src, bands, stretch, 1600)
                counts = _valid_counts(src, size, rows, cols)
                require(counts.any(), "整景均为无效像元，请核对第一波段的有效掩膜。")
                forced = self.is_practice_source(source, digest=digest)
                meta.update(id=key, source_name=Path(source_name).name[:180], size=size,
                            rows=rows, cols=cols, bands=bands, stretch=stretch,
                            group=group.strip() or key, practice=forced or body.get("practice", False),
                            practice_forced=forced, source_sha256=digest, total_cells=rows * cols,
                            valid_cells=int(np.count_nonzero(counts)), valid_pixels=int(counts.sum()),
                            created=datetime.now().astimezone().isoformat(timespec="seconds"))
            (stage / "overview.png").write_bytes(png(rgb))

            def reserve(db):
                occupied = {name.casefold() for (name,) in db.execute(
                    "SELECT id FROM grids UNION ALL SELECT tile_id FROM grid_cells UNION ALL SELECT id FROM scenes")}
                require(key.casefold() not in occupied, "整景编号已存在或被图块占用，请更换编号。")
                db.execute("INSERT INTO grids (id,meta) VALUES (?,?)", (key, json.dumps(meta)))

                def cells():
                    for row in range(rows):
                        for col in range(cols):
                            tile = _tile_id(key, row, col)
                            require(tile.casefold() not in occupied, f"网格图块 {tile} 已被占用，请更换整景编号。")
                            x, y = col * size, row * size
                            yield (key, tile, row, col, int(counts[row, col]), x, y,
                                   min(size, meta["width"] - x), min(size, meta["height"] - y))

                db.executemany("""INSERT INTO grid_cells
                    (grid_id,tile_id,row_idx,col_idx,valid_count,x,y,width,height)
                    VALUES (?,?,?,?,?,?,?,?,?)""", cells())
                return True

            self._publish(stage, self.root / key, reserve)
        return meta

    def info(self, grid_id: str) -> dict:
        with self.database() as db:
            row = db.execute("SELECT meta FROM grids WHERE id=?", (grid_id,)).fetchone()
        require(row is not None, "没有找到对应整景。")
        return json.loads(row[0])

    def _source(self, meta):
        path = self.root / meta["id"] / "source.tif"
        expected = meta["source_sha256"]
        with self._hash_lock:
            signature = _signature(path)
            if self._verified.get(path) != (signature, expected):
                require(_digest(path) == expected and _signature(path) == signature,
                        "整景副本已被替换或改动，不能继续裁块，请还原原文件。")
                self._verified[path] = (signature, expected)
        return path

    def source_path(self, grid_id: str) -> Path:
        """Verified scene file for streaming image-only batches, without creating drafts."""
        return self._source(self.info(grid_id))

    def overview(self, grid_id: str) -> Path:
        meta = self.info(grid_id)
        self._source(meta)
        path = self.root / meta["id"] / "overview.png"
        require(path.is_file(), "整景预览图缺失。")
        return path

    def materialize(self, tile_id: str) -> bool:
        # A browser normally requests the pixel data and display image at the same time.
        with self._cut_locks[hash(tile_id) % len(self._cut_locks)]:
            with self.database() as db:
                row = db.execute("""SELECT g.meta, c.row_idx, c.col_idx, c.x, c.y, c.width, c.height,
                                           c.valid_count, s.meta
                                    FROM grid_cells c JOIN grids g ON c.grid_id=g.id
                                    LEFT JOIN scenes s ON s.id=c.tile_id WHERE c.tile_id=?""", (tile_id,)).fetchone()
                if not row:
                    return db.execute("SELECT 1 FROM scenes WHERE id=?", (tile_id,)).fetchone() is not None
            raw, r, c, x, y, w, h, count, existing = row
            require(count > 0, "此格全部为无效像元，请选择其他图块。")
            meta = json.loads(raw)
            source = self._source(meta)

            def same_cell(raw_scene):
                candidate = json.loads(raw_scene)
                require(candidate.get("grid_id") == meta["id"] and candidate.get("window") == [x,y,w,h]
                        and candidate.get("source_sha256") == meta["source_sha256"], "整景图块编号被其他数据占用。")
                return True

            if existing is not None:
                return same_cell(existing)
            with tempfile.TemporaryDirectory(dir=self.tiles, prefix=".cut-") as tmp:
                staged = Path(tmp) / "tile.tif"
                options = dict(x=x, y=y, width=w, height=h, bands=meta["bands"], stretch=meta["stretch"])
                chip = make_tile(source, staged, options)
                self._source(meta)
                with geotiff(staged) as dataset:
                    require(np.count_nonzero(dataset.read_masks(1)) == count, "图块有效像元数量与整景索引不符。")
                chip.update(id=tile_id, grid_id=meta["id"], row_idx=r, col_idx=c,
                            title=f"第 {r+1} 行 · 第 {c+1} 列", group=meta["group"], size=meta["size"],
                            practice=meta["practice"] or self.is_practice_source(source, digest=meta["source_sha256"], chip=staged),
                            source_name=meta["source_name"], source_sha256=meta["source_sha256"],
                            file_sha256=_digest(staged))

                def reserve(db):
                    check = db.execute("SELECT meta FROM scenes WHERE id=?", (tile_id,)).fetchone()
                    if check:
                        same_cell(check[0])
                        return False
                    db.execute("INSERT INTO scenes (id,meta) VALUES (?,?)", (tile_id, json.dumps(chip)))
                    return True

                self._publish(staged, self.tiles / (tile_id + ".tif"), reserve)
            return True
