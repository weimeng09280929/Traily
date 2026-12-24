"""OpenAlex 论文检索工具。

用于在 arXiv 暂时不可用或 Semantic Scholar 匿名接口限流时提供稳定回退。
OpenAlex 为公开学术图谱，不需要 API Key；返回结果仍需经过方向相关性校验。
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from typing import Optional

import requests

from core.tools.http import http_get
from core.tools.search_result import SearchResults

logger = logging.getLogger(__name__)

_OPENALEX_API = "https://api.openalex.org/works"
_CONTACT = "sciresearch.agent@outlook.com"
_HEADERS = {"User-Agent": f"SciResearchAgent/1.0 (mailto:{_CONTACT})"}


@dataclass
class OpenAlexAuthor:
    name: str
    openalex_id: str
    orcid: str
    institutions: list[str]


@dataclass
class OpenAlexPaper:
    openalex_id: str
    title: str
    authors: list[str] = field(default_factory=list)
    year: Optional[int] = None
    abstract: str = ""
    venue: str = ""
    arxiv_id: Optional[str] = None
    doi: Optional[str] = None
    citation_count: int = 0
    url: str = ""
    pdf_url: str = ""
    source_subquery: str = ""
    author_details: list[OpenAlexAuthor] = field(default_factory=list)
    landing_url: str = ""
    work_type: str = ""
    source_type: str = ""
    source_id: str = ""
    issn: list[str] = field(default_factory=list)
    issn_l: str = ""
    raw_venue: str = ""
    location_version: str = ""
    location_doi: str = ""

    def to_meta_dict(self) -> dict:
        return {
            "title": self.title.strip(),
            "authors": list(self.authors),
            "year": self.year,
            "abstract": self.abstract,
            "arxiv_id": self.arxiv_id,
            "doi": self.doi,
            "venue": self.venue,
            "citation_count": self.citation_count,
            "url": self.url,
            "pdf_url": self.pdf_url,
            "source_subquery": self.source_subquery,
        }


def _plain_doi(value: str) -> str:
    return re.sub(r"^https?://(?:dx\.)?doi\.org/", "", value or "", flags=re.I)


def _abstract_from_index(index: object) -> str:
    """把 OpenAlex 的倒排摘要还原为普通文本。"""
    if not isinstance(index, dict) or not index:
        return ""
    positions: list[tuple[int, str]] = []
    for word, offsets in index.items():
        if not isinstance(offsets, list):
            continue
        for offset in offsets:
            if isinstance(offset, int):
                positions.append((offset, str(word)))
    return " ".join(word for _, word in sorted(positions))


def search_openalex(
    query: str,
    max_results: int = 10,
    source_subquery: str = "",
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    timeout: int = 30,
    author_id: str | None = None,
) -> list[OpenAlexPaper]:
    """按关键词搜索 OpenAlex；失败时返回空列表。"""
    cleaned = re.sub(r"[?:\"']", " ", query or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if author_id is not None and not re.fullmatch(r"A[1-9]\d*", author_id):
        raise ValueError("OpenAlex 作者标识无效")
    if not cleaned and not author_id:
        return []

    params: dict[str, object] = {
        "per-page": min(max(1, max_results), 100),
    }
    if cleaned:
        params["search"] = cleaned
    filters = []
    if author_id:
        filters.append("authorships.author.id:" + author_id)
    else:
        params["mailto"] = _CONTACT
    if year_from is not None:
        filters.append(f"from_publication_date:{int(year_from)}-01-01")
    if year_to is not None:
        filters.append(f"to_publication_date:{int(year_to)}-12-31")
    if filters:
        params["filter"] = ",".join(filters)

    headers = dict(_HEADERS)
    if key := os.environ.get("OPENALEX_API_KEY", "").strip():
        headers["Authorization"] = f"Bearer {key}"
    resp = None
    try:
        resp = http_get(_OPENALEX_API, params=params, headers=headers, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        items = payload["results"]
        if not isinstance(items, list):
            raise ValueError("results is not a list")
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
        if isinstance(exc, RuntimeError) and getattr(exc, "reason", None) != "local_calls_disabled":
            raise
        logger.warning("OpenAlex 检索失败（query=%r）: %s", query, exc)
        return SearchResults.failure(exc,resp)

    papers: list[OpenAlexPaper] = []
    for item in items:
        try:
            if not item.get("title"):
                continue
            primary = item.get("primary_location") or {}
            best_oa = item.get("best_oa_location") or {}
            source = primary.get("source") or {}
            ids = item.get("ids") or {}
            author_details = []
            for entry in item.get("authorships") or []:
                author = entry.get("author") or {}
                name = (author.get("display_name") or "").strip()
                if name:
                    affiliations = [value.strip() for value in entry.get("raw_affiliation_strings") or []
                                    if isinstance(value, str) and value.strip()]
                    institutions = list(dict.fromkeys(affiliations or [
                        inst["display_name"] for inst in entry.get("institutions") or []
                        if inst.get("display_name")
                    ]))
                    author_details.append(OpenAlexAuthor(name, author.get("id") or "",
                                                         author.get("orcid") or "", institutions))
            doi = _plain_doi(item.get("doi") or "")
            landing = (primary.get("landing_page_url") or "").strip()
            url = (f"https://doi.org/{doi}" if doi else landing) or (item.get("id") or "")
            pdf_url = (best_oa.get("pdf_url") or primary.get("pdf_url") or "").strip()
            arxiv = ids.get("arxiv") or ""
            arxiv_id = arxiv.rsplit("/", 1)[-1] if arxiv else None
            papers.append(OpenAlexPaper(
                openalex_id=item.get("id") or "",
                title=(item.get("title") or "").strip(),
                authors=[author.name for author in author_details],
                year=item.get("publication_year"),
                abstract=_abstract_from_index(item.get("abstract_inverted_index")),
                venue=source.get("display_name") or "",
                arxiv_id=arxiv_id,
                doi=doi or None,
                citation_count=item.get("cited_by_count") or 0,
                url=url,
                pdf_url=pdf_url,
                source_subquery=source_subquery,
                author_details=author_details,
                landing_url=landing,
                work_type=item.get("type") or "",
                source_type=source.get("type") or "",
                source_id=source.get("id") or "",
                issn=source.get("issn") or [],
                issn_l=source.get("issn_l") or "",
                raw_venue=primary.get("raw_source_name") or "",
                location_version=primary.get("version") or "",
                location_doi=_plain_doi(primary.get("doi") or ""),
            ))
        except (AttributeError, TypeError, ValueError) as exc:
            logger.warning("解析 OpenAlex 论文失败: %s", exc)
    return SearchResults(papers, response=resp, raw_count=len(items),
                         parse_errors=len(items)-len(papers), available=(payload.get("meta") or {}).get("count"))
