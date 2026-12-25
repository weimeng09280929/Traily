"""候选去重与标识规范化。

优先按规范化 DOI、arXiv 标识或可靠来源 ID 去重，再使用规范化标题的
精确相等辅助比较。不使用相似度：相似标题可能是不同研究，不得因此合并。
"""

from __future__ import annotations

import re
import unicodedata

_DOI_PREFIX = re.compile(r"^https?://(?:dx\.)?doi\.org/", re.I)
_ARXIV_VERSION = re.compile(r"v\d+$", re.I)
_NOISE = re.compile(r"[^\w]+", re.UNICODE)
# arXiv 给每篇预印本分配的 DataCite DOI：``10.48550/arxiv.1911.07963``。
# 它和 ``arXiv:1911.07963`` 是同一篇论文的两个写法，不是出版 DOI。
_ARXIV_DOI = re.compile(r"^10\.48550/arxiv\.(.+)$", re.I)

# DOI 的**渲染/落地页后缀**：``10.1051/itmconf/20258001035/pdf``。
# 服务端有时把落地页路径拼在 DOI 后面当 DOI 返回。
#
# 这里剥它有两个作用，缺一个都会留下问题：
#
# 1. **去重键**——不剥的话 ``.../pdf`` 与本体是两个不同的键，同一篇留两条。
# 2. **输出值**——不剥的话用户拿到的 DOI 带 ``/pdf``，点 ``doi.org/<这个>``
#    会落到错误页面。只修去重键、不修输出值，结果里仍是脏 DOI。
#
# 与 ``core/tools/sciverse_source.py`` 的同名常量保持一致；那边决定「来源内部
# 怎么合并」，这里决定「跨源合并与最终入库的 DOI 长什么样」。
_RENDER_SUFFIX = re.compile(r"/(?:pdf|full|abstract|html|epdf|fulltext)$", re.I)
# DOI 前缀固定是 ``10.<注册号>/``，剥完仍匹配才算剥对了。这道守卫防的是把
# ``10.1000/pdf`` 这种「pdf 本身就是后缀名」的合法 DOI 剥成 ``10.1000``。
_DOI_SHAPE = re.compile(r"^10\.\d{4,9}/\S+$")


def strip_doi_render_suffix(doi: str) -> str:
    """剥掉 DOI 尾部的落地页后缀；剥完不像 DOI 就原样返回。"""
    stripped = _RENDER_SUFFIX.sub("", doi)
    if stripped and stripped != doi and _DOI_SHAPE.match(stripped):
        return stripped
    return doi


def normalize_doi(value: str | None) -> str:
    if not value:
        return ""
    cleaned = _DOI_PREFIX.sub("", str(value).strip())
    cleaned = strip_doi_render_suffix(cleaned.lower().rstrip("."))
    return cleaned


def arxiv_id_from_doi(value: str | None) -> str:
    """从 arXiv 的 DataCite DOI 取出 arXiv 标识；非 arXiv DOI 返回 ``""``。

    为什么必须做这一步归一：不同来源给**同一篇论文**的标识并不统一——
    Sciverse、OpenAlex 这类元数据源走 ``doi`` 字段给出
    ``10.48550/arxiv.1911.07963``，而 arXiv 源走 ``arxiv_id`` 字段给出
    ``1911.07963``。两条记录一个只有 DOI、一个只有 arXiv ID，去重时算出
    两个不同的 key，同一篇论文就会入库两次。

    这不是理论问题：实测「backdoor attack federated learning」三源合并时，
    24 条候选里就藏着这样一对（``Can You Really Backdoor Federated
    Learning?``），表面看「合并前后都是 24 条」很正常，实际已经重复。
    """
    match = _ARXIV_DOI.match(normalize_doi(value))
    return _ARXIV_VERSION.sub("", match.group(1)).lower() if match else ""


def normalize_arxiv_id(value: str | None) -> str:
    if not value:
        return ""
    cleaned = str(value).strip()
    cleaned = re.sub(r"^https?://arxiv\.org/(abs|pdf)/", "", cleaned, flags=re.I)
    cleaned = re.sub(r"^arxiv:", "", cleaned, flags=re.I)
    # 也接受直接传 arXiv 的 DataCite DOI：调用方不该被迫记住两种形态。
    if from_doi := arxiv_id_from_doi(cleaned):
        return from_doi
    return _ARXIV_VERSION.sub("", cleaned).lower()


def normalize_title(value: str | None) -> str:
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).casefold()
    return _NOISE.sub(" ", text).strip()


def _identity(candidate: dict) -> tuple[str, str, str]:
    """返回 (doi, arxiv_id, normalized_title) 三级标识。

    关键处理：**arXiv 的 DataCite DOI 不当出版 DOI 用**。

    ``10.48550/arxiv.1911.07963`` 只是 arXiv 给预印本的一个 DOI 写法，语义上
    等同于 ``arXiv:1911.07963``。若把它留在 ``doi`` 位，同一篇论文会出现：

    - Sciverse 记录 → ``doi=10.48550/arxiv.1911.07963``，无 ``arxiv_id``；
    - arxiv 记录   → 无 ``doi``，``arxiv_id=1911.07963``。

    两条算出不同 key，去重失效、论文重复入库。所以这里把它归一到 ``arxiv``
    位（``doi`` 位让位给真正的出版 DOI，如果没有出版 DOI 就留空）。
    """
    doi = normalize_doi(candidate.get("doi"))
    arxiv = normalize_arxiv_id(candidate.get("arxiv_id"))
    # DOI 是 arXiv DataCite 形态时并入 arxiv 标识，doi 位不再重复占位。
    if doi and (embedded := arxiv_id_from_doi(doi)):
        arxiv = arxiv or embedded
        doi = ""
    return (doi, arxiv, normalize_title(candidate.get("title")))


def dedupe_candidates(raw: list[dict]) -> list[dict]:
    """合并同一论文的多来源记录；不因标题相似合并不同研究。

    合并策略：
    - DOI 或 arXiv ID 相同 => 同一论文，合并来源与检索记录；
    - DOI/arXiv 缺失时，规范化标题精确相等才合并（保守）；
    - 三项标识全空且标题为空的记录按来源外部 ID 去重，不与人工判断混淆。
    """
    merged: dict[tuple, dict] = {}
    order: list[tuple] = []
    for candidate in raw or []:
        doi, arxiv, title = _identity(candidate)
        if doi:
            key = ("doi", doi)
        elif arxiv:
            key = ("arxiv", arxiv)
        elif title:
            key = ("title", title)
        else:
            key = ("external", str(candidate.get("external_id") or id(candidate)))
        if key in merged:
            existing = merged[key]
            sources = existing.setdefault("sources", [existing.get("source")])
            if candidate.get("source") not in sources:
                sources.append(candidate.get("source"))
            # 只补缺失字段，不覆盖已有更完整元数据；冲突信息保留出处。
            for field in ("abstract", "year", "venue", "url", "pdf_url", "authors"):
                incoming = candidate.get(field)
                current = existing.get(field)
                if incoming and not (current if not isinstance(current, list) else current):
                    existing[field] = incoming
                elif incoming and current and field in ("abstract", "venue", "year") and incoming != current:
                    conflicts = existing.setdefault("field_conflicts", {})
                    conflicts[field] = sorted({str(current), str(incoming)})
            if candidate.get("has_abstract"):
                existing["has_abstract"] = True
            existing.setdefault("queries", [])
            if candidate.get("query") and candidate["query"] not in existing["queries"]:
                existing["queries"].append(candidate["query"])
        else:
            record = dict(candidate)
            # 用**归一后的** DOI 覆写输出值，而不是保留原文。
            #
            # 建键用的是归一值，但输出若仍是 ``10.1051/.../pdf``，用户拿到的
            # DOI 就是脏的，点 ``doi.org/<它>`` 会 404。去重键修好、输出值没修
            # 是一种很隐蔽的半修：结果条数对了，链接仍然是坏的。
            if doi:
                record["doi"] = doi
            record["sources"] = [candidate.get("source")] if candidate.get("source") else []
            record["queries"] = [candidate["query"]] if candidate.get("query") else []
            merged[key] = record
            order.append(key)
    return [merged[key] for key in order]
