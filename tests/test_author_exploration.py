"""Isolated author and subject regressions. No live requests."""
import threading
import time

import pytest
import requests

from core.tools import crossref_search, openalex_search
from core.workspace import direction_discovery as dd, official_challenges as official
from tests.test_direction_discovery import _response, _send, _work, _works
from tests.test_project_conversations import chat, create


def paper(n, author=99):
    row = _work(f"Phishing website detection study {n}", n)
    row["authorships"].append(_work("", author)["authorships"][0])
    return row


@pytest.fixture
def start(chat, monkeypatch):
    monkeypatch.setattr(openalex_search, "http_get", lambda *a, **kw: _works(paper(1)))
    monkeypatch.setattr(crossref_search, "http_get", lambda *a, **kw: pytest.fail("unexpected fallback"))
    monkeypatch.setattr(official, "http_get", lambda *a, **kw: pytest.fail("unrelated challenge"))
    cid = create(chat)
    msg = _send(chat, cid, "start", "我想研究钓鱼网站识别，帮我找找相关方向。")
    c, = msg["direction_discovery"]["candidates"]
    return cid, {"message_id": msg["message_id"], "candidate_id": c["id"], "author_index": 1}, c


def test_author_bound_to_signature_and_original_topic(chat, start, monkeypatch):
    cid, ref, original = start
    calls = []
    def query(url, *, params, **kw):
        calls.append(params)
        return _works(paper(1), paper(2, 98), dict(paper(3), title=paper(1)["title"]),
                      dict(paper(4), doi=paper(1)["doi"]), paper(5), dict(paper(6), title="Load prediction"))
    monkeypatch.setattr(openalex_search, "http_get", query)
    msg = _send(chat, cid, "lookup", "换成电力负荷预测 PRIVATE", author_selection=ref)
    result = msg["direction_discovery"]
    assert result["author_search"]["work"] == original["work"]
    c, = result["candidates"]
    assert c["work"]["title"] == paper(5)["title"]
    assert c["author"]["id"].endswith("/A99") and c["authors"][1]["id"] == c["author"]["id"]
    assert len(calls) == 1 and calls[0]["filter"] == "authorships.author.id:A99"
    assert calls[0]["search"] == "phishing" and "PRIVATE" not in str(calls)
    root = f"/api/projects/p1/conversations/{cid}/messages/{msg['message_id']}/sources"
    for _ in range(2):
        saved = chat.client.put(root, json={"revision": 0, "papers": [c["id"]]})
        assert saved.status_code == 200, saved.text
    assert chat.client.get(root).json()["papers"][c["id"]]["paper_id"]
    assert len(calls) == 1


@pytest.mark.parametrize("mode,status", [("429", "unavailable"), ("timeout", "unavailable"), ("original", "empty")])
def test_empty_and_outage(chat, start, monkeypatch, mode, status):
    cid, ref, c = start
    url = f"/api/projects/p1/conversations/{cid}/messages/{ref['message_id']}/sources"
    assert chat.client.put(url, json={"revision": 0, "papers": [c["id"]]}).is_success
    calls = []
    def query(*a, **kw):
        calls.append(1)
        if mode == "timeout":
            raise requests.Timeout()
        return _works(paper(1)) if mode == "original" else _response({}, 429)
    monkeypatch.setattr(openalex_search, "http_get", query)
    result = _send(chat, cid, mode, "查作者", author_selection=ref)["direction_discovery"]
    assert result["status"] == status and not result["candidates"] and calls == [1]
    assert chat.client.get(url).json()["papers"][c["id"]]["paper_id"]


def test_legacy_missing_id_and_foreign_message(chat, start, monkeypatch):
    from core.workspace.conversation_schema import AuthorSelection
    cid, ref, c = start
    monkeypatch.setattr(openalex_search, "http_get", lambda *a, **kw: pytest.fail("unexpected lookup"))
    c["authors"][1]["id"] = ""
    for key in ("search_topic", "authors"):
        ctx = dd.author_context({"candidates":[c]}, AuthorSelection(**ref))
        assert dd._author_results(ctx)[1]["status"] == "unverified"
        c.pop(key)
    assert dd._author_results(dd.author_context({"candidates":[c]}, AuthorSelection(**ref)))[1]["status"] == "unverified"
    for pid, other, selection in [("p1", create(chat), ref), ("p2", create(chat, "p2"), ref),
                                  ("p1", cid, dict(ref, url="https://example.org")),
                                  ("p1", cid, dict(ref, author_index=-1))]:
        resp = chat.client.post(f"/api/projects/{pid}/conversations/{other}/messages", json={
            "request_id":"foreign", "content":"查作者", "author_selection":selection})
        assert resp.status_code in (400, 404, 422)


def test_delayed_author_cannot_replace_other_project(chat, start, monkeypatch):
    cid, ref, _ = start
    entered, release = threading.Event(), threading.Event()
    def query(*a, **kw):
        entered.set()
        assert release.wait(8)
        return _works(paper(7))
    monkeypatch.setattr(openalex_search, "http_get", query)
    root = f"/api/projects/p1/conversations/{cid}"
    other = f"/api/projects/p2/conversations/{create(chat, 'p2')}/messages"
    try:
        assert chat.client.post(root+"/messages", json={"request_id":"late", "content":"查作者",
            "author_selection":ref, "wait_for_completion":False}).status_code == 202
        assert entered.wait(5)
        before = chat.client.get(other).json()["messages"]
    finally:
        release.set()
    for _ in range(100):
        result = chat.client.get(root+"/requests/late").json()
        if result["status"] != "processing":
            break
        time.sleep(.03)
    assert result["messages"][-1]["direction_discovery"]["candidates"][0]["work"]["title"] == paper(7)["title"]
    assert chat.client.get(other).json()["messages"] == before


ENERGY_INPUT = "我是信息安全专业的，几个地区不想把居民的用电明细集中起来，还能一起预测用电量吗？帮我找个方向。"
SYNONYM = "用联邦学习做跨区域电力负荷预测，想了解数据隐私"
ANDROID_INPUT = "我想知道同一个安卓应用更新之后，申请的权限会不会变多"


def test_catalog_and_subject_switch():
    from core.workspace.major_catalog import major_for, question_from
    major = major_for("信息安全")
    ids = [q["id"] for d in major["directions"] for q in d["questions"]]
    assert len(major["directions"]) == 12 and len(set(ids)) == 27
    for text, key in [(ENERGY_INPUT, "regional-load-forecast"), (SYNONYM, "regional-load-forecast"),
                      (ANDROID_INPUT, "android-permission-evolution"),
                      ("图文放在一起怎么识别内容风险？", "image-text-content-risk")]:
        assert dd.topics_from([text], "") == [dd.selected_topic(question_from(major, key))]
    for text in ["联邦学习", "数据隐私", "电价预测", "帮我找电价预测方向", ANDROID_INPUT]:
        topics = dd.topics_from([ENERGY_INPUT, text], "")
        assert topics and official.find_official_challenges(None, topics)["status"] == "not_covered"
    assert dd.intent("我想研究钓鱼网站识别，别联网查找相关方向。") == "blocked"
    assert dd.intent("我想研究钓鱼网站识别，帮我找找相关方向。") == "search"


def test_independent_works_and_deadlines(chat, monkeypatch):
    calls = []
    def query(url, *, params, **kw):
        calls.append(params["search"])
        return _works(_work("Federated learning for electricity load forecasting"),
                      _work("Electricity price prediction with federated learning", 2))
    monkeypatch.setattr(openalex_search, "http_get", query)
    monkeypatch.setattr(official, "http_get", lambda *a, **kw: pytest.fail("static evidence"))
    cid = create(chat)
    offer = _send(chat, cid, "offer", SYNONYM)
    assert not calls and offer["direction_discovery"]["interests"][0]["name"] == dd.ENERGY.name
    msg = _send(chat, cid, "lookup", "查找相关方向")
    snap = msg["direction_discovery"]
    assert calls == [dd.ENERGY.query] and len(snap["candidates"]) == 1
    team, = snap["teams"]
    assert not team["matched_ids"] and len(team["works"]) == 2
    assert ["Xinwei Shen" in w["authors"] for w in team["works"]] == [True, False]
    ch, = snap["official_challenges"]["by_topic"][dd.ENERGY.name]
    assert ch["static_snapshot"] and ch["topic_number"] == "XA-202613"
    assert ch["last_success_at"] == ch["verified_at"]
    assert "5 月 30 日至 6 月 30 日" in ch["registration_label"] and "6 月 23 日" in ch["deadline_note"]
    assert "8 月 5 日前" in official.RISK["deadline_note"]
    assert "attachment_url" not in ch and "deliverables" not in ch
    ref = {"message_id": msg["message_id"], "candidate_id": ch["id"], "view": "challenge"}
    discussion = _send(chat, cid, "date", "这个榜题什么时候报名？", direction_source=ref)
    assert "6 月 30 日。" in discussion["content"] and "06-30 前" not in discussion["content"]
    assert calls == [dd.ENERGY.query]


def test_name_only_not_resolved_and_distinct_lookups(chat, monkeypatch, start):
    cid, ref, _ = start
    calls = []
    def query(url, *, params, **kw):
        calls.append(params)
        if "filter" in params:
            aid = int(params["filter"].split(":A")[1])
            return _works(*(paper(i, aid) for i in range(10,16)))
        work = paper(4)
        for row in work["authorships"]:
            row["author"].pop("id")
        return _works(work)
    monkeypatch.setattr(openalex_search, "http_get", query)
    for i, aid in [(1, "A99"), (0, "A1")]:
        msg = _send(chat, cid, "author"+str(i), "继续查找", author_selection=dict(ref, author_index=i))
        snap = msg["direction_discovery"]
        assert len(snap["candidates"]) == 3 and snap["author_search"]["author"]["id"].endswith("/"+aid)
        assert all(c["author"]["id"].endswith("/"+aid) for c in snap["candidates"])
    original = _send(chat, cid, "names", "我想研究钓鱼网站识别，帮我找找相关方向。")
    c, = original["direction_discovery"]["candidates"]
    assert all(not a["id"] for a in c["authors"])
    ref.update(message_id=original["message_id"], candidate_id=c["id"])
    result = _send(chat, cid, "no-id", "查作者", author_selection=ref)
    assert result["direction_discovery"]["status"] == "unverified" and len(calls) == 3
    assert dd._version_keys(dict(c["work"], preprint_doi="10.48550/arXiv.1234.56789v2")) & {"arxiv:1234.56789"}
