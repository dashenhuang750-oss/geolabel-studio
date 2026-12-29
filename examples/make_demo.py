"""Create a synthetic, RGB GeoTIFF for a local GeoLabel Studio practice session."""

from pathlib import Path
import numpy as np
from rasterio.io import MemoryFile
from rasterio.transform import from_origin


def create_demo():
    """Return a 512 × 512 landscape with a river, fields, woods, a road and roofs."""
    y, x = np.indices((512, 512))
    rgb = np.empty((512, 512, 3), dtype=np.int16)
    rgb[:] = (146, 175, 96)
    fields = (x < 200) & (y > 170)
    ridges = (x + 2 * y) % 13
    rgb[fields] = (204, 181, 101)
    rgb[fields & (ridges < 3)] = (176, 146, 72)
    woods = (x - 408) ** 2 + (y - 82) ** 2 < 140 ** 2
    rgb[woods] = (48, 108, 74)
    rng = np.random.default_rng(42)
    rgb[woods] += rng.integers(-27, 28, size=(int(woods.sum()), 1))
    rgb[(x - 78) ** 2 + (y - 85) ** 2 < 53 ** 2] = (196, 145, 105)
    channel = np.abs(x - 225 - 43 * np.sin(y / 55))
    rgb[channel < 35] = (218, 201, 148)
    rgb[channel < 29] = (53, 126, 150)
    road = np.abs(y - 196 - 0.18 * x)
    rgb[road < 10] = (105, 102, 96)
    rgb[road < 7] = (192, 192, 183)
    for row in range(3):
        for col in range(4):
            x0, y0 = 317 + col * 47, 317 + row * 51
            rgb[y0+4:y0+32, x0+4:x0+38] = (76, 81, 68)
            rgb[y0:y0+28, x0:x0+34] = (183, 86, 64)
            rgb[y0:y0+13, x0:x0+34] = (216, 117, 89)
    rgb += rng.integers(-5, 6, size=rgb.shape)
    with MemoryFile() as buf:
        with buf.open(driver="GTiff", width=512, height=512, count=3, dtype="uint8",
                      crs="EPSG:3857", transform=from_origin(0, 512, 1, 1),
                      photometric="RGB", compress="deflate") as dst:
            dst.write(rgb.astype("uint8").transpose(2, 0, 1))
            dst.update_tags(description="Synthetic practice image. No real location.")
        return buf.read()


if __name__ == "__main__":
    path = Path(__file__).resolve().parent / "practice.tif"
    try:
        with path.open("xb") as output:
            output.write(create_demo())
    except FileExistsError:
        raise SystemExit(f"{path} already exists. No files were overwritten.")
    print(path)
