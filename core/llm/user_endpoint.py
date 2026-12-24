"""用户自带的模型接口（任意 OpenAI 兼容端点）。

与 TokenDance 的关系：TokenDance 是站点默认接入的网关，走它自己的计费与
会话粘滞扩展；这一层解决的是「用户手上有别家的 key，也想在这里用」。

三件事刻意做得保守：

1. **只接受 OpenAI 兼容协议**。协议不兼容就调不通，与其让用户在报错信息里
   猜，不如在保存前用一次最小请求实测——通不过就不落库，并把上游原始错误
   一并回显。用户改 base_url 的时候最需要看到的就是对方返回了什么。

2. **base_url 一律规范化到 /v1 结尾**。用户习惯填 ``https://api.x.com/v1/chat/completions``
   （那是文档里的完整端点），但 SDK 要的是 base，自己再拼 ``/chat/completions``。
   直接拒掉会让人觉得「明明按文档填的却不行」，所以这里帮他剥掉。

3. **不碰本站科研点**。用户花的是自己 key 里的钱，本站不该二次收费；
   这与 TokenDance 自带 key 的处理保持一致（见 billing.py 的 used_user_key）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

# 用户在界面上能选的协议。目前只实现了 chat completions；
# responses 是 OpenAI 新协议，留着位置但未实现（见 PROTOCOLS 的说明）。
PROTOCOLS = {
    "chat": "OpenAI Chat Completions",
    "responses": "OpenAI Responses API",
}

# 把「完整端点」还原成「base」的尾巴。用户从各家文档复制粘贴时，
# 常见三种写法：/v1/chat/completions、/chat/completions、/v1。
_ENDPOINT_TAILS = (
    "/chat/completions",
    "/completions",
    "/responses",
)


class EndpointError(ValueError):
    """配置不合法。消息直接展示给用户，要求能指导他改哪一项。"""


@dataclass
class EndpointConfig:
    base_url: str
    model: str
    api_key: str
    tools: bool = False
    vision: bool = False
    reasoning: bool = False
    protocol: str = "chat"
    label: str = ""

    def masked_key(self) -> str:
        key = self.api_key or ""
        if len(key) <= 8:
            return "***" if key else ""
        return f"{key[:4]}…{key[-4:]}"


def normalize_base_url(raw: str) -> str:
    """把用户填的地址规范成 SDK 需要的 base_url。

    - ``https://api.x.com/v1/chat/completions`` → ``https://api.x.com/v1``
    - ``https://api.x.com/chat/completions``    → ``https://api.x.com``
    - ``https://api.x.com/v1``                  → 原样保留
    - ``https://api.x.com``                     → 补 ``/v1``
    """
    text = (raw or "").strip()
    if not text:
        raise EndpointError("接口地址不能为空")

    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https"):
        raise EndpointError("接口地址需要以 http:// 或 https:// 开头")
    if not parsed.netloc:
        raise EndpointError("接口地址缺少域名部分")

    # 查询串和片段对 base_url 没有意义，带着反而会让拼接出的 URL 出错
    path = parsed.path.rstrip("/")
    for tail in _ENDPOINT_TAILS:
        if path.endswith(tail):
            path = path[: -len(tail)]
            break
    path = path.rstrip("/")

    # 没写版本段就补 /v1：绝大多数兼容端点都挂在 /v1 下，
    # 少数（如某些自建反代）直接把端点挂在根路径，那种情况下这个补全
    # 会让它变成 /v1/chat/completions——实测连通性时会失败，用户看到
    # 上游 404 后可以改回完整地址，比我们在这里替他猜更可靠。
    if not re.search(r"/v\d+$", path):
        path = f"{path}/v1" if path else "/v1"

    return f"{parsed.scheme}://{parsed.netloc}{path}"


def validate(cfg: EndpointConfig) -> EndpointConfig:
    """逐项校验并返回规范化后的配置。"""
    if not (cfg.api_key or "").strip():
        raise EndpointError("API Key 不能为空")
    if not (cfg.model or "").strip():
        raise EndpointError("模型名称不能为空")
    if cfg.protocol not in PROTOCOLS:
        raise EndpointError(f"不支持的协议：{cfg.protocol}")
    if cfg.protocol != "chat":
        # 说清楚原因，而不是笼统的"暂不支持"：用户可以据此决定改用别的客户端。
        raise EndpointError(
            "当前只支持 Chat Completions 协议。Responses API 与它的请求/响应结构不同，"
            "本系统尚未适配，请改用兼容 Chat Completions 的地址。"
        )
    return EndpointConfig(
        base_url=normalize_base_url(cfg.base_url),
        model=cfg.model.strip(),
        api_key=cfg.api_key.strip(),
        tools=cfg.tools,
        vision=cfg.vision,
        reasoning=cfg.reasoning,
        protocol=cfg.protocol,
        label=(cfg.label or "").strip(),
    )


def build_provider(cfg: EndpointConfig, *, timeout: float = 60.0, max_retries: int = 1):
    """构造一个指向用户端点、但类型仍是 OpenAIProvider 的 provider。

    复用 OpenAIProvider 而不是另写一个：请求体、重试、错误翻译、流式处理
    那一整套逻辑与网关无关，换的只是 base_url 和 key。另写一份等于把这些
    边界情况再实现一遍，还得同时维护两处。
    """
    from core.llm.providers.openai_provider import OpenAIProvider

    return OpenAIProvider(
        api_key=cfg.api_key,
        base_url=cfg.base_url,
        timeout=timeout,
        max_retries=max_retries,
        provider_name="user_endpoint",
    )


def probe(cfg: EndpointConfig, *, timeout: float = 30.0) -> dict:
    """发一个最小请求验证连通性，返回 ``{"ok", "detail", "latency_ms"}``。

    刻意不用结构化输出：有些第三方端点不支持 ``response_format``，
    用它做探测会把「不支持 json 模式」误判成「接口连不上」。
    只发一句最短的对话请求，能拿到任何 200 响应就算通。

    失败时不抛异常，而是把上游原文带回去——用户排查 base_url 填错、
    模型名写错、key 没权限这几类问题，最需要看到的就是对方说了什么。
    """
    import time

    provider = build_provider(cfg, timeout=timeout, max_retries=0)
    started = time.monotonic()
    try:
        from core.llm.base import LLMRequest

        response = provider.complete(
            LLMRequest(prompt="ping", max_tokens=8, temperature=0.0),
            cfg.model,
        )
        elapsed = int((time.monotonic() - started) * 1000)
        return {"ok": True, "detail": "连接正常", "latency_ms": elapsed,
                "sample": (response.text or "")[:80]}
    except Exception as exc:  # noqa: BLE001 - 探测失败要把原因完整交回前端
        elapsed = int((time.monotonic() - started) * 1000)
        return {"ok": False, "detail": _readable_error(exc), "latency_ms": elapsed}


def _readable_error(exc: Exception) -> str:
    """把上游异常翻成一句用户能照着改的话。

    优先级是「能用状态码判定就按状态码」，因为那比异常类型名更接近用户
    在对方控制台里看到的东西；拿不到状态码再退回原文。
    """
    status = getattr(exc, "status_code", None)
    body = ""
    response = getattr(exc, "response", None)
    if response is not None:
        try:
            body = (response.text or "")[:300]
        except Exception:  # noqa: BLE001 - 读不出正文就算了，别让探测本身崩
            body = ""
    hints = {
        401: "API Key 无效或已过期",
        403: "这个 Key 没有访问该模型的权限",
        404: "接口地址或模型名称不存在（注意有些服务不带 /v1）",
        429: "请求被限流，稍后再试",
    }
    if status in hints:
        return f"{hints[status]}（上游 {status}）" + (f"：{body}" if body else "")
    if status:
        return f"上游返回 {status}" + (f"：{body}" if body else "")
    name = type(exc).__name__
    if name in ("APITimeoutError", "TimeoutError", "ConnectTimeout", "ReadTimeout"):
        return "连接超时，请检查接口地址是否可访问"
    if name in ("APIConnectionError", "ConnectError"):
        return "无法连接到该地址，请检查域名与网络"
    return str(exc)[:300] or name
