"""Message-route tests using controlled official and bibliographic responses."""

import threading
import time

import pytest
import requests

from core.tools import crossref_search, openalex_search
from core.workspace import official_challenges as official
from tests.test_direction_discovery import _response, _send, _work, _works
from tests.test_project_conversations import chat, create


TOPIC = "我想研究海洋遥感叶绿素预测，帮我找找相关方向。"


@pytest.fixture
def sources(monkeypatch):
    monkeypatch.setenv("SRA_ALLOW_CHALLENGE_SOURCES", "1")
    monkeypatch.setattr(openalex_search, "http_get", lambda *a, **kw: _works(
        _work("Forecasting Lakes' Chlorophyll Concentrations Using Satellite Images", 2),
        _work("Coastal chlorophyll forecasting from satellite data"),
    ))
    monkeypatch.setattr(crossref_search, "http_get", lambda *a, **kw: _response({"message": {"items": []}}))


def official_page():
    response = requests.Response()
    response.status_code = 200
    response._content = ("<h1>" + official.OCEAN["name"] + "</h1>终审决赛；请选择预报参数").encode()
    return response


def test_papers_arrive_first_and_official_snapshot_stays_with_message(chat, monkeypatch, sources):
    entered, release = threading.Event(), threading.Event()
    hits = []

    def fetch(url, **kwargs):
        hits.append(url)
        entered.set()
        assert release.wait(10)
        return official_page()

    monkeypatch.setattr(official, "http_get", fetch)
    cid = create(chat)
    root = f"/api/projects/p1/conversations/{cid}"
    try:
        response = chat.client.post(root + "/messages", json={
            "request_id": "both", "content": TOPIC, "wait_for_completion": False,
        })
        assert response.status_code == 202, response.text
        assert entered.wait(4)
        pending = chat.client.get(root + "/requests/both").json()
        partial = pending["messages"][-1]
        assert pending["status"] == "processing"
        assert partial["direction_discovery"]["candidates"]
        assert partial["direction_discovery"]["official_challenges"]["status"] == "pending"
    finally:
        release.set()
    for _ in range(100):
        response = chat.client.get(root + "/requests/both").json()
        if response["status"] != "processing":
            break
        time.sleep(.02)
    assert response["status"] == "completed"
    final = response["messages"][-1]
    assert final["message_id"] == partial["message_id"] and final["seq"] == partial["seq"]
    candidates = final["direction_discovery"]["candidates"]
    assert candidates == partial["direction_discovery"]["candidates"]
    assert "Coastal" in candidates[0]["work"]["title"]
    status = final["direction_discovery"]["official_challenges"]
    assert status["status"] == "updated"
    challenge, = status["by_topic"][candidates[0]["name"]]
    assert challenge["event_status"] == "已截止，可作选题参考"
    assert "卫星遥感" in challenge["reason"] and challenge["deadline"] == "2024-08-10"
    assert challenge["attachment_url"].endswith("#page=1")
    route = f"/messages/{final['message_id']}/challenges/{challenge['id']}"
    other = f"/api/projects/p1/conversations/{create(chat)}"
    assert chat.client.post(other + route + "/save").status_code == 404
    assert chat.client.post(root + route + "/save").json()["already_added"] is False
    assert chat.client.post(root + route + "/save").json()["already_added"] is True
    stored, = chat.services["p1"].store.get_kv("discovery.requirements")
    assert stored["origin"]["object_id"] == challenge["id"]
    assert stored["attachment_url"] == challenge["attachment_url"]
    refreshed = chat.client.post(root + route + "/refresh").json()
    assert refreshed["status"] == "updated" and refreshed["challenge"]["finished_notice"]
    history = chat.client.get(root + "/messages?tail=true").json()["messages"]
    assert history[-1]["direction_discovery"] == final["direction_discovery"]
    assert hits == [official.FINAL_NOTICE, official.FINAL_NOTICE] and not chat.calls


@pytest.mark.parametrize("timeout", [False, True])
def test_unrelated_topic_and_source_timeout_have_distinct_outcomes(chat, monkeypatch, sources, timeout):
    check_time = "2026-12-08T09:30:00Z"
    chat.services["p1"].store.save_kv(official.LAST_CHECK_KEY, check_time)

    hits = []
    def fetch(*args, **kwargs):
        hits.append(args[0])
        if timeout:
            raise requests.Timeout()
        return official_page()

    monkeypatch.setattr(official, "http_get", fetch)
    reply = _send(chat, create(chat), "unrelated", "我想研究海洋塑料污染，帮我找找相关方向。")
    assert reply["direction_discovery"]["official_challenges"] == {"status": "not_covered", "by_topic": {}}
    assert not hits and chat.services["p1"].store.get_kv(official.LAST_CHECK_KEY) == check_time
    matched = _send(chat, create(chat), "matching", "我想研究海洋遥感叶绿素预测，帮我找找相关方向。")
    state = matched["direction_discovery"]["official_challenges"]
    assert state["by_topic"] and hits == [official.FINAL_NOTICE]
    if timeout:
        assert state["status"] == "error" and state["error"] == "官方来源请求超时"
        assert state["last_success_at"] == check_time
    else:
        assert state["status"] == "updated" and state["last_success_at"] != check_time


def test_registration_requires_evidence_and_uses_latest_notice():
    today = "2026-12-10"
    original = {"published_at": "2026-12-01", "deadline": "2026-12-09"}
    extension = {"published_at": "2026-12-08", "deadline": "2026-12-12"}
    assert official.registration_status({"published_at": original["published_at"]}, today)["event_status"] == "报名状态待核实"
    updated = official.registration_status({"registration_notices": [extension, original]}, today)
    assert updated["event_status"] == "报名中" and updated["registration_evidence"] == extension


@pytest.mark.parametrize("match", [True, False])
def test_multimodal_project_and_static_call(chat, monkeypatch, sources, match):
    title = "The Hateful Memes Challenge: Detecting Hate Speech in Multimodal Memes"
    work = _work(title if match else "Learning to detect hate speech in multimodal memes")
    work.update(doi=None, publication_year=2020, type="conference-paper")
    work["primary_location"] = {
        "landing_page_url": "https://proceedings.neurips.cc/paper_files/paper/2020/hash/"
                            "1b84c4cee2b8b3d823b30e2d604b1878-Abstract.html" if match else "https://example.org/other",
        "source": {"display_name": "Neural Information Processing Systems", "type": "conference"},
    }
    monkeypatch.setattr(openalex_search, "http_get", lambda *a, **kw: _works(work))
    monkeypatch.setattr(official, "http_get", lambda *a, **kw: pytest.fail("static call made a request"))
    cid = create(chat)
    msg = _send(chat, cid, "interest", "想了解多模态有害内容识别")
    if msg["direction_discovery"]["status"] == "offer":
        msg = _send(chat, cid, "search", "查找相关方向")
    snap = msg["direction_discovery"]
    team, = snap["teams"]
    paper, = snap["candidates"]
    assert not paper["work"]["doi"] and team["listed_work_found"] is match
    assert team["matched_ids"] == ([paper["id"]] if match else [])
    state = snap["official_challenges"]
    call, = state["by_topic"]["图文内容安全"]
    assert state["status"] == "snapshot" and "finished_notice" not in call
    assert call["event_status"] == "已截止，可作选题参考" and call["deadline"] == "2024-08-05"
    assert call["topic_number"] == "第 16 题" and call["attachment_url"].endswith("#page=2")
    url = f"/api/projects/p1/conversations/{cid}/messages/{msg['message_id']}/challenges/{call['id']}"
    refreshed = chat.client.post(url + "/refresh").json()
    assert refreshed["last_success_at"] == call["verified_at"] == state["last_success_at"]
    assert refreshed["status"] == "snapshot" and not chat.services["p1"].store.get_kv(official.LAST_CHECK_KEY)
    assert not chat.calls


def test_same_attachment_distinct_requirements_and_broad_major(chat, monkeypatch, sources):
    monkeypatch.setenv("SRA_ALLOW_CHALLENGE_SOURCES", "0")
    cid = create(chat)
    major = _send(chat, cid, "major", "我学信息安全，还没想好")
    assert major["direction_discovery"]["status"] == "offer"
    broad = _send(chat, cid, "broad", "查找相关方向")["direction_discovery"]
    assert not broad["teams"] and not broad["official_challenges"]["by_topic"]
    for i, text in enumerate([TOPIC, "帮我找图文内容安全方向"]):
        msg = _send(chat, cid, f"topic{i}", text)
        snap = msg["direction_discovery"]
        call, = [c for group in snap["official_challenges"]["by_topic"].values() for c in group]
        if i:
            assert not snap["candidates"] and not snap["teams"][0]["listed_work_found"]
        url = f"/api/projects/p1/conversations/{cid}/messages/{msg['message_id']}/challenges/{call['id']}/save"
        assert not chat.client.post(url).json()["already_added"]
        assert chat.client.post(url).json()["already_added"]
    rows = chat.services["p1"].store.get_kv("discovery.requirements")
    assert [m["origin"]["object_id"] for m in rows] == ["challenge-2024-08", "challenge-2024-16"]
    assert [m["attachment_url"] for m in rows] == [official.ATTACHMENT, official.RISK_ATTACHMENT]
    assert not chat.calls
