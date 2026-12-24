"""Bibliographic records, using the existing audited source HTTP boundary."""
from urllib.parse import quote

from core.tools.http import http_get
from core.tools.crossref_search import _HEADERS, _first, _year


def crossref_record(item):
    authors = item.get("author") or []
    return {
        "provider": "Crossref", "source_url": "https://api.crossref.org/works/" + quote(item["DOI"], safe=""),
        "title": _first(item.get("title")), "authors": [
            " ".join(filter(None, (a.get("given"), a.get("family")))) or a.get("name", "")
            for a in authors],
        "year": _year(item), "venue": _first(item.get("container-title")),
        "work_type": item.get("type", ""), "doi": item["DOI"],
        "issn": item.get("ISSN", []), "issn_types": item.get("issn-type", []),
        "orcids": [a.get("ORCID") for a in authors],
        "openalex_id": None, "source_id": None, "source_type": None,
        "relations": item.get("relation") or {},
    }


def openalex_record(item):
    location = item.get("primary_location") or {}
    source = location.get("source") or {}
    authors = [(a.get("author") or {}) for a in item.get("authorships", [])]
    return {
        "provider": "OpenAlex", "source_url": item["id"],
        "title": item.get("title") or "", "authors": [a.get("display_name", "") for a in authors],
        "year": item.get("publication_year"), "venue": source.get("display_name") or "",
        "work_type": item.get("type") or "", "doi": item.get("doi") or "",
        "issn": source.get("issn") or [], "issn_types": [],
        "orcids": [a.get("orcid") for a in authors], "source_id": source.get("id"),
        "openalex_id": item["id"], "source_type": source.get("type"),
        "issn_l": source.get("issn_l"), "relations": {},
        "landing_url": location.get("landing_page_url") or "",
        "raw_venue": location.get("raw_source_name") or "",
        "location_version": location.get("version") or "",
    }


def lookup(provider, doi, title):
    """Send identifiers only. No abstracts, PDFs, notes, or project background."""
    if provider == "Crossref":
        url = "https://api.crossref.org/works"
        params = {"query.title": title, "rows": 4}
        if doi:
            url += "/" + quote(doi, safe="")
            params = None
        response = http_get(url, params=params, headers=_HEADERS, timeout=10)
        if doi and response.status_code == 404:
            return []
        response.raise_for_status()
        message = response.json()["message"]
        items = [message] if doi else message["items"]
        return [crossref_record(item) for item in items[:4]]
    url = "https://api.openalex.org/works"
    params = {"filter": "doi:https://doi.org/" + doi, "per-page": 4} if doi else {"search": title, "per-page": 4}
    response = http_get(url, params=params, headers=_HEADERS, timeout=10)
    response.raise_for_status()
    return [openalex_record(item) for item in response.json()["results"][:4]]
