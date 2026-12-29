"""Offline, CPU-only point-prompt segmentation. No model or image network I/O."""
from __future__ import annotations

import hashlib
import threading
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image


_NAME = "SlimSAM-77"
_DIR = Path(__file__).resolve().parent / "models"
_FILES = {
    "vision_encoder_quantized.onnx": "cce23c7b2e5d4f330932738fb67ba518e04b0d99ccdd1cccd22a7da4e01f2971",
    "prompt_encoder_mask_decoder_quantized.onnx": "cb90b279f549d2cab7fd6e20c38522438c65d84bdcca3d2a764cff7d857fdce2",
}
_EDGE = 1024
_LOCK = threading.Lock()


@lru_cache(maxsize=1)
def _sessions():
    # Optional runtime: manual annotation must work even if the AI is unavailable.
    try:
        import cv2
        resize = cv2.resize
        def components(binary):
            return cv2.connectedComponents(binary.view(np.uint8), connectivity=8)
    except ModuleNotFoundError:
        resize, components = _scipy_ops()
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    sessions = []
    for name, digest in _FILES.items():
        path = _DIR / name
        if not path.is_file():
            raise ValueError(f"缺少 models/{name}。本机点选分割需要 SlimSAM-77 权重，仍可手动标注。")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"{name} 校验不通过，已停止加载。")
        sessions.append(ort.InferenceSession(data, options, providers=["CPUExecutionProvider"]))
    return sessions[0], sessions[1], (resize, components)


def _scipy_ops():
    from scipy import ndimage
    structure = np.ones((3, 3), dtype=bool)

    def resize(image, size):
        w, h = size
        # Interpolate centre-to-centre using the whole pixel extent, not the corner grid.
        return ndimage.zoom(image, (h/image.shape[0], w/image.shape[1]), order=1,
                            grid_mode=True, mode="nearest", prefilter=False)

    def components(binary):
        regions, count = ndimage.label(binary, structure=structure)
        return count + 1, regions

    return resize, components


def status() -> dict:
    """Report actual session availability, not just the presence of model files."""
    try:
        with _LOCK:
            _sessions()
        return dict(name=_NAME, ready=True, detail="本机 CPU · 量化 ONNX · 影像不上传，候选需人工确认")
    except Exception as exc:
        return dict(name=_NAME, ready=False, detail=f"本机模型不可用：{exc}")


def _validate(rgb: np.ndarray, points: list[dict]):
    if (not isinstance(rgb, np.ndarray) or rgb.dtype != np.uint8
            or rgb.ndim != 3 or rgb.shape[2] != 3 or min(rgb.shape[:2]) < 1
            or max(rgb.shape[:2]) > 2048):
        raise ValueError("请提供宽高为 1–2048 的三通道 uint8 RGB 影像。")
    if not isinstance(points, list) or not points:
        raise ValueError("请先在目标内添加一个正点。")
    h, w = rgb.shape[:2]
    coords = {}
    for point in points:
        if not isinstance(point, dict) or point.get("prompt") not in ("pos", "neg"):
            raise ValueError("点提示类型须为 pos 或 neg。")
        x, y = point.get("x"), point.get("y")
        if (any(isinstance(v, bool) or not isinstance(v, (int, np.integer)) for v in (x, y))
                or not (0 <= x < w and 0 <= y < h)):
            raise ValueError("提示点须为影像内的整数像素坐标。")
        value = int(point["prompt"] == "pos")
        if coords.setdefault((x, y), value) != value:
            raise ValueError("同一像素不能同时用作正点和负点。")
    if not any(coords.values()):
        raise ValueError("请至少添加一个正点。")
    return np.array(list(coords), dtype=np.int64), np.array(list(coords.values()), dtype=np.int64)


@lru_cache(maxsize=1)
def _encode(pixels: bytes, w: int, h: int):
    # Only the most recent image is kept in memory. Immutable bytes also prevent
    # callers editing the input array in place from reusing stale embeddings.
    encoder, _, _ = _sessions()
    scale = _EDGE / max(w, h)
    rw, rh = (max(1, int(v * scale + 0.5)) for v in (w, h))
    resized = Image.frombytes("RGB", (w, h), pixels).resize((rw, rh), Image.Resampling.BILINEAR)
    data = np.asarray(resized, dtype=np.float32) / 255
    data -= np.array([0.485, 0.456, 0.406], dtype=np.float32)
    data /= np.array([0.229, 0.224, 0.225], dtype=np.float32)
    padded = np.zeros((1, 3, _EDGE, _EDGE), dtype=np.float32)
    padded[0, :, :rh, :rw] = data.transpose(2, 0, 1)
    embeddings = encoder.run(["image_embeddings", "image_positional_embeddings"],
                             {"pixel_values": padded})
    return embeddings, rw, rh


def _infer(rgb, coords, labels):
    h, w = rgb.shape[:2]
    _, decoder, (resize, components) = _sessions()
    embeddings, rw, rh = _encode(rgb.tobytes(), w, h)
    scaled = (coords * [rw / w, rh / h]).astype(np.float32)
    scores, logits = decoder.run(["iou_scores", "pred_masks"], {
        "input_points": scaled[None, None, :, :],
        "input_labels": labels[None, None, :],
        "image_embeddings": embeddings[0],
        "image_positional_embeddings": embeddings[1],
    })
    # Restore the padded input grid first; cropping after a direct resize to
    # (w, h) would displace features in non-square scenes.
    x, y = coords.T
    candidates = []
    for score, low_res in zip(scores[0, 0], logits[0, 0]):
        full = resize(low_res, (_EDGE, _EDGE))[:rh, :rw]
        binary = resize(full, (w, h)) > 0
        if not np.isfinite(score) or not np.array_equal(binary[y, x], labels):
            continue
        # Avoid accepting disconnected lookalikes that have no positive prompt.
        count, regions = components(binary)
        keep = np.zeros(count, dtype=bool)
        keep[regions[y[labels == 1], x[labels == 1]]] = True
        mask = keep[regions]
        candidates.append((float(score), int(mask.sum()), mask))
    if not candidates:
        raise ValueError("没有同时满足正负点的候选，请移开边缘附近的点或补充提示。")
    # For ambiguous prompts prefer the local object over a near-tied larger
    # region. These model estimates are not measured IoU or class confidence.
    best_score = max(item[0] for item in candidates)
    close = (item for item in candidates if item[0] >= best_score - 0.04)
    return min(close, key=lambda item: (item[1], -item[0]))[2]


def predict(rgb: np.ndarray, points: list[dict]) -> np.ndarray:
    """Return a bool H×W candidate mask using source-image pixel prompts."""
    try:
        coords, labels = _validate(rgb, points)
        with _LOCK:
            return _infer(rgb, coords, labels)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"本机 {_NAME} 推理失败：{exc}") from exc
