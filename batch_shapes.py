"""整批 GIS 图层：按块顺序追加，不融合跨块地物，保留 tile_id + gpkg_fid。"""
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import fiona

from exporter import SHAPEFILE_SCHEMAS
from imagery import require

_LIMIT = 2**31 - 1
_PARTS = (".shp", ".shx", ".dbf", ".prj", ".cpg")


def _records(features, digest):
    """对几何和属性做流式对照；FID 由汇总层重新分配，不作为比较项。"""
    for feature in features:
        geom = feature.geometry
        require(geom is not None, "Shapefile 图层含空几何。")
        payload = (geom.type, geom.coordinates, dict(feature.properties))
        digest.update(json.dumps(payload, ensure_ascii=False, allow_nan=False,
                                 sort_keys=True, separators=(",", ":")).encode("utf-8"))
        yield feature


def _parts(path):
    for suffix in _PARTS:
        part = path.with_suffix(suffix)
        require(part.is_file(), f"缺少 Shapefile 配套文件 {part.name}。")
        require(part.stat().st_size <= _LIMIT, f"{part.name} 超出 2 GB，请缩小批次范围。")
    require(path.with_suffix(".cpg").read_text(encoding="ascii").strip().upper() == "UTF-8",
            f"{path.name} 字符编码不是 UTF-8。")


class BatchShapes:
    """仅在关写并逐要素读回核验后，才将三组文件交给批次打包器。"""

    def __init__(self, path):
        self.path = Path(path)
        self.counts = {name: 0 for name in SHAPEFILE_SCHEMAS}
        self._digests = {name: hashlib.sha256() for name in self.counts}
        self._crs = None
        self._layers = {}
        self._stack = ExitStack()

    def __enter__(self):
        require(not self.path.exists() or self.path.is_dir() and not any(self.path.iterdir()),
                "汇总 Shapefile 目录必须为空，已有成果不会覆盖。")
        self._tmp = TemporaryDirectory(dir=self.path.parent)
        self._stage = Path(self._tmp.name)
        return self

    def add(self, folder):
        for name, spec in SHAPEFILE_SCHEMAS.items():
            path = Path(folder) / f"{name}.shp"
            try:
                _parts(path)
                with fiona.open(path) as src:
                    if self._crs is None:
                        self._crs = src.crs
                    require(src.crs and src.crs == self._crs, f"{name} 坐标系与批次不一致。")
                    require(src.schema["geometry"] == spec["geometry"] and
                            src.schema["properties"].keys() == spec["properties"].keys(),
                            f"{name} 几何类型或字段与批次不一致。")
                    if name not in self._layers:
                        # DBF 文本字段以首块实际宽度为起点，GDAL 遇更长文本时自动扩宽。
                        # 避免按所有编号的理论上限为数百万个面重复填充空格。
                        self._layers[name] = self._stack.enter_context(fiona.open(
                            self._stage / path.name, "w", driver="ESRI Shapefile", encoding="UTF-8",
                            crs_wkt=src.crs_wkt, schema=src.schema, **{"2GB_LIMIT": "YES"}))
                    self._layers[name].writerecords(_records(src, self._digests[name]))
                    self.counts[name] += len(src)
            except Exception as exc:
                raise ValueError(f"汇总 {name}.shp 失败，请检查图层或缩小批次范围：{exc}") from exc

    def _verify(self):
        require(self._crs is not None, "没有需要汇总的 Shapefile 图层。")
        for name, count in self.counts.items():
            path = self._stage / f"{name}.shp"
            _parts(path)
            with fiona.open(path) as src:
                require(src.crs == self._crs and set(src.schema["properties"]) ==
                        set(SHAPEFILE_SCHEMAS[name]["properties"]), f"{name} 汇总坐标系或字段不一致。")
                digest = hashlib.sha256()
                rows = sum(1 for _ in _records(src, digest))
                require(rows == len(src) == count and digest.digest() == self._digests[name].digest(),
                        f"{name} 汇总要素数量、坐标或属性回读不一致。")

    def __exit__(self, exc_type, exc, tb):
        try:
            self._stack.close()
            if exc_type is None:
                self._verify()
                self.path.mkdir(exist_ok=True)
                for name in self.counts:
                    for suffix in _PARTS:
                        part = self._stage / (name + suffix)
                        part.rename(self.path / part.name)
        except Exception as error:
            raise ValueError(f"批次 Shapefile 导出失败：{error}") from error
        finally:
            self._tmp.cleanup()
