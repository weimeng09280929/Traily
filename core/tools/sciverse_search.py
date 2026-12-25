"""Sciverse 科学数据服务客户端（Sci-Base 层）。

Sciverse 是面向 Agent 的科研检索与全文读取平台，定位与我们高度互补：
- **agentic-search**：自然语言 → 正文证据片段，带 ``doc_id`` / ``page_no`` /
  ``offset`` / ``section_path``，可据此回读原文核验。
- **meta-search**：按学科、年份、期刊、语言做字段化筛选与排序，返回元数据。
- **meta-paper-relations**：按 ``unique_id`` 分页取引用 / 被引 / 相关工作。
- **content**：按 ``doc_id`` 用字符偏移分页读全文。
- **meta-catalog**：字段与算子自描述，避免硬编码字段名产生「字段幻觉」。

它**不生成答案、不做事实判断**，所以在我们系统里的角色是「证据供给方」：
检索链路拿它的片段和元数据，组织回答仍由我们自己完成。

与 arxiv / Semantic Scholar 的分工：
- arxiv：最新预印本，覆盖快但只有预印本；
- S2：引用图谱与影响力，但限流严重；
- Sciverse：片段级证据 + 原文定位 + 被引分页，正好补 S2 的限流缺口。

设计约束：
- 无 token 时所有函数返回空值，不抛异常、不阻塞主流程；
- 所有参数以官方 ``llms.txt`` 与实测返回为准（2026-12 实测），
  文档写错过的字段（如 ``limit`` vs ``top_k``）这里都按实测结果修正；
- 两个检索接口的返回结构**不兼容**，必须用各自的解析器（见下方注释）。
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

import requests

from core.tools.search_result import SearchResults

logger = logging.getLogger(__name__)

_BASE_URL = "https://api.sciverse.space"
_TIMEOUT = 30
# 官方默认 30 次/分钟。这里留一点余量，避免并发检索时被 429 打断。
_RATE_LIMIT_SLEEP = 0.5


def _get_token() -> Optional[str]:
    """读 Sciverse Token。

    官方文档写 ``SCIVERSE_API_TOKEN``，早期代码还认 ``SCIVERSE_TOKEN``。
    两个都读：只认一个会让「按文档配了却静默失效」，这种问题排查极费时间。
    """
    token = os.environ.get("SCIVERSE_API_TOKEN") or os.environ.get("SCIVERSE_TOKEN")
    return token.strip() if token else None


def is_available() -> bool:
    """是否已配置 token（无 token 时所有调用降级为空结果）。"""
    return _get_token() is not None


def _headers() -> dict[str, str]:
    token = _get_token()
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _request_strict(method: str, path: str, *, params=None, json=None, timeout=None):
    """发请求，失败**抛异常**并带 ``sra_call_info``；返回 ``(data, response)``。

    为什么要分成「严格」和「宽松」两条路：两个用途对失败的处理完全不同。

    - ``agentic_search`` / ``read_content`` 等被 ``stages/*/agents.py`` 直接
      调用的接口，失败必须是「返回空」——让研究流程继续跑，不能因为一个
      可选证据源挂了就中断整条流水线。
    - ``search_meta_results`` 要给检索链路产出**显式状态**：限流、超时、
      认证失败必须是 ``error`` + 对应 ``error_class``，而不是被压成
      ``zero``（「没有结果」）。把失败悄悄变成「零结果」，正是本项目
      反复强调要避免的静默失效。

    所以底层只做一件事：把异常原样抛上去（``http_get`` / ``http_post``
    已挂好 ``sra_call_info``），由上层决定吞掉还是上报。
    """
    from core.tools import http as _http

    url = f"{_BASE_URL}{path}"
    timeout = _TIMEOUT if timeout is None else timeout
    if method.upper() == "POST":
        resp = _http.http_post(url, timeout=timeout, json=json, headers=_headers())
    else:
        resp = _http.http_get(url, timeout=timeout, params=params, headers=_headers())
    # 3xx 已由统一出口转成 HTTPError；其余非 2xx 在这里统一转。
    resp.raise_for_status()
    try:
        return resp.json(), resp
    except ValueError as exc:
        # 非 JSON 是 parse_error。挂上调用痕迹，诊断才完整。
        exc.sra_call_info = getattr(resp, "sra_call_info", [])
        raise


def _request(method: str, path: str, **kwargs) -> Optional[dict]:
    """发请求，失败返回 ``None``（客户端对外的统一降级语义）。

    走 ``core/tools/http`` 的统一出口，而不是裸 ``requests``：来源检索的
    代理策略（``SRA_SOURCE_DIRECT``）、调用审计、错误分类，以及测试对
    「所有来源同一出口」的统一 mock，全部收口在 ``core/tools/http.py``。
    先前这里直接调 ``requests.request``，导致 ``SOURCE_FUNCS`` 的契约测试
    对 Sciverse 的 8 个场景全部失效——测试抓不到请求，自然也就验证不了
    错误分类。
    """
    try:
        return _request_strict(method, path, **kwargs)[0]
    except (requests.RequestException, ValueError) as exc:
        # 把服务端的 details 拿出来，比只记状态码有用得多——
        # 字段名写错时它明确会告诉你哪个字段不对。
        detail = ""
        body = getattr(getattr(exc, "response", None), "text", "")
        try:
            payload = exc.response.json()  # type: ignore[union-attr]
            detail = str(payload.get("details") or payload.get("message") or "")[:300]
        except Exception:
            detail = (body or "")[:300]
        logger.warning(
            "Sciverse %s 请求失败 (%s): %s", path, type(exc).__name__, detail or exc
        )
        return None


# ===========================================================================
# 证据数据结构
# ===========================================================================


@dataclass
class SciverseEvidence:
    """一条证据（agentic-search 的片段粒度）。"""

    doc_id: str = ""          # 用于 /content 回读
    unique_id: str = ""       # 用于 /meta-paper-relations
    title: str = ""
    snippet: str = ""         # 证据片段正文（chunk）
    abstract: str = ""
    score: float = 0.0
    offset: int = 0           # 片段在原文中的字符偏移
    page_no: Optional[int] = None
    section_path: str = ""    # 例：`Robust Federated Learning > Abstract`
    source: str = "sciverse"
    authors: list[str] = field(default_factory=list)
    year: Optional[int] = None
    venue: str = ""
    doi: Optional[str] = None
    lang: str = ""
    citation_count: int = 0
    influential_citation_count: int = 0
    primary_topic: str = ""
    primary_topic_domain: str = ""
    chunk_id: str = ""
    has_fulltext: bool = False

    def to_meta_dict(self) -> dict:
        """转成通用的 paper meta dict（兼容 PaperFetchAgent 的入参形状）。

        ``doi`` 与 ``url`` 都剥掉落地页后缀：服务端有时返回
        ``10.1051/itmconf/20258001035/pdf``，直接拼 ``doi.org`` 会得到
        ``https://doi.org/10.1051/itmconf/20258001035/pdf`` —— **点开是 404**。
        去重键那边已经剥过了，但如果只修键不修输出，用户手里拿到的仍是坏链接。
        """
        from core.research_tasks.normalize import normalize_doi

        doi = normalize_doi(self.doi)
        return {
            "title": self.title.strip(),
            "authors": list(self.authors),
            "year": self.year,
            "abstract": self.abstract or self.snippet,
            "doi": doi,
            "venue": self.venue,
            "citation_count": self.citation_count,
            "url": f"https://doi.org/{doi}" if doi else "",
            "arxiv_id": None,
            "source_subquery": "",
            "source": "sciverse",
            "doc_id": self.doc_id,
            "unique_id": self.unique_id,
            "offset": self.offset,
            "page_no": self.page_no,
            "section_path": self.section_path,
            "evidence_score": self.score,
        }


# ===========================================================================
# 解析器：两个接口的返回结构不兼容，必须分开
# ===========================================================================


def _parse_authors_agentic(raw: Any) -> list[str]:
    """agentic-search 的 author 是 ``list[str]``，元素可能是 ``a|b|c`` 串。"""
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    authors: list[str] = []
    for item in raw:
        if isinstance(item, dict):
            # 防御：万一上游改成 dict 形态也不至于丢光作者。
            name = str(item.get("name") or "").strip()
            if name:
                authors.append(name)
            continue
        authors.extend(
            part.strip() for part in str(item).split("|") if part.strip()
        )
    return authors


def _parse_authors_meta(raw: Any) -> list[str]:
    """meta-search 的 author 是 ``list[dict]``，形如 ``{"name": ..., "orcid": ...}``。"""
    if isinstance(raw, str):
        return [raw.strip()] if raw.strip() else []
    if not isinstance(raw, list):
        return []
    authors: list[str] = []
    for item in raw:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
        else:
            name = str(item).strip()
        if name:
            authors.append(name)
    return authors


def _as_int(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def parse_agentic_response(data: dict, source_subquery: str = "") -> list[SciverseEvidence]:
    """解析 ``/agentic-search`` 返回。

    结构（2026-12 实测）::

        {"hits": [{
            "chunk": "...", "chunk_id": "...", "doc_id": "...",
            "unique_id": "paper:10.48550/arxiv.2210.10880",
            "offset": 0, "page_no": 0, "score": 1.01,
            "section_path": "标题 > Abstract",
            "author": ["ching pui wan", "qifeng chen"],   # list[str]
            "doi": "...", "title": "...", "abstract": "...",
            "citation_count": 34, "influential_citation_count": 5,
            "lang": "en", "publication_published_year": 2022,
            "publication_venue_name_unified": "...",
            "primary_topic": "...", "primary_topic_domain": "...",
        }]}
    """
    evidences: list[SciverseEvidence] = []
    for item in (data or {}).get("hits") or []:
        if not isinstance(item, dict):
            continue
        try:
            page_no = item.get("page_no")
            evidences.append(SciverseEvidence(
                doc_id=str(item.get("doc_id") or ""),
                unique_id=str(item.get("unique_id") or ""),
                title=(item.get("title") or "").strip(),
                snippet=item.get("chunk") or item.get("snippet") or "",
                abstract=item.get("abstract") or "",
                score=float(item.get("score") or 0.0),
                offset=_as_int(item.get("offset")),
                # page_no 为 0 时视为「未提供」，避免把第 0 页当成真实页码。
                page_no=_as_int(page_no) or None,
                section_path=str(item.get("section_path") or ""),
                authors=_parse_authors_agentic(item.get("author")),
                year=_as_int(item.get("publication_published_year")) or None,
                venue=str(item.get("publication_venue_name_unified") or ""),
                doi=item.get("doi") or None,
                lang=str(item.get("lang") or ""),
                citation_count=_as_int(item.get("citation_count")),
                influential_citation_count=_as_int(item.get("influential_citation_count")),
                primary_topic=str(item.get("primary_topic") or ""),
                primary_topic_domain=str(item.get("primary_topic_domain") or ""),
                chunk_id=str(item.get("chunk_id") or ""),
            ))
            if source_subquery:
                evidences[-1].source = f"sciverse:{source_subquery}"
        except (TypeError, ValueError, AttributeError) as exc:
            logger.warning("解析 Sciverse agentic hit 失败: %s", exc)
    return evidences


def parse_meta_response(data: dict, source_subquery: str = "") -> list[SciverseEvidence]:
    """解析 ``/meta-search`` 返回。

    与 agentic-search 的差异（实测确认，混用解析器必然出错）：

    ==============  ====================  =====================
    字段            agentic-search        meta-search
    ==============  ====================  =====================
    ``doc_id``      有（可回读全文）       **没有**，只有 unique_id
    ``chunk``       有（证据片段）        没有（只有元数据）
    ``page_no``     有                   没有
    ``author``      list[str]            **list[dict]**
    ==============  ====================  =====================

    所以这里不能取 ``chunk``，作者也不能按字符串切。meta-search 的定位是
    「筛出哪些论文」，要正文证据得再调 agentic-search 或 content。
    """
    evidences: list[SciverseEvidence] = []
    for item in (data or {}).get("results") or []:
        if not isinstance(item, dict):
            continue
        try:
            evidences.append(SciverseEvidence(
                # meta-search 不返回 doc_id，留空；下游要用 content 时
                # 应先用 agentic-search 拿到 doc_id，或按 DOI 再定位。
                doc_id=str(item.get("doc_id") or ""),
                unique_id=str(item.get("unique_id") or ""),
                title=(item.get("title") or "").strip(),
                snippet="",   # 元数据接口没有正文片段
                abstract=item.get("abstract") or "",
                score=float(item.get("relevance_score") or 0.0),
                authors=_parse_authors_meta(item.get("author")),
                year=_as_int(item.get("publication_published_year")) or None,
                venue=str(item.get("publication_venue_name_unified") or ""),
                doi=item.get("doi") or None,
                lang=str(item.get("language") or ""),
                citation_count=_as_int(item.get("citation_count")),
                influential_citation_count=_as_int(item.get("influential_citation_count")),
                primary_topic=str(item.get("primary_topic") or ""),
                primary_topic_domain=str(item.get("primary_topic_domain") or ""),
            ))
            if source_subquery:
                evidences[-1].source = f"sciverse:{source_subquery}"
        except (TypeError, ValueError, AttributeError) as exc:
            logger.warning("解析 Sciverse meta entry 失败: %s", exc)
    return evidences


# ===========================================================================
# meta-catalog：字段自描述
# ===========================================================================


def meta_catalog(timeout: int = _TIMEOUT, include_sample_values: bool = False) -> Optional[dict]:
    """取 meta-search 可用字段与算子，避免字段名硬编码。

    返回 ``{"fields": [...], "default_fields": [...], "filter_operators": [...]}``，
    每个 field 含 ``name / type / filterable / sortable / searchable /
    default_returned / description / sample_values / operators``。
    """
    if not is_available():
        return None
    params = {"include_sample_values": "true"} if include_sample_values else None
    return _request("GET", "/meta-catalog", params=params, timeout=timeout)


def available_field_names(timeout: int = _TIMEOUT) -> set[str]:
    """当前 token 有权使用的字段名集合（构造 filters 前用来校验）。"""
    catalog = meta_catalog(timeout=timeout) or {}
    return {
        str(item.get("name"))
        for item in catalog.get("fields") or []
        if isinstance(item, dict) and item.get("name")
    }


# ===========================================================================
# agentic-search：语义证据检索
# ===========================================================================


def agentic_search(
    query: str,
    max_results: int = 10,
    filters: Optional[dict] = None,
    sub_queries: int = 0,
    source_subquery: str = "",
    timeout: int = _TIMEOUT,
) -> list[SciverseEvidence]:
    """自然语言 → 正文证据片段。

    Args:
        query: 自然语言问题，上限 4096 字符。
        max_results: 返回片段数，官方范围 1–100。
        filters: 语义过滤对象（**不是** FieldFilter 数组）。支持 ``lang``、
            ``title``、``author``、``publication_venue_name_unified``、
            ``publication_venue_type``、``publication_published_year``、
            ``citation_count``、``topics`` 等。年份等数值字段可传单值、
            ``{"gte": 2023}`` 或 ``[2020, 2024]``。
        sub_queries: 查询改写数，0–4。0 表示不改写（更快、更省）。
        source_subquery: 标记来源子问题，便于后续交叉验证。

    Note:
        参数名是 ``top_k`` 而不是 ``limit``。早期代码写成 ``limit``，
        实测会被服务端**静默忽略**（HTTP 200 但永远返回默认 10 条）——
        这类错不会报错，只会让「取 50 条」悄悄变成 10 条。
    """
    if not is_available() or not query.strip() or max_results <= 0:
        return []
    top_k = max(1, min(int(max_results), 100))
    payload: dict[str, Any] = {
        "query": query[:4096],
        "top_k": top_k,
    }
    if filters:
        payload["filters"] = filters
    if sub_queries:
        payload["sub_queries"] = max(0, min(int(sub_queries), 4))
    data = _request("POST", "/agentic-search", json=payload, timeout=timeout)
    if data is None:
        return []
    time.sleep(_RATE_LIMIT_SLEEP)
    evidences = parse_agentic_response(data, source_subquery=source_subquery)
    # 本地再截一次：服务端可能**静默忽略**参数而返回默认 10 条（``limit`` 写错
    # 时就是这个表现）。不截断的话「只要 2 条」会悄悄变成 10 条，把下游的
    # 配额与成本估算全部带偏。
    return evidences[:top_k]


# ===========================================================================
# meta-search：字段化元数据检索
# ===========================================================================


def meta_search(
    query: str = "",
    filters: Optional[Iterable[dict]] = None,
    sort: Optional[Iterable[dict]] = None,
    fields: Optional[Iterable[str]] = None,
    max_results: int = 10,
    page: int = 1,
    source_subquery: str = "",
    timeout: int = _TIMEOUT,
) -> list[SciverseEvidence]:
    """字段化元数据检索（筛选 / 排序 / 分面）。失败返回空列表。

    参数说明见 :func:`search_meta_results`；两者的区别只在失败时要不要
    把错误抛出去——研究流程用这个（降级为空，不中断流水线），检索链路用
    严格版（要显式的 error / error_class）。
    """
    if not is_available() or max_results <= 0:
        return []
    try:
        return list(search_meta_results(
            query=query, filters=filters, sort=sort, fields=fields,
            max_results=max_results, page=page,
            source_subquery=source_subquery, timeout=timeout,
        ))
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Sciverse meta-search 检索失败（query=%r）: %s", query, exc)
        return []


def search_meta_results(
    query: str = "",
    filters: Optional[Iterable[dict]] = None,
    sort: Optional[Iterable[dict]] = None,
    fields: Optional[Iterable[str]] = None,
    max_results: int = 10,
    page: int = 1,
    source_subquery: str = "",
    timeout: int = _TIMEOUT,
) -> SearchResults:
    """``meta-search`` 的**严格版**：失败抛异常，成功返回带诊断的 ``SearchResults``。

    与 :func:`meta_search` 的区别只有一处，但很关键：**失败不吞**。

    检索链路（``ResearchTaskService``）必须能回答「这个来源是没结果，还是
    挂了」。``meta_search`` 把 429／超时／401 全压成空列表，任务层只能记成
    ``zero``（没有结果），用户看到的就是「没找到相关文献」——真实原因被
    掩盖。这里让异常穿上去，由 ``call_source`` 的 ``error_details`` 分类成
    ``rate_limited`` / ``timeout`` / ``authentication``，界面才能给出
    「稍后重试」还是「检查 token」的正确处置。

    返回值额外带上 ``raw_count`` 与 ``parse_errors``：
    - ``raw_count`` 是服务端返回的原始条目数（不是解析后的）；
    - ``parse_errors`` 是被跳过的坏条目数，非零时 ``status="partial"``，
      对应「部分论文解析失败」的降级说明。

    Args:
        query: 模糊词。与 ``sort`` 同传时按字段硬排，``query`` 退化为命中过滤。
        filters: ``FieldFilter`` **数组**，形如
            ``[{"field": "publication_published_year",
                 "operator": "FILTER_OP_GTE", "value": 2023}]``。
            算子全集：``FILTER_OP_EQ/NE/GT/GTE/LT/LTE/IN/NIN/CONTAINS``。
            注意这里和 agentic-search 的 filters 结构完全不同——一个是
            数组、一个是对象，传错会直接 400。
        sort: ``[{"field": "...", "order": "SORT_ORDER_DESC"}]``，可排序字段仅
            ``publication_published_year`` / ``publication_published_date`` /
            ``reference_count`` / ``citation_count`` /
            ``influential_citation_count`` / ``fwci``。
        fields: 投影字段名，须与 meta-catalog 一致。
        max_results: 页大小，1–200。

    Raises:
        requests.RequestException: 网络、超时、限流、认证失败等，已带
            ``sra_call_info``（统一出口挂上的调用痕迹）。
        ValueError: 响应不是合法 JSON（``parse_error``）。

    Warning:
        参数名是 ``page_size``；早期代码用 ``limit``，实测直接
        **HTTP 400 extra_forbidden**——和 agentic-search 的静默忽略不同，
        这个接口会明确报错，整条调用链等于完全不可用。
    """
    if max_results <= 0:
        return SearchResults()
    payload: dict[str, Any] = {
        "page": max(1, int(page)),
        "page_size": max(1, min(int(max_results), 200)),
    }
    if (query or "").strip():
        payload["query"] = query.strip()[:2048]
    if filters:
        payload["filters"] = list(filters)
    if sort:
        payload["sort"] = list(sort)
    if fields:
        payload["fields"] = list(fields)
    data, resp = _request_strict("POST", "/meta-search", json=payload, timeout=timeout)
    time.sleep(_RATE_LIMIT_SLEEP)
    raw_items = (data or {}).get("results") or []
    evidences = parse_meta_response(data or {}, source_subquery=source_subquery)
    # 与 agentic-search 同理：服务端可能返回超出页大小的条目，本地再截一次，
    # 保证「要几条给几条」这条契约不依赖服务端是否守规矩。
    page_size = payload["page_size"]
    evidences = evidences[:page_size]
    return SearchResults(
        evidences,
        response=resp,
        raw_count=len(raw_items) if isinstance(raw_items, list) else len(evidences),
        # 原始条目数多于解析成功数 → 有坏条目被跳过，状态降为 partial。
        parse_errors=(
            max(0, len(raw_items) - len(evidences)) if isinstance(raw_items, list) else 0
        ),
    )


def build_year_filter(year_from: Optional[int] = None,
                      year_to: Optional[int] = None) -> list[dict]:
    """构造年份过滤（meta-search 的 FieldFilter 数组形态）。

    年份是最高频的筛选条件，单独封一层：调用方不用记 ``FILTER_OP_GTE``
    这种算子全名，也不会把单值和区间写错。
    """
    result: list[dict] = []
    if year_from is not None:
        result.append({"field": "publication_published_year",
                       "operator": "FILTER_OP_GTE", "value": int(year_from)})
    if year_to is not None:
        result.append({"field": "publication_published_year",
                       "operator": "FILTER_OP_LTE", "value": int(year_to)})
    return result


# ===========================================================================
# meta-paper-relations：引用 / 被引 / 相关工作
# ===========================================================================

RELATION_CITATIONS = "CITATIONS"        # 谁引用了这篇
RELATION_REFERENCES = "REFERENCES"      # 这篇引用了谁
RELATION_RELATED = "RELATED_WORKS"      # 相关工作
_RELATIONS = {RELATION_CITATIONS, RELATION_REFERENCES, RELATION_RELATED}


def paper_relations(
    unique_id: str,
    relation: str = RELATION_CITATIONS,
    page: int = 1,
    page_size: int = 25,
    timeout: int = _TIMEOUT,
) -> dict:
    """分页取论文的引用 / 被引 / 相关工作。

    这是接 S2（Semantic Scholar）的关键理由：S2 的引用图谱限流严重，
    而这里按 ``unique_id`` 分页给完整列表，高被引论文也能翻到底。

    Args:
        unique_id: 元数据全局唯一 ID（来自 agentic-search / meta-search）。
            **不要传 doc_id**——两者不通用，这是文档明确标注的坑。
        relation: ``CITATIONS`` / ``REFERENCES`` / ``RELATED_WORKS``。
        page / page_size: 页码与页大小（1–200）。

    Returns:
        ``{"items": [...], "total_count": int, "total_pages": int}``；
        失败或无 token 返回空结构。
    """
    empty = {"items": [], "total_count": 0, "total_pages": 0}
    if not is_available() or not unique_id.strip():
        return empty
    if relation not in _RELATIONS:
        logger.warning("Sciverse paper_relations 未知关系类型: %r", relation)
        return empty
    data = _request("POST", "/meta-paper-relations", json={
        "unique_id": unique_id.strip(),
        "relation": relation,
        "page": max(1, int(page)),
        "page_size": max(1, min(int(page_size), 200)),
    }, timeout=timeout)
    if data is None:
        return empty
    return {
        "items": [item for item in data.get("items") or [] if isinstance(item, dict)],
        "total_count": _as_int(data.get("total_count")),
        "total_pages": _as_int(data.get("total_pages")),
    }


# ===========================================================================
# content：原文分页读取
# ===========================================================================


def read_content(
    doc_id: str,
    offset: int = 0,
    limit: int = 700,
    timeout: int = _TIMEOUT,
) -> Optional[str]:
    """按字符偏移读一段原文。

    Note:
        参数名是 ``limit``，早期代码写 ``length``，实测被**静默忽略**——
        不管传多少都返回默认的 700 字符，看起来「读到了」其实被截断了。
    """
    if not is_available() or not doc_id:
        return None
    data = _request("GET", "/content", params={
        "doc_id": doc_id, "offset": max(0, int(offset)), "limit": max(1, int(limit)),
    }, timeout=timeout)
    if data is None:
        return None
    return data.get("text") or ""


def read_full_text(
    doc_id: str,
    limit_per_call: int = 700,
    max_chars: int = 200_000,
    timeout: int = _TIMEOUT,
) -> str:
    """按 ``next_offset`` 协议把全文读完。

    官方分页协议：``offset=0`` 起读，``more=true`` 时拿 ``next_offset``
    继续，``more=false`` 停止。按码点切分，所以不会切坏 Unicode 字符。

    ``max_chars`` 是保险丝：全文可能几十万字符，无节制读完会拖垮请求。
    需要完整全文时应分段处理，而不是一次拉满。
    """
    if not is_available() or not doc_id:
        return ""
    buffer: list[str] = []
    offset = 0
    total = 0
    while total < max_chars:
        data = _request("GET", "/content", params={
            "doc_id": doc_id, "offset": offset, "limit": limit_per_call,
        }, timeout=timeout)
        if data is None:
            break
        text = data.get("text") or ""
        buffer.append(text)
        total += len(text)
        if not data.get("more"):
            break
        next_offset = _as_int(data.get("next_offset"))
        # 防御：服务端不给新偏移时立刻停，否则会死循环重复拉同一段。
        if next_offset <= offset:
            break
        offset = next_offset
    return "".join(buffer)
