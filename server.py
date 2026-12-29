"""Single-machine annotation service: local-only, atomic draft revisions and immutable exports."""
import argparse
import base64
from contextlib import contextmanager
from functools import lru_cache
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
import webbrowser
import zlib

from flask import Flask, jsonify, request, send_file, Response, abort
import numpy as np
from werkzeug.exceptions import HTTPException
from waitress import serve

import assistant_model
from imagery import (geotiff, describe, png, rgb_image,
                     identifier, require, make_tile, fingerprint)
from exporter import validate_arrays
from geolocation import locate
from grid_store import GridStore
from grid_service import GridService
from grid_export import write_bundle
from compare import compare_masks
from vlm_service import register_vlm

ROOT = Path(__file__).resolve().parent
MAX_UPLOAD = 1024**3
KEY = re.compile(r"[a-f0-9]{32}")


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def pack(a):
    return base64.b64encode(a.tobytes()).decode("ascii")


def unpack(s, shape):
    require(isinstance(s, str), "没有标签数据。")
    data = np.frombuffer(base64.b64decode(s, validate=True), dtype=np.uint8)
    require(data.size == shape[0] * shape[1], "像素数量与当前影像不一致。")
    return data.reshape(shape)


def document(body, shape, user):
    require(isinstance(body, dict), "需要标注记录。")
    state = dict(annotator=user, version=identifier(body.get("version"), "版本"))
    language = body.get("language", {})
    require(isinstance(language, dict), "图文记录格式错误。")
    if language:
        pairs = {}
        for field in ("caption", "question", "answer", "evidence"):
            text = language.get(field, "")
            require(isinstance(text, str) and len(text) <= 2000 and "\x00" not in text, "单个图文字段限 2000 字。")
            pairs[field] = text.strip()
        require(bool(pairs["question"]) == bool(pairs["answer"]), "问题与回答必须成对填写。")
        require(not pairs["evidence"] or pairs["caption"] or pairs["question"], "请同时填写描述或问答。")
        if any(pairs.values()):
            state["language"] = pairs
    for key in ("issues", "prompts", "history"):
        values = body.get(key, [])
        require(isinstance(values, list) and len(values) <= 10000, "记录过多或格式错误。")
        state[key] = values
        for v in values:
            require(isinstance(v, dict), "记录必须为对象。")
            if key == "history":
                continue
            require(all(type(v.get(a)) is int and 0 <= v[a] < lim
                        for a, lim in zip(("x", "y"), reversed(shape))), "点位超出图幅。")
            if key == "issues":
                identifier(v.get("issue_id"), "疑点号")
                require(isinstance(v.get("question"), str) and 0 < len(v["question"].strip()) <= 500
                        and type(v.get("resolved")) is bool, "疑点记录不完整。")
            else:
                identifier(v.get("object_id"), "对象号")
                require(v.get("prompt") in ("pos", "neg"), "提示类型错误。")
    require(len({i["issue_id"] for i in state["issues"]}) == len(state["issues"]), "疑点编号重复。")
    require(len(json.dumps(state)) < 4_000_000, "标注记录超出单图块容量。")
    return state


def create_app(home=None):
    app = Flask(__name__, static_folder=str(ROOT / "static"))
    app.config.update(MAX_CONTENT_LENGTH=MAX_UPLOAD + 1024**2, TRUSTED_HOSTS=["127.0.0.1", "localhost"])
    home = Path(home or ROOT)
    data, work, exports = home / "data", home / "work" / "uploads", home / "exports"
    for d in (data / "tiles", work, exports):
        d.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def database():
        db = sqlite3.connect(data / "studio.sqlite3", timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    with database() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS scenes (id TEXT PRIMARY KEY, meta TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS drafts (
              id TEXT, actor TEXT, revision INTEGER NOT NULL, changed TEXT NOT NULL,
              pending INTEGER NOT NULL, state TEXT NOT NULL, pixels BLOB NOT NULL,
              PRIMARY KEY (id, actor), FOREIGN KEY(id) REFERENCES scenes(id));
        """)

    store = GridStore(data, database)
    grids = GridService(store, database)

    @app.before_request
    def local_request():
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("Origin")
            if request.headers.get("X-GeoLabel") != "1" or (origin and origin != request.host_url.rstrip("/")):
                abort(403, "只接受本机标注页面的请求。")
            if request.is_json:
                require(isinstance(request.get_json(), dict), "请求内容必须是一个 JSON 对象。")

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; "
            "frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(Exception)
    def error(exc):
        if isinstance(exc, HTTPException):
            return jsonify(error="单个文件最大 1 GiB。" if exc.code == 413 else exc.description), exc.code
        if isinstance(exc, (ValueError, KeyError)):
            return jsonify(error=str(exc)), 400
        app.logger.exception("请求处理失败")
        return jsonify(error="本机处理失败，请检查可用磁盘、图像格式和运行日志。"), 500

    @lru_cache(maxsize=32)
    def location_digest(path, signature):
        # Only hover lookups reuse a digest while the file is unchanged.
        # Drafts, opening a tile and exporting always re-read the original.
        return file_digest(path)

    def scene(key, *, lookup=False):
        if not store.materialize(key):
            abort(404, "没有找到该影像。")
        with database() as db:
            row = db.execute("SELECT meta FROM scenes WHERE id=?", (key,)).fetchone()
        if not row:
            abort(404, "没有找到该影像。")
        path = data / "tiles" / (key + ".tif")
        require(path.is_file(), "找不到已登记的影像副本。请还原原文件，不要用其他同名影像替换。")
        meta = json.loads(row[0])
        if "file_sha256" in meta:
            if lookup:
                s = path.stat()
                digest = location_digest(path, (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns))
            else:
                digest = file_digest(path)
            require(digest == meta["file_sha256"], "影像副本已被修改，不能与旧标注混用，请还原原文件。")
        with geotiff(path) as src:
            require(src.shape == (meta["height"], meta["width"]) and list(src.transform.to_gdal()) == meta["grid"]
                    and describe(src)["crs"] == meta["crs"], "图块网格或坐标系已变化，请还原原文件。")
            if "file_sha256" not in meta:
                require(fingerprint(src) == meta["pixel_id"], "图块原始像素已变化，请还原原文件。")
        return path, meta

    def actor():
        return identifier(request.args.get("actor", "A"), "标注员代号")

    def current(key, user=None):
        path, meta = scene(key)
        if user is None:
            user = actor()
        with geotiff(path) as src:
            valid = src.read_masks(1) != 0
        with database() as db:
            row = db.execute("SELECT revision,state,pixels FROM drafts WHERE id=? AND actor=?",
                             (key, user)).fetchone()
        if row:
            rev, doc, blob = row
            state = json.loads(doc)
            labels, reasons = np.frombuffer(zlib.decompress(blob), "uint8").reshape(2, *valid.shape)
        else:
            rev, state = 0, document({"version": "v01"}, valid.shape, user)
            labels = np.where(valid, 254, 255).astype("uint8")
            reasons = np.where(valid, 0, 3).astype("uint8")
        return path, meta, valid, rev, state, labels, reasons

    register_vlm(app, database, actor, current)

    @app.get("/")
    def homepage():
        return app.send_static_file("index.html")

    @app.get("/api/studio")
    def studio():
        user = actor()
        with database() as db:
            rows = db.execute("""SELECT s.meta,d.pending,d.revision FROM scenes s LEFT JOIN drafts d
                               ON s.id=d.id AND d.actor=? LEFT JOIN grid_cells c ON c.tile_id=s.id
                               WHERE c.tile_id IS NULL ORDER BY s.rowid""", (user,)).fetchall()
            located = db.execute("SELECT grid_id FROM grid_cells WHERE tile_id=? AND valid_count>0",
                                 (request.args.get("locate",""),)).fetchone()
        return jsonify(tiles=[dict(json.loads(m), pending=n, revision=r or 0) for m,n,r in rows],
                       grids=grids.catalog(user), grid_api=1, geo_api=1, located=located[0] if located else None,
                       model=assistant_model.status(), format_version="1.0")

    @app.get("/api/tile/<key>/rgb")
    def preview(key):
        path, meta = scene(key)
        with geotiff(path) as src:
            rgb = rgb_image(src, meta["bands"], meta["stretch"], 144 if "thumb" in request.args else None)
        return Response(png(rgb), mimetype="image/png")

    @app.get("/api/tile/<key>")
    def get_tile(key):
        _, meta, valid, rev, state, labels, reasons = current(key)
        with database() as db:
            has_candidate = db.execute("SELECT 1 FROM suggestions WHERE tile=? AND actor=? AND identity=?",
                                       (key, actor(), meta["pixel_id"])).fetchone() is not None
        return jsonify(meta=meta, state=state, revision=rev, valid=pack(valid), has_candidate=has_candidate,
                       labels=pack(labels), reasons=pack(reasons))

    @app.post("/api/tile/<key>/locate")
    @app.post("/api/grids/<gid>/locate")
    def geolocate(key=None, gid=None):
        body = request.get_json()
        if gid is not None:
            path, meta = store.source_path(gid), store.info(gid)
        else:
            path, meta = scene(key, lookup=True)
        with geotiff(path) as src:
            point = locate(src, body.get("mode"), body.get("x"), body.get("y"))
        col, row = point["col"], point["row"]
        if gid is not None:
            c, x = divmod(col, meta["size"])
            r, y = divmod(row, meta["size"])
            point.update(row_idx=r, col_idx=c, tile_col=x, tile_row=y)
        else:
            x0, y0 = meta["window"][:2]
            point.update(source_col=col + x0, source_row=row + y0)
        return jsonify(point)

    @app.post("/api/tile/<key>/restore")
    @app.put("/api/tile/<key>")
    def save(key):
        path, meta = scene(key)
        user, body = actor(), request.get_json()
        restore = request.method == "POST"
        if restore:
            old = body.get("meta")
            require(isinstance(old, dict) and all(old.get(k) == meta.get(k) for k in (
                    "id", "grid", "width", "height", "crs", "pixel_id", "practice", "bands", "stretch")),
                    "备份与当前图块的原始网格、影像、用途或显示方案不匹配。")
        with geotiff(path) as src:
            valid = src.read_masks(1) != 0
        labels, reasons = [unpack(body[k], valid.shape) for k in ("labels", "reasons")]
        validate_arrays(labels, reasons, valid)
        state = document(body["state"], valid.shape, user)
        pending = int(np.count_nonzero(labels == 254))
        blob = zlib.compress(labels.tobytes() + reasons.tobytes(), 3)
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT revision FROM drafts WHERE id=? AND actor=?", (key, user)).fetchone()
            rev = row[0] if row else 0
            if restore and rev:
                abort(409, "此代号已有标注，请用一个全新的代号恢复，不覆盖已有成果。")
            if not restore and body["revision"] != rev:
                abort(409, "其他窗口已保存更新。当前操作未覆盖它，请先下载本窗口备份，再刷新。")
            db.execute("INSERT OR REPLACE INTO drafts VALUES (?,?,?,?,?,?,?)",
                       (key, user, rev+1, datetime.now().isoformat(), pending, json.dumps(state), blob))
            if meta.get("grid_id"):
                grids.saved(db, key, user, rev+1, state, labels)
        return jsonify(revision=rev+1, pending=pending)

    @app.post("/api/tile/<key>/compare")
    def compare(key):
        path, meta = scene(key)
        who = actor()
        other = identifier(request.get_json().get("other"), "另一位标注员代号")
        require(who != other, "请选择另一位标注员。")
        with database() as db:
            rows = db.execute("SELECT actor,revision,state,pixels FROM drafts WHERE id=? AND actor IN (?,?)",
                              (key, who, other)).fetchall()
        require(len(rows) == 2, "这两位标注员尚未分别保存本图块。")
        rows = {u: (rev, json.loads(doc), blob) for u, rev, doc, blob in rows}
        require(request.get_json().get("revision") == rows[who][0], "当前草稿已有更新，请先刷新。")
        with geotiff(path) as src:
            valid = src.read_masks(1) != 0
        masks, versions = [], []
        for operator in (who, other):
            rev, doc, blob = rows[operator]
            pixels, reasons = np.frombuffer(zlib.decompress(blob), "uint8").reshape(2, *valid.shape)
            validate_arrays(pixels, reasons, valid)
            require(not (pixels == 254).any(), "两份标注均须完成全图覆盖，未完成前不显示分歧。")
            masks.append(pixels)
            versions.append(dict(actor=operator, revision=rev, version=doc["version"]))
        a, b = masks
        report = compare_masks(a, b)
        report.update(tile_id=key, versions=versions, practice=meta["practice"],
                      pixel_id=meta["pixel_id"], boundary_tolerance_px=2,
                      classes=["水体", "林木", "草地", "人工地表", "耕地", "裸地"])
        diff = np.where((a == 255) != (b == 255), 2, a != b).astype("uint8")
        return jsonify(report=report, diff=pack(diff))

    @app.post("/api/tile/<key>/predict")
    def predict(key):
        path, meta = scene(key)
        points = request.get_json()["points"]
        require(isinstance(points, list) and 1 <= len(points) <= 64, "请添加 1–64 个提示点。")
        with geotiff(path) as src:
            valid = src.read_masks(1) != 0
            for point in points:
                require(isinstance(point, dict) and all(type(point.get(k)) is int for k in ("x", "y"))
                        and 0 <= point["x"] < src.width and 0 <= point["y"] < src.height
                        and valid[point["y"], point["x"]] and point.get("prompt") in ("pos","neg"),
                        "请在有效区域内添加正负提示点。")
            require(any(p["prompt"] == "pos" for p in points), "请先添加一个正点。")
            rgb = rgb_image(src, meta["bands"], meta["stretch"])
        predicted = assistant_model.predict(rgb, points)
        require(predicted.dtype == bool and predicted.shape == valid.shape, "模型结果与影像网格不一致。")
        mask = predicted & valid
        require(mask.any(), "没有找到候选区域，请调整提示点。")
        return jsonify(mask=pack(mask), count=int(mask.sum()), model=assistant_model.status()["name"])

    def staged(token):
        require(isinstance(token, str) and KEY.fullmatch(token), "导入标识不正确。")
        path = work / (token + ".tif")
        require(path.is_file(), "导入缓存已过期，请重新选择影像。")
        return path

    @app.post("/api/import")
    def upload():
        for entry in work.glob("*.tif"):
            if KEY.fullmatch(entry.stem) and time.time() - entry.stat().st_mtime > 3600:
                entry.unlink(missing_ok=True)
                entry.with_suffix(".name").unlink(missing_ok=True)
        token = uuid.uuid4().hex
        path = work / (token + ".tif")
        try:
            file = request.files["file"]
            file.save(path)
            require(path.stat().st_size <= MAX_UPLOAD, "单个文件最大 1 GiB。")
            with geotiff(path) as src:
                meta = describe(src)
            name = Path(file.filename or "tile.tif").name[:180]
            (path.with_suffix(".name")).write_text(name, encoding="utf-8")
            return jsonify(meta=meta, token=token, name=name,
                           suggested=re.sub(r"[^\w-]", "_", Path(name).stem)[:36] or "tile")
        except Exception:
            path.unlink(missing_ok=True)
            path.with_suffix(".name").unlink(missing_ok=True)
            raise

    @app.get("/api/import/<token>/preview")
    def overview(token):
        with geotiff(staged(token)) as src:
            img = rgb_image(src, [int(b) for b in request.args["bands"].split(",")],
                            request.args.get("stretch") == "1", 1024)
        return Response(png(img), mimetype="image/png")

    @app.delete("/api/import/<token>")
    def release(token):
        path = staged(token)
        path.unlink(missing_ok=True)
        path.with_suffix(".name").unlink(missing_ok=True)
        return jsonify(ok=True)

    grids.register_routes(app, actor, current, staged, release, exports)

    @app.post("/api/import/<token>/commit")
    def commit(token):
        path = staged(token)
        body = request.get_json()
        key = identifier(body.get("id"))
        tile = data / "tiles" / (key + ".tif")
        source_name = path.with_suffix(".name").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            chip = Path(tmp) / "tile.tif"
            meta = make_tile(path, chip, body)
            require(type(body.get("practice", False)) is bool, "练习选项必须为布尔值。")
            practice = body.get("practice", False) or store.is_practice_source(path, chip=chip)
            meta.update(id=key, file_sha256=file_digest(chip), title=body.get("title", "")[:64] or "导入影像",
                        source_name=source_name, group=str(body.get("group", ""))[:100], practice=practice)
            with database() as db:
                db.execute("BEGIN IMMEDIATE")
                require(not tile.exists() and key.casefold() not in {r[0].casefold()
                        for r in db.execute("SELECT id FROM scenes UNION ALL SELECT id FROM grids "
                                            "UNION ALL SELECT tile_id FROM grid_cells")}, "图块编号已存在，请更换编号。")
                chip.rename(tile)
                db.execute("INSERT INTO scenes VALUES (?,?)", (key, json.dumps(meta)))
        release(token)
        return jsonify(meta=meta)

    @app.post("/api/tile/<key>/export")
    def export(key):
        snapshot = current(key)
        _, meta, _, rev, state, _, _ = snapshot
        body = request.get_json()
        require(body.get("revision") == rev, "本机草稿已变化，请重新核对再导出。")
        require(body.get("mode") in ("draft", "training"), "请选择导出类型。")
        shapefile = body.get("shapefile", False)
        require(type(shapefile) is bool, "Shapefile 选项须为布尔值。")
        full = body["mode"] == "training"
        review = None
        if full and meta.get("grid_id"):
            review = grids.select(meta["grid_id"], actor(), dict(
                mode="training", tiles=[dict(id=key, revision=rev)]))[0]["review"]
        session = uuid.uuid4().hex
        tag = ("practice" if meta["practice"] else "dataset") if full else "draft"
        filename = f"{key}_{actor()}_{state['version']}_{tag}_{session[:8]}"
        with tempfile.TemporaryDirectory(dir=exports) as tmp:
            stage = Path(tmp) / filename
            stage.mkdir()
            report = write_bundle(stage, key, snapshot, full, review=review, shapefile=shapefile)
            archive = shutil.make_archive(str(stage), "zip", stage)
            Path(archive).rename(exports / (filename + ".zip"))
        return jsonify(filename=filename + ".zip", report=report)

    @app.get("/api/download/<filename>")
    def download(filename):
        require(re.fullmatch(r"[\w-]+_[a-f0-9]{8}\.zip", filename), "无效的导出文件名。")
        path = exports / filename
        if not path.is_file():
            abort(404)
        return send_file(path, as_attachment=True, download_name=filename)

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="GeoLabel Studio · 地景智标")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    if args.open:
        # Keep older sessions alive so unsaved edits can be committed before switching.
        import socket
        import urllib.request
        free = []
        for port in dict.fromkeys((args.port, 8766, 8767)):
            url = f"http://127.0.0.1:{port}/"
            with socket.socket() as test:
                test.settimeout(0.5)
                if test.connect_ex(("127.0.0.1", port)) != 0:
                    free.append(port)
                    continue
            try:
                with urllib.request.urlopen(url + "api/studio", timeout=3) as r:
                    if json.load(r).get("geo_api") == 1:
                        webbrowser.open(url)
                        raise SystemExit()
            except (OSError, ValueError, AttributeError):
                pass
        if not free:
            raise SystemExit("Port busy. Run server.py --port 8768 --open.")
        args.port = free[0]
    url = f"http://127.0.0.1:{args.port}/"
    app = create_app()
    print(f"GeoLabel Studio   {url}   [Ctrl+C to stop]", flush=True)
    if args.open:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    serve(app, host="127.0.0.1", port=args.port, threads=5,
          max_request_body_size=MAX_UPLOAD + 2*1024**2, channel_timeout=300)
