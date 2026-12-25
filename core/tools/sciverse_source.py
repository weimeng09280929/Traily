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
import re
import unicodedata

from core.tools.sciverse_search import (
    build_year_filter,
    is_available,
    search_meta_results,
)
from core.tools.search_result import SearchResults, error_details

logger = logging.getLogger(__name__)

# 补充材料 / 分册的 DOI 后缀：``10.1021/acsami.9b03726.s001``。
# 它和正文 DOI ``10.1021/acsami.9b03726`` 是同一篇论文。
_SUPPLEMENT_SUFFIX = re.compile(r"\.s\d{1,3}$", re.I)

# DOI 的**渲染/落地页后缀**：``10.1051/itmconf/20258001035/pdf``。
# 服务端有时把落地页路径拼在 DOI 后面当 DOI 返回，于是同一个 DOI 出现两种
# 写法，去重键不同、结果里留两条。实测命中的是 ``/pdf``；``/full``、
# ``/abstract``、``/html`` 是同一类落地页视图，一并剥掉。
#
# 剥之前必须确认「剥完仍像合法 DOI」：DOI 的前缀固定是 ``10.<注册号>/``，
# 所以剥完只要还匹配 ``^10\.\d{4,9}/.+`` 就说明剥掉的是后缀而不是 DOI 主体
# （例如 ``10.1000/pdf`` 这种把 pdf 当后缀名用的合法 DOI 不会被误剥成空）。
_RENDER_SUFFIX = re.compile(r"/(?:pdf|full|abstract|html|epdf|fulltext)$", re.I)
_DOI_SHAPE = re.compile(r"^10\.\d{4,9}/\S+$")


def _strip_doi_render_suffix(doi: str) -> str:
    """剥掉 DOI 尾部的落地页后缀；剥完不像 DOI 就原样返回。"""
    stripped = _RENDER_SUFFIX.sub("", doi)
    if stripped and stripped != doi and _DOI_SHAPE.match(stripped):
        return stripped
    return doi


def _dedupe_key(evidence) -> str:
    """同一篇论文的稳定去重键。

    为什么需要单独一层：``meta-search`` **不返回 doc_id**（只有 agentic-search
    有），所以没法用文档 ID 去重。实测服务端会把一篇论文的补充材料作为独立
    记录返回，DOI 只多一个 ``.s001`` 后缀、标题几乎逐字相同：

        10.1021/acsami.9b03726.s001  "Stable Cycling LithiumSulfur Solid Batteries"
        10.1021/acsami.9b03726.s002  "Stable Cycling LithiumSulfur Solid Batteries"
        10.1021/acsami.9b03726       "Stable Cycling Lithium–Sulfur Solid Batteries"

    不去重的话，一篇论文在候选里出现三次，用户会误当成三项独立证据。

    优先级：剥掉补充材料 / 渲染后缀的 DOI → 原始 DOI → unique_id → 规范化标题。
    退化到标题是最后兜底：宁可偶尔多留一条，也不要因缺标识把不同研究并掉。

    Warning:
        这里**刻意不**在「有 unique_id 但没 DOI」时退到标题。同题不同版本
        （DistDGL 会议版 ``10.1109/ia351965.2020.00011`` 与预印本
        ``10.48550/arxiv.2010.05337``，标题逐字相同）必须各自保留，否则
        用户看不出手里这份是会议版还是预印本。缺 DOI 的重复由
        :func:`_merge_by_identical_title` 单独处理，那里有「至多一条有 DOI」
        这个更严格的合并前提。
    """
    doi = (evidence.doi or "").strip().lower()
    if doi:
        base = _strip_doi_render_suffix(_SUPPLEMENT_SUFFIX.sub("", doi))
        return f"doi:{base}" if base else f"doi:{doi}"
    if evidence.unique_id:
        return f"uid:{evidence.unique_id.strip().lower()}"
    # 标题兜底：只做去空白与大小写归一，不做相似度匹配——
    # 相似标题可能是不同研究，不能因此合并。
    return "title:" + re.sub(r"\s+", " ", (evidence.title or "").strip().lower())


# 比对标题用的归一：NFKC 折叠连字（``Organosulﬁde`` → ``Organosulfide``）
# 与全角标点，再把所有非字母数字压成单空格。
# 只用于「判定两条记录是否同一篇」，不参与 _dedupe_key 的建键逻辑。
#
# 正则必须用 ``[^\w]+``（Unicode 感知），**不能**写成 ``[^a-z0-9]+``。
# 踩过的坑：``[^a-z0-9]+`` 会把汉字全部当噪声抹掉，导致
#   「基于GPU的分子动力学势函数…」→ ``"gpu"``
#   「基于GPU的深度学习推荐系统…」→ ``"gpu"``
# 两篇完全不同的中文论文归一出同一个键，被静默合并成一条、丢掉一篇。
# 纯中文标题则被抹成空串，直接跳过标题合并——中文重复永远修不掉。
# 同一仓库的 ``core/research_tasks/normalize.py`` 用的就是 ``[^\w]+``，照它来。
_TITLE_NOISE = re.compile(r"[^\w]+", re.UNICODE)
_LIGATURES = (
    ("\ufb00", "ff"), ("\ufb01", "fi"), ("\ufb02", "fl"),
    ("\ufb03", "ffi"), ("\ufb04", "ffl"),
)


def _normalized_title(evidence) -> str:
    """把标题归一成可精确比较的形式（空标题返回空串）。"""
    title = unicodedata.normalize("NFKC", (evidence.title or "")).lower()
    for ligature, replacement in _LIGATURES:
        title = title.replace(ligature, replacement)
    return _TITLE_NOISE.sub(" ", title).strip()


def _merge_by_identical_title(kept: list) -> tuple[list, int]:
    """第二段判定：把「同题、且至多一条有 DOI」的记录并成一条。

    为什么必须在 ``_dedupe_key`` 之外单独做
    --------------------------------------
    第 1 段按 DOI/uid 建键，天然分不开这三种情况（实测 8 个样本全部命中）：

    1. 一条有 DOI、一条没有 → ``doi:xxx`` vs ``uid:paper:xxx``，永远不同键；
    2. 两条都没有 DOI       → 各自按不同 ``unique_id`` 分键；
    3. DOI 带落地页后缀     → 第 1 段已处理（见 ``_strip_doi_render_suffix``）。

    但**不能**把这些情况塞进 ``_dedupe_key`` 的「无 DOI 退到标题」，因为那会
    把同题异 DOI 的版本对也一起并掉：

        DistDGL 会议版  doi=10.1109/ia351965.2020.00011
        DistDGL 预印本  doi=10.48550/arxiv.2010.05337

    两者标题逐字相同，却是有意要分开保留的（用户需要知道是哪个版本）。所以
    这里加一条硬前提：**两条都有 DOI 且 DOI 不同 → 一律不合并**。只有
    「同题 + 至多一条有 DOI」才合并，那种情况下不存在可丢失的版本信息。

    Args:
        kept: 第 1 段去重后的记录列表（保持原顺序）。

    Returns:
        ``(合并后的列表, 合并条数)``。顺序按每组第一次出现的位置，组内保留
        被引数最高的一条。
    """
    groups: dict[str, int] = {}      # 归一化标题 -> merged 中的下标
    merged: list = []
    merged_dois: list[str] = []      # 与 merged 平行的 DOI（已归一）
    for evidence in kept:
        title_key = _normalized_title(evidence)
        doi = _strip_doi_render_suffix(
            _SUPPLEMENT_SUFFIX.sub("", (evidence.doi or "").strip().lower())
        )
        if not title_key or title_key not in groups:
            # 空标题不参与标题合并：它连「是不是同一篇」都无从判断，
            # 交给上层按解析失败处理（见 search_sciverse 的空标题分支）。
            if title_key:
                groups[title_key] = len(merged)
            merged.append(evidence)
            merged_dois.append(doi)
            continue
        index = groups[title_key]
        existing_doi = merged_dois[index]
        if doi and existing_doi and doi != existing_doi:
            # 版本对：两条都有 DOI 且不同，有意分开保留。
            # 注意此时仍要把这条放进 groups 之外——它不能覆盖已有标题键，
            # 否则后续同题记录会并到错误的代表上。追加为新的一条，且不再
            # 用该标题建键（后续同题无 DOI 记录归到先出现的那一组）。
            merged.append(evidence)
            merged_dois.append(doi)
            continue
        # 至多一条有 DOI：同一篇论文的两条记录，保留被引最高的那条。
        #
        # 被引数相同时优先保留**带 DOI** 的那条：DOI 是下游入库、跨源合并、
        # 追溯原文的唯一稳定标识，把有 DOI 的记录换成没 DOI 的会平白丢掉这个
        # 信息。这条只在完全平局时生效，不改变「取被引最高」的主规则。
        current = merged[index]
        current_citations = current.citation_count or 0
        candidate_citations = evidence.citation_count or 0
        if candidate_citations > current_citations or (
            candidate_citations == current_citations and doi and not existing_doi
        ):
            merged[index] = evidence
            merged_dois[index] = doi or existing_doi
    return merged, len(kept) - len(merged)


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
            # **不要传 sort**。这是实测踩出来的坑，不是保守选择。
            #
            # 一旦传 sort，``query`` 就退化成「宽松命中过滤」，服务端返回的是
            # 该过滤集里按指定字段排序的前 N 条，而不是与查询最相关的前 N 条。
            # 实测同一个 query：
            #   - 不传 sort：BaFFLe / RBBD / Silent Poisoning 等高相关论文；
            #   - 传 citation_count 降序：ResNet / Random Forests / LSTM /
            #     U-Net —— 被引几十万的经典论文，与「联邦学习后门攻击」无关。
            # 更麻烦的是它**看起来像正常的零结果**：状态 ok、条数正确、摘要齐全，
            # 只有把标题读一遍才发现全错。用「backdoor attack federated
            # learning」这个查询时恰好还能返回相关内容，所以早期测试没抓到。
            #
            # 需要按影响力筛选时，应在拿到相关性结果之后再排（见 rank_candidates），
            # 不能用 sort 替换相关性检索本身。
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

    # ① 没标题的条目对候选发现没有价值：后续筛选只能靠标题和摘要，
    #    留着只会让「零可读资料」的统计失真。这类条目计入 parse_errors，
    #    这样 call_source 才会把它翻成「N 条结果解析失败」的降级说明。
    # ② 同一篇论文的补充材料会作为独立记录返回（DOI 带 .s001/.s002 后缀），
    #    标题几乎一模一样。它们不是不同研究，必须并掉——否则一篇论文在候选
    #    列表里出现三次，用户会误以为是三项独立证据。保留被引最高的那条
    #    （通常是不带后缀的正文 DOI），其余作为重复计数。
    kept: list = []
    seen: dict[str, int] = {}       # 去重键 -> kept 中的下标
    duplicates = 0
    for evidence in results:
        title = (evidence.title or "").strip()
        if not title:
            # 缺标题的条目算解析失败，不计入重复。
            results.parse_errors += 1
            continue
        key = _dedupe_key(evidence)
        if key in seen:
            # 同一篇论文再来一次：只按被引数择优，不新增第二份。
            index = seen[key]
            if (evidence.citation_count or 0) > (kept[index].citation_count or 0):
                kept[index] = evidence
            duplicates += 1
            continue
        seen[key] = len(kept)
        kept.append(evidence)

    # 第二段：第 1 段按 DOI/uid 建键，分不开「一条有 DOI、一条没有」和
    # 「两条都没有 DOI」这两种同题重复，所以这里再按归一化标题并一次。
    # 详见 _merge_by_identical_title 的说明与「两条都有 DOI 且不同 → 不合并」
    # 这条硬前提（版本对必须保留）。
    kept, title_merged = _merge_by_identical_title(kept)
    duplicates += title_merged

    # 落地页后缀（``/pdf``）在记录上就地剥掉，不要只在去重键里剥。
    #
    # 键归一能保证「同一篇只留一条」，但保留下来的那条 ``doi`` 仍是原文，
    # 于是输出里仍带 ``/pdf``，用户点 ``doi.org/<它>`` 会 404。这里是唯一
    # 能一次覆盖所有出口的位置：``to_meta_dict`` 与后续跨源合并都从
    # ``evidence.doi`` 取值。
    #
    # 用 ``_strip_doi_render_suffix`` 而不是另写一份正则：它带「剥完仍匹配
    # DOI 形状」的守卫，``10.1000/pdf`` 这种合法 DOI 不会被剥残。
    for evidence in kept:
        raw = (evidence.doi or "").strip()
        if raw:
            cleaned = _strip_doi_render_suffix(raw)
            if cleaned != raw:
                evidence.doi = cleaned

    del results[:]
    results.extend(kept)
    if kept:
        # 有可用条目就算 ok；坏条目记在 parse_errors，重复条目记在 degraded。
        # 重复**不算解析失败**：那是服务端把补充材料当独立记录返回，
        # 不是我们解不开的数据，混进 parse_errors 会让「N 条解析失败」的
        # 提示词不达意。
        results.status = "partial" if results.parse_errors else "ok"
        if duplicates:
            results.degraded = f"已合并 {duplicates} 条同一论文的重复记录"
    else:
        # 全部被丢弃：要么真的零结果，要么返回的全是无效条目。
        results.status = "error" if results.parse_errors else "zero"
    return results
