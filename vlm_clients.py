"""Vision adapters. Every call is explicit, one-shot and stateless; no environment, proxy or file access."""
from __future__ import annotations

import base64
import http.client
import json
import re
import ssl
import time
from urllib.parse import urlsplit


_GEMINI = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
_CATALOG = (
    dict(id="openai", name="OpenAI · GPT", model="",
         endpoint="https://api.openai.com/v1/chat/completions", local=False,
         env="OPENAI_API_KEY", hint="使用 OpenAI 官方 API 密钥；所选模型须支持图片和 Chat Completions。"),
    dict(id="qwen", name="阿里云百炼 · 通义千问", model="",
         endpoint="https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions", local=False,
         env="DASHSCOPE_API_KEY", hint="使用北京地域的百炼 API Key，选择已开通的视觉模型。"),
    dict(id="gemini", name="Google · Gemini", model="",
         endpoint=_GEMINI.format(""), local=False,
         env="GEMINI_API_KEY", hint="使用 Gemini Developer API 密钥，填写模型 ID，不含 models/ 前缀。"),
    dict(id="anthropic", name="Anthropic · Claude", model="",
         endpoint="https://api.anthropic.com/v1/messages", local=False,
         env="ANTHROPIC_API_KEY", hint="仅支持 Anthropic 官方 Messages API 密钥，不使用第三方代理令牌。"),
    dict(id="doubao", name="火山方舟 · 豆包", model="",
         endpoint="https://ark.cn-beijing.volces.com/api/v3/chat/completions", local=False,
         env="ARK_API_KEY", hint="填北京地域已开通的视觉模型 ID，或控制台的 ep- 开头推理接入点 ID。"),
    dict(id="glm", name="智谱 · GLM", model="",
         endpoint="https://open.bigmodel.cn/api/paas/v4/chat/completions", local=False,
         env="ZHIPUAI_API_KEY", hint="使用智谱国内开放平台密钥与支持多图输入的模型。"),
    dict(id="local", name="本机 · OpenAI 兼容", model="qwen3-vl:8b",
         endpoint="http://127.0.0.1:1234/v1", local=True,
         env="", hint="填真实加载的视觉模型 ID。LM Studio 常用端口 1234，Ollama 常用 11434。请确认本机服务不会转发。"),
)
_MAX_RESPONSE = 2 * 1024**2
_MAX_IMAGES = 12 * 1024**2
_MAX_TOKENS = 8192


def catalog() -> list[dict]:
    """Expose only public connection presets. Editing returned records cannot alter the allowlist."""
    return [row.copy() for row in _CATALOG]


def validate_config(provider: str, model: str, local_base: str = "") -> str:
    """Return the exact destination for the current model, before authorization or network access."""
    config = next((c for c in _CATALOG if c["id"] == provider), None)
    if config is None:
        raise ValueError("不支持此模型服务。")
    # For Gemini, the ID is a single URL path segment. Other providers use it only as a JSON value.
    pattern = r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}" if provider == "gemini" else r"[A-Za-z0-9][A-Za-z0-9:/@._-]{0,191}"
    if not isinstance(model, str) or not re.fullmatch(pattern, model):
        raise ValueError("模型 ID 为空或格式错误，请填写服务商控制台中的模型 ID。")
    if model.lower().startswith(("agt_codex_", "sk-", "aiza")):
        raise ValueError("模型 ID 栏不能填写密钥。")
    if config["local"]:
        base = config["endpoint"] if local_base == "" else local_base
        m = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1/?", base) if isinstance(base, str) else None
        if not m or int(m[1]) > 65535:
            raise ValueError("本机地址仅支持 http://127.0.0.1:端口/v1，端口范围 1–65535。")
        return base.rstrip("/") + "/chat/completions"
    # Never use a custom base, API key in a query parameter, or request-defined host for a cloud call.
    return _GEMINI.format(model) if provider == "gemini" else config["endpoint"]


def _request(provider, model, key, prompt, images):
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if provider == "local":
        if key:
            raise ValueError("本机接口不接收云端密钥。")
    elif not isinstance(key, str) or not re.fullmatch(r"[!-~]{1,2048}", key):
        raise ValueError("请配置所选服务商的有效 API Key，勿附带空格或换行。")
    # Prevent local gateway credentials from being forwarded to a cloud preset.
    if key and key.startswith("agt_codex_"):
        raise ValueError("不能向云端服务发送本机网关密钥。")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 65536:
        raise ValueError("模型指令为空或过长。")
    if (not isinstance(images, list) or not 1 <= len(images) <= 2
            or not all(isinstance(i, bytes) and i.startswith(b"\x89PNG\r\n\x1a\n") for i in images)):
        raise ValueError("视觉模型需要 1–2 张 PNG 预览图。")
    if sum(map(len, images)) > _MAX_IMAGES:
        raise ValueError("发送的 PNG 总计超过 12 MiB，请缩小图块。")

    encoded = [base64.b64encode(i).decode("ascii") for i in images]
    if provider == "gemini":
        headers["x-goog-api-key"] = key
        parts = [{"inline_data": {"mime_type": "image/png", "data": data}} for data in encoded]
        parts.append({"text": prompt})
        body = {"contents": [{"role": "user", "parts": parts}],
                "generationConfig": {"maxOutputTokens": _MAX_TOKENS}}
    elif provider == "anthropic":
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
        content = [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}
                   for data in encoded]
        content.append({"type": "text", "text": prompt})
        body = {"model": model, "max_tokens": _MAX_TOKENS, "messages": [{"role": "user", "content": content}]}
    else:
        if provider != "local":
            headers["Authorization"] = "Bearer " + key
        content = [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + data}}
                   for data in encoded]
        content.append({"type": "text", "text": prompt})
        body = {"model": model, "messages": [{"role": "user", "content": content}], "stream": False}
        if provider == "openai":
            body.update(store=False, max_completion_tokens=_MAX_TOKENS)
        else:
            body["max_tokens"] = _MAX_TOKENS
    return headers, json.dumps(body, ensure_ascii=False).encode("utf-8")


def _error_message(status):
    if 300 <= status < 400:
        return "服务要求跳转，已拒绝重定向。"
    if status in (401, 403):
        return "密钥无效或无权限，请检查服务商、地域和模型授权。"
    if status in (400, 404, 422):
        return "请核对模型或接入点 ID、图片输入能力和请求限制。"
    if status == 413:
        return "服务拒绝过大的请求，请缩小图块。"
    if status == 429:
        return "触发限流或额度不足，请核对配额后再试。"
    return "服务未能处理请求，请核对服务状态和账单。"


def _post(url: str, headers: dict, body: bytes, timeout: int) -> bytes:
    # http.client does not load HTTP_PROXY / .netrc, follow redirects, or retry POST requests.
    target = urlsplit(url)
    connect = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
    deadline = time.monotonic() + timeout
    conn = connect(target.hostname, target.port, timeout=timeout)
    try:
        conn.request("POST", target.path, body=body, headers=headers)
        with conn.getresponse() as response:
            if response.status != 200:
                raise ValueError(f"模型接口 HTTP {response.status}：" + _error_message(response.status))
            result = bytearray()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError()
                if conn.sock:
                    conn.sock.settimeout(remaining)
                chunk = response.read1(min(65536, _MAX_RESPONSE + 1 - len(result)))
                if not chunk:
                    return bytes(result)
                result.extend(chunk)
                if len(result) > _MAX_RESPONSE:
                    raise ValueError("模型响应超过 2 MiB，已拒绝读取。")
    except TimeoutError:
        raise ValueError("模型响应超时，未自动重试；请求可能已计费。") from None
    except ssl.SSLError:
        raise ValueError("无法验证模型服务的 TLS 连接，请检查证书和网络。") from None
    except (OSError, http.client.HTTPException):
        raise ValueError("无法连接模型服务或响应不完整，请检查网络或本机推理服务。") from None
    finally:
        conn.close()


def _output(provider, raw):
    """Only final answer text is returned. Thinking blocks, tools, error details and partial outputs are not."""
    try:
        result = json.loads(raw)
        if "error" in result:
            raise ValueError()
        if provider == "gemini":
            choice = result["candidates"][0]
            stop = choice.get("finishReason")
            text = "".join(p.get("text", "") for p in choice["content"]["parts"] if not p.get("thought"))
            complete = stop == "STOP"
        elif provider == "anthropic":
            stop = result.get("stop_reason")
            text = "".join(block["text"] for block in result["content"] if block["type"] == "text")
            complete = stop == "end_turn"
        else:
            choice = result["choices"][0]
            message = choice["message"]
            if message.get("refusal") or message.get("tool_calls"):
                raise ValueError()
            text, stop = message["content"], choice.get("finish_reason")
            complete = stop == "stop" or (provider == "local" and stop is None)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
        raise ValueError("模型没有返回可读取的最终文本，可能拒答或接口不兼容。") from None
    if not complete:
        raise ValueError("模型输出中断或被服务拦截，不采用不完整标注。")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("模型未给出可用的标注文本。")
    return text


def generate(provider: str, model: str, key: str, prompt: str, images: list[bytes], *,
             local_base: str = "", timeout: int = 90) -> str:
    """One provider, one model, one non-streaming PNG request. The caller controls consent and parsing."""
    url = validate_config(provider, model, local_base)
    if type(timeout) is not int or not 1 <= timeout <= 300:
        raise ValueError("超时秒数须在 1–300 范围内。")
    headers, body = _request(provider, model, key, prompt, images)
    return _output(provider, _post(url, headers, body, timeout))
