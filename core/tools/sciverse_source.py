"""Sciverse 作为检索来源的适配器。

为什么单独一层而不是直接写进 ``sciverse_search.py``
----------------------------------------------------
``sciverse_search.py`` 是**协议客户端**：它只负责按官方接口把请求发对、
把响应解析成 ``SciverseEvidence``，出错就返回空（不阻塞主流程）。

``core/research_tasks/sources.call_source`` 要的是另一套契约：返回
``list`` 兼容的结果，但**状态必须显式**——「成功但没有结果」和「调用失败」
要能区分开，否则界面只能告诉用户「没找到」，掩盖了真实原因。这个适配器
就是把客户端结果翻译成 ``SearchResults`` 的那一层。

为什么用 meta-search 而不是 agentic-search
------------------------------------------
检索链路（``ResearchTaskService`` → ``call_source``）产出的是**候选论文元数据**
（title / authors / year / abstract / doi），交给后续筛选与入库。

- ``meta-search``：返回字段化元数据，正好是候选论文需要的形状；
- ``agentic-search``：返回正文证据**片段**，带 ``page_no`` / ``section_path``，
  用于「回答某个问题时从库里取证据」，不是候选论文列表。

所以接进检索链路用 meta-search。agentic-search 与 content 留给「读取/核验」
场景，那是另一个入口，不应混在候选发现里——把片段当候选论文入库会产生
「一篇论文被切成十几条」的重复。

降级
----
没配 token 时返回 ``status="zero"`` + ``error_class="not_configured"``：
Sciverse 在 ``DEFAULT_SOURCES`` 里是可选源，缺它时其他源照常工作。
但**配了 token 却调不通**必须如实上报——限流、超时、认证失败各走各的
``error_class``，不能压成「没有结果」。为此这里用 ``search_meta_results``
（严格版）而不是 ``meta_search``（失败返回空）。
"""

from __future__ import annotations

import logging

from core.tools.sciverse_search import (
    build_year_filter,
    is_available,
    search_meta_results,
)
from core.tools.search_result import SearchResults, error_details

logger = logging.getLogger(__name__)


def search_sciverse(
    query: str,
    max_results: int = 10,
    source_subquery: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    timeout: int = 30,
) -> SearchResults:
    """按关键词检索 Sciverse 元数据，形状对齐其他来源工具。

    Args:
        query: 检索词。空串直接返回空结果（不浪费一次配额）。
        max_results: 页大小，服务端上限 200。
        year_from / year_to: 年份闭区间，转成 ``FieldFilter`` 数组。
        timeout: 单次请求超时。

    Returns:
        ``SearchResults``（list 兼容），``status`` 区分 error / zero / ok，
        ``attempts`` / ``error_class`` / ``retryable`` 来自统一出口的诊断。

    Note:
        没配 token 是**正常状态**，不算故障：返回 ``status="zero"`` 且
        ``error_class="not_configured"``，界面据此显示「未启用」而不是「坏了」。
        这与「调用失败」用不同 ``error_class`` 区分，不会让人误以为来源挂了。
        此时不发请求，因此 ``attempts`` 为空——这是有意的：没有请求就没有
        调用痕迹，编一条假记录反而会污染审计。
    """
    results = SearchResults()
    if not (query or "").strip():
        results.status = "zero"
        return results
    if not is_available():
        # 没配 token 是「没启用」，不是「坏了」：不发请求，也不记成失败。
        results.status = "zero"
        results.error_class = "not_configured"
        return results

    filters = build_year_filter(year_from, year_to)
    try:
        results = search_meta_results(
            query=query,
            filters=filters or None,
            # 按被引降序：候选论文先看影响力高的，与 arxiv「最新优先」互补。
            sort=[{"field": "citation_count", "order": "SORT_ORDER_DESC"}],
            max_results=max(1, min(int(max_results), 200)),
            source_subquery=source_subquery,
            timeout=timeout,
        )
    except Exception as exc:
        # 严格版会把限流/超时/认证失败抛上来；这里翻成显式状态，
        # 而不是让「调用失败」看起来像「没有结果」。
        diagnostic = error_details(exc)
        logger.warning("Sciverse 检索失败: %s", diagnostic["error"])
        results = SearchResults.failure(exc, getattr(exc, "response", None))
        results.status = "error"
        return results

    # 没标题的条目对候选发现没有价值：后续筛选只能靠标题和摘要，
    # 留着只会让「零可读资料」的统计失真。这类条目计入 parse_errors，
    # 这样 call_source 才会把它翻成「N 条结果解析失败」的降级说明。
    kept = [ev for ev in results if (ev.to_meta_dict().get("title") or "").strip()]
    dropped = len(results) - len(kept)
    if dropped:
        results.parse_errors += dropped
    del results[:]
    results.extend(kept)
    if kept:
        # 有可用条目就算 ok；坏条目已经记在 parse_errors / degraded 里。
        results.status = "partial" if results.parse_errors else "ok"
    else:
        # 全部被丢弃：要么真的零结果，要么返回的全是无效条目。
        results.status = "error" if results.parse_errors else "zero"
    return results
