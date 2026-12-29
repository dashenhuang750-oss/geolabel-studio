"""Prepare the exact pair of PNGs locally; a separate explicit request can send it.
Suggestions live apart from manual labels. Only the editor can apply reviewed pixels.
"""
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
import base64
import hashlib
import json
import os
import secrets
import threading
import time
import zlib

from flask import abort, jsonify, request
import numpy as np
from PIL import Image

from imagery import geotiff, png, require, rgb_image
import vlm_clients as clients
from vlm_protocol import PROTOCOL_VERSION, build_prompt, parse_prediction


@dataclass
class Preview:
    created: float
    owner: tuple
    identity: str
    revision: int
    config: dict
    prompt: str
    images: list[bytes]
    regions: np.ndarray
    target: int


def _config(body):
    provider = body.get("provider")
    item = next((p for p in clients.catalog() if p["id"] == provider), None)
    require(item is not None, "请选择支持的视觉服务。")
    model = body.get("model")
    base = body.get("local_base", "")
    require(isinstance(model, str) and model.strip() and isinstance(base, str), "请填写模型或接入点 ID。")
    require(not base or item["local"], "云端模型只能使用预设的官方地址。")
    endpoint = clients.validate_config(provider, model.strip(), base)
    return dict(provider=provider, model=model.strip(), local_base=base, endpoint=endpoint)


def _credential(config, body):
    item = next(p for p in clients.catalog() if p["id"] == config["provider"])
    key = body.get("api_key", "")
    require(isinstance(key, str), "密钥类型无效。")
    if item["local"]:
        require(not key and body.get("auth") == "local", "回环服务不使用云端密钥。")
        return ""
    if body.get("auth") == "env":
        require(not key, "不能同时使用两种密钥来源。")
        key = os.environ.get(item["env"], "")
    else:
        require(body.get("auth") == "manual", "请选择要使用的密钥来源。")
    key = key.strip()
    require(key and key.isascii() and key.isprintable() and len(key) <= 2048 and " " not in key,
            "密钥未配置或格式无效，请在模型中心检查。")
    return key


def _encode(data):
    return base64.b64encode(data).decode("ascii")


def _request(config, key, prompt, images):
    try:
        reply = clients.generate(config["provider"], config["model"], key, prompt,
                                 images, local_base=config["local_base"])
    except ValueError as exc:
        if key and key in str(exc):
            raise ValueError("模型请求被拒绝，详情已隐去。") from None
        raise
    except Exception:
        # Transport exceptions may contain request headers or URLs. Do not log them.
        raise ValueError("模型服务暂时不可用，请检查服务地址与网络连接。") from None
    require(isinstance(reply, str) and not (key and key in reply), "服务返回内容异常，已丢弃。")
    return reply


def _image_pair(rgb, reference):
    # Re-encode from raw display pixels, without source TIFF tags, path or coordinates.
    image = Image.fromarray(rgb)
    image.thumbnail((1152, 1152), Image.Resampling.LANCZOS)
    return [png(np.asarray(image)), reference]


def register_vlm(app, database, actor, current):
    cache = OrderedDict()
    lock = threading.Lock()
    active = set()
    with database() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS suggestions (
                   tile TEXT, actor TEXT, identity TEXT NOT NULL, proposal TEXT NOT NULL,
                   region_ids BLOB NOT NULL, PRIMARY KEY(tile,actor))""")

    @app.get("/api/vlm/providers")
    def providers():
        # Never return keys, lengths, suffixes, user-specific proxy URLs or arbitrary env vars.
        return jsonify(providers=[dict(p, configured=bool(p["env"] and os.environ.get(p["env"], "").strip()))
                                  for p in clients.catalog()], protocol=PROTOCOL_VERSION)

    @app.post("/api/vlm/probe")
    def probe():
        body = request.get_json()
        require(body.get("confirm") == "synthetic-test", "合成图测试需明确确认。")
        config = _config(body)
        key = _credential(config, body)
        # Vary both image positions so a fixed textual answer isn't a useful connection check.
        names = {"red": (235, 20, 20), "green": (5, 200, 25), "blue": (0, 75, 245), "yellow": (255, 240, 10)}
        colors = secrets.SystemRandom().sample(list(names), 2)
        images = [png(np.full((192, 192, 3), names[c], dtype=np.uint8)) for c in colors]
        prompt = ('按输入顺序判断两张图片各自的主要颜色。只输出 JSON 对象，键为 colors，值为长度为 2 的数组，'
                  '每个值只能是 red、green、blue、yellow 中的英文小写单词。不要用 Markdown。')
        reply = _request(config, key, prompt, images)
        try:
            result = json.loads(reply.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip())
        except (ValueError, RecursionError):
            result = None
        require(isinstance(result, dict) and result.get("colors") == colors,
                "接口有响应，但双图颜色或 JSON 格式不符。请检查模型是否支持多图识别。")
        return jsonify(ok=True, model=config["model"], colors=colors)

    @app.post("/api/tile/<key>/vlm/preview")
    def vlm_preview(key):
        body = request.get_json()
        config = _config(body)
        target = body.get("target", 64)
        require(type(target) is int and target in (36,64,100), "分区粒度必须为 36、64 或 100。")
        require(not body.get("api_key"), "本地预览不接收 API 密钥。")
        path, meta, valid, rev, _, labels, _ = current(key)
        require(body.get("revision") == rev, "草稿已有新版本，请重新打开该图块。")
        require(np.any((labels == 254) & valid), "该图块已标完。整图预标注只填未标区域。")
        guidance = body.get("guidance", "")
        build_prompt(1, meta["bands"], meta["stretch"], guidance)
        from vlm_regions import segment
        with geotiff(path) as src:
            rgb = rgb_image(src, meta["bands"], meta["stretch"])
        regions, reference = segment(rgb, valid, target)
        count = int(regions.max())
        require(regions.shape == valid.shape and np.array_equal(regions != 0, valid)
                and 0 < count <= 128, "本地分区与有效区不一致，已取消请求。")
        prompt = build_prompt(count, meta["bands"], meta["stretch"], guidance)
        images = _image_pair(rgb, reference)
        token = secrets.token_urlsafe(24)
        packet = Preview(time.monotonic(), (key,actor()), meta["pixel_id"], rev, config, prompt,
                         images, regions.astype("uint8"), target)
        with lock:
            cache[token] = packet
            while len(cache) > 5 or packet.created - next(iter(cache.values())).created > 900:
                cache.popitem(last=False)
        return jsonify(token=token, count=count, prompt=prompt, endpoint=config["endpoint"],
                       images=[_encode(img) for img in images], size=sum(map(len, images)),
                       pending=int((labels == 254).sum()))

    @app.post("/api/tile/<key>/vlm/run")
    def run(key):
        body = request.get_json()
        owner = (key, actor())
        token = body.get("token")
        require(isinstance(token, str), "请先生成本机预览。")
        mode = body.get("confirm")
        require(mode in ("send-pair", "parse-only"), "请明确确认本次操作。")
        with lock:
            packet = cache.get(token)
            require(packet and packet.owner == owner and time.monotonic() - packet.created < 900,
                    "预览已过期或不属于当前图块与标注员，请重新预览。")
            if owner in active:
                abort(409, "当前图块已有请求，未重复调用。")
            active.add(owner)
        try:
            _, meta, valid, rev, _, labels, _ = current(key)
            require(packet.identity == meta["pixel_id"] and packet.revision == rev,
                    "预览之后底图或草稿发生了变化，未发出请求。请重新预览。")
            if mode == "send-pair":
                config = _config(body)
                require(packet.config == config, "模型或地址发生变化，请重新预览。")
                secret = _credential(config, body)
                # One preview authorizes at most one potentially billable call.
                with lock:
                    cache.pop(token, None)
                raw = _request(config, secret, packet.prompt, packet.images)
                provider, model = config["provider"], config["model"]
            else:
                raw = body.get("response")
                provider, model = "manual", "外部结果（来源未核验）"
            prediction = parse_prediction(raw, int(packet.regions.max()))
            regions = packet.regions
            pending = (labels == 254) & valid
            available = np.bincount(regions[pending], minlength=int(regions.max()) + 1)
            require(any(r["class_id"] != 254 and available[r["id"]] for r in prediction["regions"]), "当前未标区没有可写入的候选，请更换粒度或提示。")
            proposal = dict(prediction, run_id=secrets.token_hex(12), provider=provider, model=model,
                            generated_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                            protocol=PROTOCOL_VERSION, source_revision=rev, target=packet.target,
                            prompt_sha256=hashlib.sha256(packet.prompt.encode()).hexdigest(),
                            regions_sha256=hashlib.sha256(regions.tobytes()).hexdigest())
            # Save the validated suggestions only, never credentials, full prompts or cloud responses.
            with database() as db:
                db.execute("INSERT OR REPLACE INTO suggestions VALUES (?,?,?,?,?)",
                           (*owner, packet.identity, json.dumps(proposal), zlib.compress(regions.tobytes())))
            with lock:
                cache.pop(token, None)
            return jsonify(proposal=proposal, ids=_encode(regions.tobytes()))
        finally:
            with lock:
                active.discard(owner)

    @app.get("/api/tile/<key>/vlm/proposal")
    def saved_candidate(key):
        with database() as db:
            row = db.execute("SELECT identity,proposal,region_ids FROM suggestions WHERE tile=? AND actor=?",
                             (key, actor())).fetchone()
        if not row:
            return jsonify(proposal=None)
        _, meta, valid, *_ = current(key)
        require(meta["pixel_id"] == row[0], "底图不匹配，请重新生成候选。")
        ids = zlib.decompress(row[2])
        require(len(ids) == valid.size, "候选尺寸不正确，请重新生成。")
        return jsonify(proposal=json.loads(row[1]), ids=_encode(ids))
