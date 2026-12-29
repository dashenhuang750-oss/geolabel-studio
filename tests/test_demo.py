from rasterio.io import MemoryFile

from examples.make_demo import create_demo


def test_synthetic_demo():
    with MemoryFile(create_demo()) as mem, mem.open() as src:
        assert (src.width, src.height, src.count) == (512, 512, 3)
        assert src.crs.to_epsg() == 3857
        assert src.transform.e == -1
        assert src.read().dtype.name == "uint8"
        assert "Synthetic" in src.tags()["description"]
