"""文本重排（rerank）适配层。

为什么需要单独一层：向量召回只回答「这段和问题像不像」，reranker 才回答
「这段到底有没有回答问题」。两者错位得很厉害——问「DPR 和 BM25 比得怎样」
时，向量检索会把所有出现 DPR / BM25 字样的段落都捞上来，包括只顺口提一句
的引言；而真正给出对比结论的那一段，词面上未必更相似。

设计取舍：
- 协议是阿里云百炼的原生嵌套报文（``input.query`` / ``input.documents``），
  不是 OpenAI 的 ``/v1/rerank``，因此不能复用 OpenAIProvider，单独走 HTTP。
- 走 ``core.tools.http`` 而不是直接 requests，为了继承既有的超时、审计与
  代理设置。没有它时降级为 urllib，保证离线测试环境不崩。
- rerank 失败一律返回 None，由调用方保留原顺序。检索是主链路，重排是增强，
  绝不能让一个可选的精排步骤把整次检索拖垮。
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Optional, Sequence

logger = logging.getLogger(__name__)

# TokenDance 网关上的原生重排端点。它不属于 /gateway/v1 的 OpenAI 兼容前缀，
# 路径里的 alibaba 表示按阿里云百炼协议转发。
RERANK_PATH = "/gateway/alibaba/text-rerank/v1"
# 默认模型：Qwen3.7 文本重排。选它的理由是它针对 web/agentic 检索调过，
# 而我们要判的正是「这一大段论文正文有没有答到用户这一问」。
DEFAULT_RERANK_MODEL = "qwen3.7-text-rerank"
# 单次请求最多送多少条候选。协议上限 500，但从成本和延迟看，一次重排
# 一百条以内就够用了——召回阶段本来也不会给出更大的候选池。
MAX_CANDIDATES = 100


@dataclass(frozen=True)
class RerankHit:
    """一条重排结果。

    ``index`` 指回本次请求 ``documents`` 的原始下标，不是最终名次；
    ``score`` 只在同一次请求内部有可比性，跨请求不能拿来比大小。
    """

    index: int
    score: float


def _endpoint(base_url: str) -> str:
    """把 gateway 的 v1 基址折算成重排端点。

    配置里各处写的是 ``https://host/gateway/v1``，重排不在这个前缀下，
    所以先砍掉末尾的 ``/v1`` 再拼自己的路径。这样调用方只需要给一个
    已知的网关地址，不必为 rerank 单独配一项环境变量。
    """
    base = (base_url or "").rstrip("/")
    for suffix in ("/gateway/v1", "/v1"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    return base + RERANK_PATH


def _post_json(url: str, payload: dict, headers: dict, timeout: int) -> dict:
    """发一个 JSON POST，返回解析后的响应体。

    ``core.tools.http`` 目前只提供 GET，这里用 requests 直接发；
    测试环境可能没有 requests 时退回 urllib，保证离线用例照样能跑。
    """
    try:
        import requests
    except ImportError:  # pragma: no cover - requests 是项目硬依赖
        import json
        import urllib.request

        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={**headers, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    response = requests.post(
        url,
        json=payload,
        headers=headers,
        timeout=timeout,
    )
    # 上游把业务错误也塞在 200 响应里，所以不能只看状态码。
    response.raise_for_status()
    data = response.json()
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(f"rerank 上游报错：{data['error']}")
    return data


class Reranker:
    """按相关性对候选文本重新排序。

    构造后调用 ``rerank(query, documents, top_n)``；任何失败都返回 None，
    调用方据此保留向量检索的原始顺序。
    """

    def __init__(
        self,
        api_key: Optional[str],
        base_url: Optional[str],
        model: str = DEFAULT_RERANK_MODEL,
        timeout: int = 30,
    ):
        self._api_key = api_key
        self._base_url = base_url
        self._model = model
        self._timeout = timeout

    @classmethod
    def from_env(cls) -> Optional["Reranker"]:
        """按现有网关配置构造。

        复用对话模型同一个 key 与基址：TokenDance 上的一个 Key 覆盖全部协议，
        没必要为 rerank 再要一份凭据。两者缺一就返回 None，调用方照常走
        纯向量检索。
        """
        key = os.environ.get("SRA_RERANK_API_KEY", "").strip()
        url = os.environ.get("SRA_RERANK_BASE_URL", "").strip()
        # 没有专门的配置项时，退回任意一个已指向网关的对话凭据。
        if not (key and url):
            for key_env, url_env in (
                ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL"),
                ("MINIMAX_API_KEY", "MINIMAX_BASE_URL"),
            ):
                key = key or os.environ.get(key_env, "").strip()
                url = url or os.environ.get(url_env, "").strip()
        if not (key and url):
            return None
        model = os.environ.get("SRA_RERANK_MODEL", "").strip() or DEFAULT_RERANK_MODEL
        return cls(api_key=key, base_url=url, model=model)

    @property
    def available(self) -> bool:
        return bool(self._api_key and self._base_url)

    def rerank(
        self,
        query: str,
        documents: Sequence[str],
        top_n: Optional[int] = None,
    ) -> Optional[list[RerankHit]]:
        """返回按相关性降序排列的命中；失败返回 None。"""
        if not self.available:
            return None
        texts = [text for text in documents if isinstance(text, str) and text.strip()]
        # 一条候选时重排没有意义，还可能因为文档太短触发上游参数校验。
        if len(texts) < 2:
            return None
        if len(texts) > MAX_CANDIDATES:
            texts = texts[:MAX_CANDIDATES]
        payload = {
            "model": self._model,
            "input": {"query": query, "documents": texts},
        }
        if top_n:
            payload["parameters"] = {"top_n": max(1, min(int(top_n), len(texts)))}
        try:
            data = _post_json(
                _endpoint(self._base_url),
                payload,
                {"Authorization": f"Bearer {self._api_key}"},
                self._timeout,
            )
        except Exception as exc:
            # 重排是增强步骤。网络抖动、配额不足、模型下线都不该让检索失败，
            # 记一条日志后交回原顺序即可。
            logger.warning("rerank 调用失败，保留向量检索原顺序：%s", exc)
            return None
        results = (data or {}).get("output", {}).get("results") or []
        hits = []
        for item in results:
            try:
                index = int(item["index"])
                score = float(item["relevance_score"])
            except (KeyError, TypeError, ValueError):
                continue
            # 上游可能返回越界下标（候选被截断时）。这类结果直接丢掉，
            # 让调用方按缺失处理，而不是在取原文时抛 IndexError。
            if 0 <= index < len(texts):
                hits.append(RerankHit(index=index, score=score))
        return hits or None
