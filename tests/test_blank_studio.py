"""Exercise blank startup and GeoTIFF import with generated pixels and no AI model."""
from io import BytesIO
import numpy as np
import rasterio
from rasterio.io import MemoryFile
from rasterio.transform import from_origin
from server import create_app


def test_blank_studio_import(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    headers = {"X-GeoLabel": "1"}
    assert client.get("/").status_code == 200
    assert client.get("/api/studio").get_json()["tiles"] == []
    y, x = np.indices((64, 64))
    pixels = np.stack([4*x, 4*y, (x + y) * 2]).astype("uint8")
    with MemoryFile() as buf:
        with buf.open(driver="GTiff", height=64, width=64, count=3, dtype="uint8",
                      crs="EPSG:3857", transform=from_origin(100, 200, 1, 1)) as dst:
            dst.write(pixels)
        data = {"file": (BytesIO(buf.read()), "generated.tif")}
        response = client.post("/api/import", data=data, headers=headers)
    assert response.status_code == 200
    token = response.get_json()["token"]
    url = f"/api/import/{token}"
    assert client.get(f"{url}/preview?bands=1,2,3").mimetype == "image/png"
    body = dict(id="DEMO", practice=True, x=8, y=8, width=32, height=32, bands=[1,2,3])
    response = client.post(f"{url}/commit", json=body, headers=headers)
    assert response.status_code == 200
    meta = response.get_json()["meta"]
    assert meta["valid_count"] == 1024 and meta["practice"]
    assert client.get("/api/tile/DEMO/rgb").mimetype == "image/png"
    assert client.get("/api/studio").get_json()["tiles"][0]["id"] == "DEMO"
    with rasterio.open(tmp_path / "data" / "tiles" / "DEMO.tif") as tile:
        np.testing.assert_array_equal(tile.read(), pixels[:,8:40,8:40])
