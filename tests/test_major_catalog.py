"""Local catalog and one-question retrieval contracts through normal chat."""

import threading
import time

from core.tools import openalex_search
from core.workspace.major_catalog import catalogs, question_from
from tests.test_direction_discovery import _send, _work, _works
from tests.test_project_conversations import chat, create


PRIVACY = "mobile app privacy policy data practices disclosure analysis"
ANDROID = "Android app permission requests evolution releases longitudinal"


def _abstract(paper, text):
    index = {}
    for position, word in enumerate(text.split()):
        index.setdefault(word, []).append(position)
    return {**paper, "abstract_inverted_index": index}


def _privacy():
    return _abstract(_work("Mobile apps and privacy policy transparency", 7),
                     "We examined privacy policies of mobile apps for data use and sharing disclosures.")


def _choice(message, question):
    return {"message_id": message["message_id"], "question_id": question}


def test_directory_data_has_stable_questions_and_covers_two_majors():
    security, environment = catalogs()
    assert [len(m["directions"]) for m in (security, environment)] == [12, 3]
    for major in (security, environment):
        ids = [direction["id"] for direction in major["directions"]]
        assert len(ids) == len(set(ids)) and set(major["featured"]) <= set(ids)
        questions = [q for direction in major["directions"] for q in direction["questions"]]
        assert all(direction["description"] and len(direction["questions"]) >= 2 for direction in major["directions"])
        assert all(q["query"] and q["starter"] and len(q["concepts"]) >= 2 for q in questions)
        assert len(questions) == len({q["id"] for q in questions})
        assert all(source["url"].startswith("https://") and source["note"] for source in major["basis"])
    assert "signature" in question_from(security, "signature-origin")["query"]
    assert "meter" in question_from(security, "password-feedback")["query"]


def test_only_selected_question_is_sent_and_sources_remain_bound(chat, monkeypatch):
    calls = []

    def find(url, *, params, **kwargs):
        query = params["search"]
        calls.append(query)
        if query == PRIVACY:
            return _works(_work("Unrelated cryptographic schemes"), _privacy())
        return _works(_work("How do Android apps evolve in their permission requests?", 9))

    monkeypatch.setattr(openalex_search, "http_get", find)
    cid = create(chat)
    intro = _send(chat, cid, "major", "我是信息安全专业，大二，还没想好做什么。每周只有五小时。")
    directory = intro["direction_discovery"]["catalog"]
    assert directory["name"] == "信息安全" and len(directory["directions"]) == 12
    assert not calls
    privacy = _choice(intro, "app-policy-purpose")
    first = _send(chat, cid, "first", "查这个问题", catalog_selection=privacy)
    result = first["direction_discovery"]
    assert calls == [PRIVACY]
    assert result["selected_question"]["id"] == "app-policy-purpose"
    assert "每周五小时" in result["selected_question"]["advice"]
    assert "用于" in result["selected_question"]["starter"]
    candidate, = result["candidates"]
    assert "数据用途" in candidate["reason"] and "Unrelated" not in candidate["work"]["title"]
    assert result["official_challenges"]["status"] == "not_covered"
    team, = result["teams"]
    assert team["source_url"].startswith("https://www.usableprivacy.org/") and not team["listed_work_found"]
    ref = {"message_id": first["message_id"], "candidate_id": team["id"], "view": "team"}
    discussed = _send(chat, cid, "team", "这个团队研究过什么？", direction_source=ref)
    assert discussed["direction_discovery"]["discussed_source"]["url"] == team["source_url"]
    second = _send(chat, cid, "second", "查这个问题", catalog_selection=_choice(intro, "android-permission-evolution"))
    assert calls == [PRIVACY, ANDROID]
    assert second["direction_discovery"]["selected_question"]["id"] == "android-permission-evolution"
    assert "应用版本或更新" in second["direction_discovery"]["candidates"][0]["reason"]
    assert "权限清单" in second["direction_discovery"]["selected_question"]["starter"]
    assert not second["direction_discovery"]["teams"]
    prefix = f"/api/projects/p1/conversations/{cid}"
    save = f"{prefix}/messages/{first['message_id']}/directions/{candidate['id']}/save"
    assert chat.client.post(save).json()["already_added"] is False
    assert chat.client.post(save).json()["already_added"] is True
    history = chat.client.get(prefix + "/messages?tail=true").json()["messages"]
    assert next(m for m in history if m["message_id"] == first["message_id"])["direction_discovery"] == result
    foreign = create(chat)
    forged = chat.client.post(f"/api/projects/p1/conversations/{foreign}/messages", json={
        "request_id": "forged", "content": "查这个问题", "catalog_selection": privacy,
    })
    assert forged.status_code == 404 and calls == [PRIVACY, ANDROID] and not chat.calls


def test_specific_interest_unknown_major_and_environment_are_local(chat, monkeypatch):
    calls = []

    def find(url, *, params, **kwargs):
        calls.append(params["search"])
        if "chlorophyll" in params["search"]:
            return _works(_work("Forecasting Ocean Chlorophyll in the Equatorial Pacific", 5))
        return _works(_work("移动应用的隐私政策分析", 6))

    monkeypatch.setenv("SRA_ALLOW_CHALLENGE_SOURCES", "0")
    monkeypatch.setattr(openalex_search, "http_get", find)
    cid = create(chat)
    specific = _send(chat, cid, "specific", "我是信息安全专业，但想研究隐私政策分析，每周只有五小时。")
    snapshot = specific["direction_discovery"]
    assert "catalog" not in snapshot
    assert snapshot["interests"][0]["name"] == "隐私政策分析"
    assert "每周五小时" in snapshot["interests"][0]["advice"] and not calls
    _send(chat, cid, "direct", "帮我查隐私政策分析的论文和相关方向。")
    environment = create(chat)
    env = _send(chat, environment, "env", "我是环境科学专业，还没想好。")
    assert env["direction_discovery"]["catalog"]["id"] == "environmental-science"
    result = _send(chat, environment, "marine", "查这个问题", catalog_selection=_choice(env, "ocean-chlorophyll"))
    assert result["direction_discovery"]["official_challenges"]["by_topic"]["海洋遥感叶绿素预测"]
    unknown = create(chat)
    unlisted = _send(chat, unknown, "unknown", "我是天文学专业，还没想好。")
    assert "哪门课" in unlisted["content"]
    free = _send(chat, unknown, "free", "我想研究隐私政策分析。")
    assert free["direction_discovery"]["interests"][0]["name"] == "隐私政策分析"
    reworded = _send(chat, unknown, "reword", "我想知道App 的隐私政策有没有讲清数据用途，每周五小时。")
    interest = reworded["direction_discovery"]["interests"][0]
    assert interest["name"] == "App 的隐私政策 数据用途" and "每周五小时" in interest["advice"]
    assert calls == ["隐私政策分析", "coastal ocean satellite chlorophyll forecasting"] and not chat.calls


def test_delayed_replay_keeps_request_and_question_identity(chat, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls = []

    def find(url, *, params, **kwargs):
        query = params["search"]
        calls.append(query)
        if query == PRIVACY:
            entered.set()
            assert release.wait(10)
            return _works(_privacy())
        return _works(_work("How Android apps change permissions across releases", 9))

    monkeypatch.setattr(openalex_search, "http_get", find)
    cid = create(chat)
    prefix = f"/api/projects/p1/conversations/{cid}"
    directory = _send(chat, cid, "major", "我学信息安全。")
    first = _choice(directory, "app-policy-purpose")
    try:
        start = chat.client.post(prefix + "/messages", json={
            "request_id": "slow", "content": "查这个问题", "catalog_selection": first, "wait_for_completion": False,
        })
        assert start.status_code == 202 and entered.wait(5)
        second = _choice(directory, "android-permission-evolution")
        assert chat.client.get(prefix + "/requests/slow").json()["status"] == "processing"
        assert calls == [PRIVACY]
    finally:
        release.set()
    for _ in range(150):
        state = chat.client.get(prefix + "/requests/slow").json()
        if state["status"] != "processing":
            break
        time.sleep(.02)
    assert state["status"] == "completed", state
    faster = _send(chat, cid, "next", "查这个问题", catalog_selection=second)
    assert calls == [PRIVACY, ANDROID]
    assert state["messages"][-1]["direction_discovery"]["selected_question"]["selection"] == first
    assert faster["direction_discovery"]["selected_question"]["selection"] == second
