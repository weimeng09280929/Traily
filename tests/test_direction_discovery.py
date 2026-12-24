"""Direction discovery regression tests. All source responses here are replayed."""

import pytest

from core.tools import crossref_search, openalex_search
from tests.test_project_conversations import chat, create


def _response(payload, status=200):
    import requests

    response = requests.Response()
    response.status_code = status
    response.json = lambda: payload
    return response


def _works(*papers):
    return _response({"results": list(papers), "meta": {"count": len(papers)}})


def _work(title, number=1):
    return {
        "id": f"https://openalex.org/W{number}",
        "doi": f"https://doi.org/10.5555/replay-{number}",
        "title": title,
        "type": "article",
        "publication_year": 2024,
        "primary_location": {"source": {"display_name": "Replay Journal"}},
        "authorships": [{
            "author": {"id": f"https://openalex.org/A{number}", "display_name": "Replay Author"},
            "institutions": [{"display_name": "Replay Affiliation"}],
        }],
    }


def _send(chat, cid, request_id, content, **extra):
    response = chat.client.post(f"/api/projects/p1/conversations/{cid}/messages", json={
        "request_id": request_id, "content": content, **extra,
    })
    assert response.status_code == 200, response.text
    return response.json()["messages"][-1]


def _save_url(cid, message, candidate):
    return f"/api/projects/p1/conversations/{cid}/messages/{message['message_id']}/directions/{candidate['id']}/save"


def test_intro_and_search_share_context_and_keep_private_conditions_local(chat, monkeypatch):
    calls = []

    def openalex(url, *, params, **kwargs):
        calls.append(params["search"])
        return _works(_work("Urban heat island measurements"))

    monkeypatch.setattr(openalex_search, "http_get", openalex)
    cid = create(chat)
    intro = _send(chat, cid, "intro", "我对 urban heat island 感兴趣，会一点 Python，没有显卡，内部项目代号 Unsent。")
    assert intro["direction_discovery"]["status"] == "offer"
    assert calls == []
    result = _send(chat, cid, "search", "帮我找找")
    candidate, = result["direction_discovery"]["candidates"]
    assert calls == ["urban heat island"]
    assert "没有显卡" in candidate["advice"] and "Python" in candidate["advice"]
    assert candidate["author"]["institutions"] == ["Replay Affiliation"]
    assert _send(chat, cid, "search", "帮我找找") == result
    assert calls == ["urban heat island"]

    save = _save_url(cid, result, candidate)
    assert chat.client.post(_save_url(create(chat), result, candidate)).status_code == 404
    first = chat.client.post(save).json()
    second = chat.client.post(save).json()
    assert first["already_added"] is False
    assert second["already_added"] is True and first["paper_id"] == second["paper_id"]
    saved, = [p for p in chat.services["p1"].store.list_papers() if p.doi == "10.5555/replay-1"]
    assert saved.metadata["bibliographic_only"] is True
    history = chat.client.get(f"/api/projects/p1/conversations/{cid}/messages?tail=true").json()["messages"]
    assert history[-1]["direction_discovery"]["candidates"] == [candidate]
    continued = _send(chat, cid, "follow", "继续讲刚才那个方向", direction_reference=candidate["id"])
    assert continued["direction_discovery"]["candidates"] == [candidate]
    assert calls == ["urban heat island"] and chat.calls == []


def test_rate_limit_recovers_through_crossref_with_author_identity(chat, monkeypatch):
    calls = []

    def openalex(url, *, params, **kwargs):
        calls.append(("OpenAlex", params["search"]))
        return _response({}, 429)

    def crossref(url, *, params, **kwargs):
        calls.append(("Crossref", params["query.bibliographic"]))
        if "phishing" not in params["query.bibliographic"]:
            return _response({"message": {"items": []}})
        paper = {
            "DOI": "10.5555/replay-2", "title": ["Phishing website detection review"],
            "type": "journal-article", "published": {"date-parts": [[2024]]},
            "container-title": ["Replay Journal"], "author": [
                {"given": "Identified", "family": "Author", "ORCID": "https://orcid.org/0000-0002-1825-0097",
                 "affiliation": [{"name": "Replay Affiliation"}]},
            ],
        }
        return _response({"message": {"items": [{**paper, "author": [{"given": "Homonym"}]}, paper]}})

    monkeypatch.setattr(openalex_search, "http_get", openalex)
    monkeypatch.setattr(crossref_search, "http_get", crossref)
    cid = create(chat)
    result = _send(chat, cid, "allowed", "我是信息安全方向的学生，帮我找找有哪些值得了解的方向。")
    snapshot = result["direction_discovery"]
    assert snapshot["status"] == "partial" and "HTTP 429" in snapshot["problems"][0]
    candidate, = snapshot["candidates"]
    assert candidate["author"]["registry"] == "ORCID"
    assert candidate["work"]["provider"] == "Crossref"
    assert [provider for provider, _ in calls] == ["OpenAlex", "Crossref", "Crossref"]
    blocked = _send(chat, cid, "blocked", "不要联网。帮我找找有哪些方向。")
    assert blocked["direction_discovery"]["status"] == "blocked"
    assert len(calls) == 3 and chat.calls == []


def test_ignores_records_without_related_title_or_author_id(chat, monkeypatch):
    monkeypatch.setattr(openalex_search, "http_get", lambda *a, **k: _works(
        _work("Unrelated clinical result"),
        {**_work("Federated learning applications"), "authorships": []},
    ))
    monkeypatch.setattr(crossref_search, "http_get", lambda *a, **k: _response({"message": {"items": []}}))
    result = _send(chat, create(chat), "empty", "我想研究联邦学习。帮我找找相关方向。")
    assert result["direction_discovery"]["status"] == "empty"
    assert result["direction_discovery"]["candidates"] == []


@pytest.mark.parametrize(("content", "query", "title", "advice_fragment"), [
    ("我对隐私政策分析感兴趣，我是信息安全学生，帮我找找相关方向。",
     "隐私政策分析", "面向移动应用的隐私政策分析", ""),
    ("我想研究城市热岛但每周只能投入五小时，帮我找找相关方向。",
     "城市热岛", "城市热岛与夏季绿地分布", "每周五小时"),
])
def test_explicit_subject_is_the_only_query_to_either_provider(
    chat, monkeypatch, content, query, title, advice_fragment,
):
    calls = []

    def openalex(url, *, params, **kwargs):
        calls.append(("OpenAlex", params["search"]))
        return _works(_work("Phishing website detection", 11))

    def crossref(url, *, params, **kwargs):
        calls.append(("Crossref", params["query.bibliographic"]))
        papers = [
            {
                "DOI": f"10.5555/replay-{number}", "title": [paper_title],
                "type": "journal-article", "published": {"date-parts": [[2024]]},
                "container-title": ["Replay Journal"], "author": [
                    {"given": "Replay", "family": "Author", "ORCID": "https://orcid.org/0000-0002-1825-0097"},
                ],
            }
            for number, paper_title in [(12, "不相关的离线书目"), (13, title)]
        ]
        return _response({"message": {"items": papers}})

    monkeypatch.setattr(openalex_search, "http_get", openalex)
    monkeypatch.setattr(crossref_search, "http_get", crossref)
    cid = create(chat)
    result = _send(chat, cid, "explicit", content)
    assert calls == [("OpenAlex", query), ("Crossref", query)]
    candidate, = result["direction_discovery"]["candidates"]
    assert candidate["name"] == query
    assert candidate["work"]["title"] == title and candidate["work"]["provider"] == "Crossref"
    assert candidate["author"]["registry"] == "ORCID" and candidate["work"]["source_url"]
    assert advice_fragment in candidate["advice"]
    history = chat.client.get(f"/api/projects/p1/conversations/{cid}/messages?tail=true").json()["messages"]
    assert history[-1]["direction_discovery"]["candidates"] == [candidate]
    assert history[-2]["content"] == content and not chat.calls


def test_recent_explicit_interest_survives_background_and_changes_with_new_topic(chat, monkeypatch):
    queries = []

    def openalex(url, *, params, **kwargs):
        topic = params["search"]
        queries.append(topic)
        return _works(_work("关于" + topic + "的测量", len(queries)))

    monkeypatch.setattr(openalex_search, "http_get", openalex)
    cid = create(chat)
    for position, (request, expected) in enumerate([
        ("我学的是联邦学习但更想研究珊瑚礁白化我只会一点Python，帮我找找相关方向。", "珊瑚礁白化"),
        ("我是信息安全学生。", None),
        ("我是大二学生。", None),
        ("我会一点 Python。", None),
        ("我没有显卡。", None),
        ("帮我找找", "珊瑚礁白化"),
        ("这次改研究湖泊富营养化每天只能花半小时，帮我找找相关方向。", "湖泊富营养化"),
        ("帮我找找", "湖泊富营养化"),
        ("现在我对「鸟类迁徙节律」更感兴趣，帮我找找相关方向。", "鸟类迁徙节律"),
    ]):
        before = len(queries)
        reply = _send(chat, cid, str(position), request)
        if expected:
            assert queries[before:] == [expected]
            candidate, = reply["direction_discovery"]["candidates"]
            assert candidate["name"] == expected and candidate["work"]["provider"] == "OpenAlex"
        else:
            assert len(queries) == before
    uncertain = _send(chat, cid, "uncertain", "我想研究我们实验室的内部项目但每周只有半小时，帮我找找相关方向。")
    assert uncertain["direction_discovery"]["status"] == "needs_topic"
    assert queries == ["珊瑚礁白化", "珊瑚礁白化", "湖泊富营养化", "湖泊富营养化", "鸟类迁徙节律"]
    assert not chat.calls
