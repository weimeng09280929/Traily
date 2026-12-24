"""Practice saves and preparation through the existing conversation API."""

import json
from pathlib import Path

import pytest

from core.tools import openalex_search
from core.invocation_audit import CallLimitError
from core.workspace import direction_practice, official_challenges
from tests.test_direction_discovery import _send, _work, _works, _response
from tests.test_major_catalog import _choice, _privacy, PRIVACY, ANDROID
from tests.test_project_conversations import apply, chat, create


def test_both_privacy_routes_skip_official_and_keep_last_check(chat, monkeypatch):
    hits = []
    monkeypatch.setattr(official_challenges, "http_get", lambda *a, **k: pytest.fail("unrelated official request"))
    store = chat.services["p1"].store
    store.save_kv(official_challenges.LAST_CHECK_KEY, "prior-check")

    def find(_, *, params, **kwargs):
        hits.append(params["search"])
        return _works(_privacy() if params["search"] == PRIVACY else _work("隐私政策分析方法"))

    monkeypatch.setattr(openalex_search, "http_get", find)
    cid = create(chat)
    intro = _send(chat, cid, "intro", "我是信息安全专业。")
    structured = _send(chat, cid, "selected", "查这个问题", catalog_selection=_choice(intro, "app-policy-purpose"))
    _send(chat, cid, "interest", "隐私政策分析，每周五小时")
    free = _send(chat, cid, "free", "帮我找找相关方向")
    for reply in [structured, free]:
        assert reply["direction_discovery"]["official_challenges"]["status"] == "not_covered"
        assert reply["direction_discovery"]["practice"]["id"] == "policy-location"
    assert hits == [PRIVACY, "隐私政策分析"]
    assert store.get_kv(official_challenges.LAST_CHECK_KEY) == "prior-check"
    assert not chat.calls


def test_cooldown_preserves_local_practice_and_reports_bibliography_failure(chat, monkeypatch):
    from core.tools import crossref_search

    def cooling(*args, **kwargs):
        raise CallLimitError("fixture cooldown", "rate_limited")

    monkeypatch.setattr(openalex_search, "http_get", cooling)
    monkeypatch.setattr(crossref_search, "http_get", lambda *a, **k: _response({"message": {"items": []}}))
    reply = _send(chat, create(chat), "cooldown", "我对隐私政策分析感兴趣，帮我找找相关方向。")
    state = reply["direction_discovery"]
    assert state["status"] == "error" and "限制请求频率" in state["problems"][0]
    assert state["practice"]["id"] == "policy-location"
    assert state["official_challenges"]["status"] == "not_covered" and not chat.calls


@pytest.mark.parametrize("android", [False, True])
def test_practice_save_scope_and_formal_adoption(chat, monkeypatch, android):
    if android:
        fixture = json.loads(Path("tests/fixtures/direction_practice_android.json").read_text(encoding="utf-8"))
        monkeypatch.setattr(direction_practice, "practice_catalog", lambda: (fixture,))
    monkeypatch.setattr(openalex_search, "http_get", lambda *a, **k: _works(
        _work("How Android apps change permissions across releases") if android else _privacy()))
    cid = create(chat)
    intro = _send(chat, cid, "intro", "我学信息安全。")
    question = "android-permission-evolution" if android else "app-policy-purpose"
    found = _send(chat, cid, "found", "查这个问题", catalog_selection=_choice(intro, question))
    mid = found["message_id"]
    root = f"/api/projects/p1/conversations/{cid}/messages/{mid}/practice"
    expected_fields = ["added", "removed", "location", "uncertain"] if android else ["data", "purpose", "sharing"]
    started = chat.client.get(root).json()
    exercise = started["exercise"]
    assert [f["id"] for f in exercise["fields"]] == expected_fields
    original = chat.services["p1"].load().items

    def change(action, revision, **fields):
        return chat.client.put(root, json={"action": action, "revision": revision, **fields})

    citations = [source["excerpt"] for source in exercise["materials"]]
    values = {"sides": [{"fields": {expected_fields[0]: "学生标记"}, "citation": x}
                        for x in citations], "observation": "验收观察：A 和 B 的写法不同，仍需看上下文。"}
    invalid = {**values, "sides": list(reversed(values["sides"]))}
    assert change("save", 0, observation=invalid).status_code == 422
    saved = change("save", 0, observation=values)
    assert saved.status_code == 200, saved.text
    assert change("save", 0, observation=values).status_code == 409
    assert chat.client.get(root).json()["observation"] == values
    monkeypatch.setattr(direction_practice, "practice_catalog", lambda: ())
    assert chat.client.get(root).json()["exercise"] == exercise
    assert "移除" in chat.client.get(root).json()["source_notices"][0]
    for pid, other in [("p1", create(chat)), ("p2", create(chat, "p2"))]:
        assert chat.client.get(f"/api/projects/{pid}/conversations/{other}/messages/{mid}/practice").status_code == 404

    narrowed = change("narrow", 1, scope="只看一类数据").json()
    assert narrowed["scope"] == "只看一类数据" and narrowed["observation"] == values
    generated = change("generate", 2)
    assert generated.status_code == 200, generated.text
    draft = generated.json()["candidate"]
    assert draft["observation"] == values and draft["scope"] == narrowed["scope"]
    assert chat.services["p1"].load().items == original
    assert change("discard", 3).json()["candidate"] is None
    generated = change("generate", 4).json()
    edited = {**generated["candidate"]["values"], "title": "学生修改后的候选题"}
    assert change("save_candidate", 5, candidate=edited).json()["candidate"]["values"] == edited
    assert chat.services["p1"].load().items == original
    applied = apply(chat, cid, generated["candidate"]["suggestion_id"])
    assert applied.status_code == 200, applied.text
    record = applied.json()["item"]
    assert record["kind"] == "question" and record["title"] == edited["title"]
    assert all(citation in record["content"] for citation in citations)
    assert chat.client.get(root).json()["applied_item_id"] == record["item_id"]
    assert not chat.calls
