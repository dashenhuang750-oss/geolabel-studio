"""These fixtures never use production scenes or exports."""
import base64
import csv
import hashlib
import io
import json
from pathlib import Path
import re
from types import SimpleNamespace
from zipfile import ZipFile

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

import grid_export
from grid_export import iter_dataset, write_batch, write_bundle
from training_reader import inspect_bundle, load_tile


@pytest.fixture
def batch(tmp_path):
    out = tmp_path / "exports"
    out.mkdir()
    grid = dict(id="测试景", size=256, width=273, height=20, rows=1, cols=2, total_cells=2, valid_cells=2,
                crs="EPSG:32649", source_sha256="b" * 64, source_name="原景.tif", group="=不能当作公式",
                practice=False, grid=list(from_origin(380000, 3800000, 3.17, 3.19).to_gdal()))
    snaps, picks = {}, []
    for col, width in enumerate((256, 17)):
        tile = f"测试景_r001_c{col+1:03}"
        tr = from_origin(380000+col*256*3.17, 3800000, 3.17, 3.19)
        path = tmp_path / (tile+".tif")
        image = np.arange(4*20*width, dtype="uint16").reshape(4,20,width) + 1
        image[:,0,0] = 0
        with rasterio.open(path,"w",driver="GTiff",width=width,height=20,count=4,dtype="uint16",
                           nodata=0,crs="EPSG:32649",transform=tr) as dst:
            dst.write(image)
        valid = image[0] != 0
        labels = np.where(valid,col,255).astype("uint8")
        reasons = np.where(valid,0,3).astype("uint8")
        meta = dict(id=tile, grid_id=grid["id"], source_name=grid["source_name"], group=grid["group"],
                    source_sha256=grid["source_sha256"], row_idx=0, col_idx=col,
                    window=[col*256,0,width,20], width=width,height=20,practice=False,stretch=True,
                    bands=[4,3,2], grid=list(tr.to_gdal()))
        state = dict(annotator="A",version="v03",prompts=[],issues=[],
                     language={"caption":"测试描述","question":"问题","answer":"回答","evidence":""},
                     history=[{"model":"test-local","changed_pixels":13}])
        rev = col+3
        picks.append(dict(id=tile,revision=rev,review=dict(
            revision=rev,reviewer="复核员",reviewed_at="2026-12-22T13:00:00+08:00")))
        snaps[tile]=(path,meta,valid,rev,state,labels,reasons)
    return SimpleNamespace(out=out, root=tmp_path, grid=grid, selections=picks, snapshots=snaps)


def emit(batch, mode="training"):
    return write_batch(batch.out,batch.grid,"A",batch.selections,batch.snapshots.__getitem__,mode=mode)


def unpack(batch, mode="training"):
    result = emit(batch,mode)
    assert result["count"]==len(batch.selections) and result["practice"] is batch.grid["practice"]
    assert re.fullmatch(r"[\w-]+_[a-f0-9]{8}\.zip",result["filename"])
    folder = batch.root / ("unpacked_"+mode)
    with ZipFile(batch.out / result["filename"]) as z:
        assert z.testzip() is None
        assert {"index.csv","manifest.json"}<=set(z.namelist())
        assert len(z.namelist()) == len(set(z.namelist()))
        z.extractall(folder)
    return folder,json.loads((folder/"manifest.json").read_text(encoding="utf-8"))


def test_training_grid_roundtrip_with_ragged_edge_and_human_text(batch):
    root, manifest = unpack(batch)
    assert manifest["format_version"] == "geolabel.grid.v1"
    assert manifest["count"] == 2 and manifest["grid"]["source_sha256"] == batch.grid["source_sha256"]
    assert manifest["training_eligible"] and manifest["grid"]["group"]==batch.grid["group"]
    data=(root/"index.csv").read_bytes()
    assert data.startswith(b"\xef\xbb\xbf")
    rows=list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    assert len(rows)==2 and rows[0]["group"].startswith("'=")
    assert rows[1]["x"]=="256" and rows[1]["width"]=="17" and rows[1]["height"]=="20"
    records=list(iter_dataset(root))
    assert len(records)==2
    for i, (x,y,m) in enumerate(records):
        tile=m["tile_id"]
        snap=batch.snapshots[tile]
        folder=root/"tiles"/tile
        assert inspect_bundle(folder)["valid_pixels"]==snap[2].sum()
        assert (folder/"images"/(tile+".tif")).read_bytes()==snap[0].read_bytes()
        assert x.dtype==np.uint16 and x.shape==(4,20,(256,17)[i])
        assert y.dtype==np.int64 and np.array_equal(y,snap[5])
        assert m["review"]==batch.selections[i]["review"] and m["review_status"]=="已复核"
        assert m["ai_history"]==snap[4]["history"]
        assert rows[i]["reviewer"]=="复核员"
        assert m["mask_pixels_sha256"]==rows[i]["mask_pixels_sha256"]
        assert rows[i]["manifest_sha256"]==hashlib.sha256((folder/"manifest.json").read_bytes()).hexdigest()
        text=json.loads((folder/"text.jsonl").read_text(encoding="utf8"))
        assert text["caption"]=="测试描述" and text["review_status"]==m["review_status"]


def test_draft_roundtrip_excludes_rasters_and_does_not_claim_review(batch):
    for item in batch.selections:
        item.pop("review")
        snap=batch.snapshots[item["id"]]
        snap[5][2,2]=254
        snap[4]["issues"].append(dict(x=3,y=2,issue_id="Q01",question="未裁决",resolved=False))
    root, m=unpack(batch,"draft")
    assert not m["training_eligible"] and m["mode"]=="draft"
    for r in m["tiles"]:
        tile=r["tile_id"]
        folder=root/r["directory"]
        assert inspect_bundle(folder)["mode"]=="draft"
        assert {f.name for f in folder.iterdir()}=={"draft.json","manifest.json","labels.gpkg","text.jsonl"}
        backup=json.loads((folder/"draft.json").read_text(encoding="utf8"))
        snap=batch.snapshots[tile]
        assert backup["meta"]==snap[1] and backup["state"]==snap[4]
        assert base64.b64decode(backup["labels"])==snap[5].tobytes()
        assert base64.b64decode(backup["reasons"])==snap[6].tobytes()
        assert not r["reviewer"] and r["unlabeled_pixels"]==1
    with pytest.raises(ValueError,match="草稿"):
        next(iter_dataset(root))


def test_practice_kept_at_both_levels(batch):
    batch.grid["practice"]=True
    for snapshot in batch.snapshots.values():
        snapshot[1]["practice"]=True
    root,m=unpack(batch)
    assert m["practice"] and not m["training_eligible"]
    for row in m["tiles"]:
        assert row["practice"] and "教学" in row["review_status"]
        with pytest.raises(ValueError,match="练习"):
            load_tile(root/row["directory"])
    with pytest.raises(ValueError,match="练习"):
        next(iter_dataset(root))


def test_original_single_tile_export_does_not_invent_signoff(batch):
    tile,snap=next(iter(batch.snapshots.items()))
    m=write_bundle(batch.out,tile,snap,True)
    _,_,read=load_tile(batch.out)
    assert "review" not in m and read==m and m["review_status"]=="待人工复核"
    assert m["text"]=="text.jsonl"


@pytest.mark.parametrize("reason",["stale","missing_review","wrong_review","wrong_actor","wrong_grid",
                                  "wrong_hash","wrong_practice","wrong_window","duplicate","unlabeled",
                                  "no_tiles","unsigned","duplicate_cell","unsafe_id","pending_issue"])
def test_failed_second_tile_aborts_entire_publication(batch,reason):
    last=batch.selections[-1]
    snap=batch.snapshots[last["id"]]
    if reason=="stale":
        last["revision"]+=1
    elif reason=="missing_review":
        del last["review"]
    elif reason=="wrong_review":
        last["review"]["revision"]-=1
    elif reason=="unsigned":
        last["review"]["reviewer"]=""
    elif reason=="wrong_actor":
        snap[4]["annotator"]="B"
    elif reason=="wrong_grid":
        snap[1]["grid_id"]="other"
    elif reason=="wrong_practice":
        snap[1]["practice"]=True
    elif reason=="wrong_hash":
        snap[1]["source_sha256"]="f"*64
    elif reason=="wrong_window":
        snap[1]["window"][0]+=1
    elif reason=="duplicate":
        batch.selections.append(last)
    elif reason=="duplicate_cell":
        twin=tuple(batch.snapshots[batch.selections[0]["id"]])
        batch.snapshots[last["id"]]=(twin[0],{**twin[1],"id":last["id"]},twin[2],snap[3],*twin[4:])
    elif reason=="unlabeled":
        snap[5][2,3]=254
    elif reason=="pending_issue":
        snap[4]["issues"].append(dict(x=2,y=2,issue_id="Q1",question="?",resolved=False))
    elif reason=="unsafe_id":
        last["id"]="../tile"
    elif reason=="no_tiles":
        batch.selections.clear()
    with pytest.raises(ValueError):
        emit(batch)
    assert not list(batch.out.iterdir())


@pytest.mark.parametrize("reason", ["path","checksum","foreign_scene","wrong_count","changed_row","duplicate"])
def test_bad_root_manifest_is_rejected(batch, reason):
    root, m=unpack(batch)
    row=m["tiles"][0]
    if reason=="path":
        row["directory"]="../elsewhere"
    elif reason=="checksum":
        row["manifest_sha256"]="0"*64
    elif reason=="foreign_scene":
        m["grid"]["source_sha256"]="a"*64
    elif reason=="wrong_count":
        m["count"]+=1
    elif reason=="changed_row":
        row["reviewer"]="Other"
    elif reason=="duplicate":
        m["tiles"][1]=row
    (root/"manifest.json").write_text(json.dumps(m),encoding="utf8")
    with pytest.raises(ValueError):
        list(iter_dataset(root))


def test_no_overwrite_even_on_collision(batch, monkeypatch):
    monkeypatch.setattr(grid_export.uuid,"uuid4",lambda:SimpleNamespace(hex="12345678"))
    first=emit(batch)
    previous=(batch.out/first["filename"]).read_bytes()
    with pytest.raises(FileExistsError):
        emit(batch)
    assert [f.name for f in batch.out.iterdir()]==[first["filename"]]
    assert (batch.out/first["filename"]).read_bytes()==previous
