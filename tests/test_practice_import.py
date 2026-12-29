"""Local practice flags must survive renamed or cropped re-imports."""
from io import BytesIO

import numpy as np
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from server import create_app


def _raster(offset=0):
    with MemoryFile() as buf:
        with buf.open(driver="GTiff", height=32, width=32, count=1, dtype="uint16",
                      crs="EPSG:3857", transform=from_origin(0, 32, 1, 1)) as dst:
            dst.write(np.arange(1024, dtype=np.uint16).reshape(32, 32) + offset, 1)
        return buf.read()


def _import(client, name, raw, *, grid=False, practice=False, side=32):
    headers = {"X-GeoLabel": "1"}
    upload = client.post("/api/import", data={"file": (BytesIO(raw), name + ".tif")}, headers=headers)
    assert upload.status_code == 200
    url = "/api/import/" + upload.get_json()["token"]
    body = dict(id=name, practice=practice, bands=[1, 1, 1])
    if not grid:
        body.update(x=0, y=0, width=side, height=side)
    response = client.post(url + ("/grid" if grid else "/commit"), json=body, headers=headers)
    assert response.status_code == 200
    return response.get_json()["grid" if grid else "meta"]


def test_practice_chip_protects_renamed_crops_and_containing_grid(tmp_path):
    client = create_app(tmp_path).test_client()
    raw = _raster()
    assert _import(client, "original", raw, practice=True, side=16)["practice"]
    assert _import(client, "cropped", raw, side=8)["practice"]
    assert not _import(client, "unrelated", _raster(1))["practice"]
    client = create_app(tmp_path).test_client()
    grid = _import(client, "renamed", raw, grid=True)
    assert grid["practice"] and grid["practice_forced"]
    assert client.get("/api/tile/renamed_r001_c001").get_json()["meta"]["practice"]


def test_practice_grid_protects_identical_source_reimports(tmp_path):
    client = create_app(tmp_path).test_client()
    raw = _raster()
    assert _import(client, "grid", raw, grid=True, practice=True)["practice"]
    assert _import(client, "copy", raw, grid=True)["practice_forced"]
    assert _import(client, "small", raw, side=8)["practice"]
    assert not _import(client, "different", _raster(1), grid=True)["practice"]
