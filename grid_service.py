"""Whole-scene navigation and revision-aware review. No AI or external requests."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
import threading
import time
import uuid

import numpy as np
from flask import abort, jsonify, request, send_file

from exporter import validate_arrays
from grid_export import write_batch
from imagery import identifier, require


class GridService:
    def __init__(self, store, database):
        self.store = store
        self.database = database
        # The old drafts table is untouched. Edits invalidate the review in the same transaction.
        with database() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS grid_marks (
                    tile_id TEXT, actor TEXT, revision INTEGER NOT NULL,
                    unresolved INTEGER NOT NULL, labeled INTEGER NOT NULL,
                    reviewer TEXT, reviewed_at TEXT, PRIMARY KEY(tile_id, actor));
            """)

    @staticmethod
    def saved(db, tile_id, user, rev, state, labels):
        unresolved = sum(not it["resolved"] for it in state["issues"])
        labeled = int(np.count_nonzero(labels <= 5))
        db.execute("""INSERT OR REPLACE INTO grid_marks
            (tile_id, actor, revision, unresolved, labeled) VALUES (?,?,?,?,?)""",
                   (tile_id, user, rev, unresolved, labeled))

    def catalog(self, user):
        with self.database() as db:
            rows = db.execute("""
                SELECT g.meta, count(d.id), count(m.reviewed_at),
                    (SELECT tile_id FROM grid_cells WHERE grid_id=g.id AND valid_count>0
                     ORDER BY row_idx,col_idx LIMIT 1)
                FROM grids g JOIN grid_cells c ON g.id=c.grid_id
                LEFT JOIN drafts d ON d.id=c.tile_id AND d.actor=?
                LEFT JOIN grid_marks m ON m.tile_id=c.tile_id AND m.actor=d.actor AND m.revision=d.revision
                GROUP BY g.id ORDER BY g.rowid DESC""", (user,)).fetchall()
        return [dict(json.loads(meta), saved_count=n, reviewed_count=approved, first_id=first)
                for meta, n, approved, first in rows]

    def cells(self, gid, user):
        with self.database() as db:
            rows = db.execute("""
                SELECT c.tile_id,c.row_idx,c.col_idx,c.x,c.y,c.width,c.height,c.valid_count,
                       d.revision,d.pending,m.unresolved,m.labeled,m.reviewer,m.reviewed_at
                FROM grid_cells c
                LEFT JOIN drafts d ON d.id=c.tile_id AND d.actor=?
                LEFT JOIN grid_marks m ON m.tile_id=c.tile_id AND m.actor=d.actor AND m.revision=d.revision
                WHERE c.grid_id=? ORDER BY c.row_idx,c.col_idx""", (user, gid)).fetchall()
        result = []
        for tile, row, col, x, y, w, h, valid, rev, pending, issues, labeled, reviewer, at in rows:
            pending = valid if pending is None else pending
            if not valid:
                status = "empty"
            elif issues or (not pending and labeled == 0):
                status = "flagged"
            elif at and not pending:
                status = "reviewed"
            elif not pending:
                status = "ready"
            elif pending < valid:
                status = "active"
            else:
                status = "todo"
            cell = dict(id=tile, row_idx=row, col_idx=col, x=x, y=y, width=w, height=h,
                        valid_count=valid, status=status, revision=rev or 0, pending=pending,
                        unresolved=issues or 0)
            if status == "reviewed":
                cell["review"] = dict(revision=rev, reviewer=reviewer, reviewed_at=at)
            result.append(cell)
        return result

    def sign(self, key, user, body, current):
        require(body.get("confirmed") is True, "请先人工核对本图块。")
        reviewer = identifier(body.get("reviewer", user), "核对人代号")
        _, meta, valid, revision, state, labels, reasons = current(key)
        require(meta.get("grid_id"), "此操作仅用于整景网格图块。")
        require(revision and type(body.get("revision")) is int and revision == body["revision"],
                "请先保存当前版本并刷新。")
        validate_arrays(labels, reasons, valid)
        require(not np.any(labels == 254), "仍有未标像元，不能通过核对。")
        require(np.any(labels <= 5), "整幅为忽略，不能通过核对。")
        require(all(q["resolved"] for q in state["issues"]), "请先解决图中的复核疑点。")
        at = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.database() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT revision FROM drafts WHERE id=? AND actor=?", (key, user)).fetchone()
            if not row or row[0] != revision:
                abort(409, "草稿已更新，请刷新并重新核对。")
            self.saved(db, key, user, revision, state, labels)
            db.execute("UPDATE grid_marks SET reviewer=?, reviewed_at=? WHERE tile_id=? AND actor=?",
                       (reviewer, at, key, user))
        return dict(revision=revision, reviewer=reviewer, reviewed_at=at)

    def select(self, gid, user, body):
        mode, requested = body.get("mode"), body.get("tiles")
        require(mode in ("draft","training","images"), "请选择原图切片、完整包或草稿包。")
        require(isinstance(requested, list) and requested, "没有可批量导出的已保存图块。")
        index = {c["id"]:c for c in self.cells(gid, user)}
        require(len(requested) <= len(index), "导出数量超出整景范围。")
        selected, seen = [], set()
        for item in requested:
            require(isinstance(item, dict), "图块清单格式有误。")
            key = identifier(item.get("id"))
            require(key in index and key not in seen, "图块重复或不属于此景。")
            seen.add(key)
            cell = index[key]
            if mode == "images":
                require(cell["valid_count"] > 0, "不能裁出全无效图块。")
                # Actual bounds come exclusively from the persisted grid, never from client input.
                selected.append({k: cell[k] for k in ("id", "row_idx", "col_idx", "x", "y",
                                                       "width", "height", "valid_count")})
                continue
            require(cell["valid_count"] and cell["revision"] and type(item.get("revision")) is int
                    and cell["revision"] == item["revision"], f"{key} 未保存或版本已变化，请刷新总览。")
            dest = dict(id=key, revision=cell["revision"])
            if mode == "training":
                require(cell["status"] == "reviewed", f"{key} 尚未核对当前版本。")
                dest["review"] = cell["review"]
            selected.append(dest)
        return selected

    def register_routes(self, app, actor, current, staged, release, exports):
        store = self.store
        jobs = {}
        lock = threading.Lock()

        @app.post("/api/import/<token>/grid")
        def import_grid(token):
            path = staged(token)
            name = path.with_suffix(".name").read_text(encoding="utf-8")
            grid = store.register(path, name, request.get_json())
            release(token)
            with self.database() as db:
                first = db.execute("""SELECT tile_id FROM grid_cells WHERE grid_id=? AND valid_count>0
                                      ORDER BY row_idx,col_idx LIMIT 1""", (grid["id"],)).fetchone()[0]
            return jsonify(grid=grid, first_id=first)

        @app.get("/api/grids/<gid>")
        def grid_detail(gid):
            grid = store.info(gid)
            cells = self.cells(gid, actor())
            counts = Counter(c["status"] for c in cells)
            return jsonify(grid=grid, cells=cells, counts=counts)

        @app.get("/api/grids/<gid>/overview")
        def grid_overview(gid):
            return send_file(store.overview(gid), mimetype="image/png")

        @app.post("/api/tile/<key>/review")
        def review_tile(key):
            return jsonify(review=self.sign(key, actor(), request.get_json(), current))

        @app.post("/api/grids/<gid>/export")
        def batch_export(gid):
            user, body = actor(), request.get_json()
            grid = store.info(gid)
            shapefile = body.get("shapefile", False)
            require(type(shapefile) is bool, "Shapefile 选项须为布尔值。")
            require(not shapefile or body.get("mode") != "images", "仅导出原图时没有标注可生成 Shapefile。")
            items = self.select(gid, user, body)
            token = uuid.uuid4().hex
            with lock:
                for jid in list(jobs):
                    if time.monotonic() - jobs[jid].get("end", time.monotonic()) > 3600:
                        del jobs[jid]
                if any(j["status"]=="running" and j["actor"]==user for j in jobs.values()):
                    abort(409, "该标注员已有批次正在导出，未重复开始。")
                job = jobs[token] = dict(actor=user, grid_id=gid, status="running",
                                         total=len(items), done=0, mode=body["mode"])

            def worker():
                # No use of Flask's request-local actor from the background thread.
                positions = {item["id"]: i for i, item in enumerate(items)}

                def read(tile):
                    with lock:
                        job.update(done=positions[tile], tile=tile)
                    if body["mode"] == "images":
                        return store.source_path(gid)
                    return current(tile, user)

                try:
                    result = write_batch(exports, grid, user, items, read, mode=body["mode"], shapefile=shapefile)
                    with lock:
                        job.update(status="complete", done=len(items), result=result)
                except Exception as exc:
                    app.logger.exception("整景批次打包失败")
                    with lock:
                        job.update(status="failed", error=str(exc) if isinstance(exc, ValueError)
                                   else "打包失败，请检查磁盘空间与文件权限。")
                finally:
                    with lock:
                        job["end"] = time.monotonic()

            threading.Thread(target=worker, daemon=True, name="grid-export-"+token[:8]).start()
            return jsonify(job_id=token, total=len(items)), 202

        @app.get("/api/grid-jobs/<token>")
        def batch_status(token):
            with lock:
                job = jobs.get(token)
                if job is None or actor() != job["actor"]:
                    abort(404,"批次不存在或已过期，请在本机 exports 目录检查。")
                return jsonify({k:v for k,v in job.items() if k != "end"})
