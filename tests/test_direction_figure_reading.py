"""Replay book records through ordinary chat and check figure provenance."""

from hashlib import sha256
from pathlib import Path

from core.tools import openalex_search
from core.workspace.direction_figures import figure_for_work
from tests.test_direction_discovery import _send, _work, _works
from tests.test_project_conversations import chat, create


def test_local_professional_intro_only_searches_after_selection(chat, monkeypatch):
    calls = []

    def search(url, *, params, **kwargs):
        calls.append(params["search"])
        return _works(_work("Phishing website detection review"))

    monkeypatch.setenv("SRA_ALLOW_CHALLENGE_SOURCES", "0")
    monkeypatch.setattr(openalex_search, "http_get", search)
    cid = create(chat)
    offer = _send(chat, cid, "intro", "信息安全，大二，还没想好")
    assert offer["direction_discovery"]["status"] == "offer"
    assert len(offer["direction_discovery"]["interests"]) == 2
    assert not calls and not chat.calls
    _send(chat, cid, "search", "我想研究钓鱼网站识别。帮我找找相关方向。")
    assert calls == ["phishing website detection"] and not chat.calls


def test_figure_follow_up_is_bound_to_the_selected_message_and_work(chat, monkeypatch):
    ocean = {
        **_work("Forecasting Ocean Chlorophyll in the Equatorial Pacific", 2),
        "doi": "https://doi.org/10.3389/fmars.2017.00236",
    }
    queries = []

    def search(url, *, params, **kwargs):
        query = params["search"]
        queries.append(query)
        if "chlorophyll" in query:
            return _works(_work("Coastal chlorophyll forecasting with satellite data"), ocean)
        return _works(_work("Password strength meter feedback", 3))

    monkeypatch.setenv("SRA_ALLOW_CHALLENGE_SOURCES", "0")
    monkeypatch.setattr(openalex_search, "http_get", search)
    cid = create(chat)
    pre = _send(chat, cid, "interest", "我想知道，卫星能不能看出海水里的叶绿素变化")
    assert pre["direction_discovery"]["status"] == "offer" and not queries
    result = _send(chat, cid, "lookup", "帮我找找相关方向")
    candidate, alternative = result["direction_discovery"]["candidates"]
    assert "Coastal chlorophyll" in alternative["work"]["title"] and "figure" not in alternative
    figure = candidate["figure"]
    root = Path(__file__).resolve().parents[1]
    asset = root / "web" / figure["asset_url"].lstrip("/")
    assert sha256(asset.read_bytes()).hexdigest() == figure["asset_sha256"]
    assert figure["label"] == "图 4" and figure["work_key"] == "doi:10.3389/fmars.2017.00236"
    assert figure_for_work(candidate["work"]) == figure
    assert result["direction_discovery"]["official_challenges"]["by_topic"]
    reference = {"message_id": result["message_id"], "candidate_id": candidate["id"], "view": "figure"}
    answer = _send(chat, cid, "legend", "灰线又代表什么？", direction_source=reference)
    assert "灰线表示各次单独的预报" in answer["content"]
    assert answer["direction_discovery"]["figure_reading"]["figure"] == figure
    unsupported = _send(chat, cid, "unsupported", "为什么预测会有偏差？", direction_source=reference)
    assert "General Skill of the Forecasts" in unsupported["content"]
    foreign = _send(chat, create(chat), "foreign", "灰线又代表什么？", direction_source=reference)
    assert foreign["direction_discovery"]["figure_reading"]["figure"] is None
    other = _send(chat, cid, "other", "我想研究密码强度评分与提示。帮我找方向。", direction_source=reference)
    other_work, = other["direction_discovery"]["candidates"]
    assert "figure" not in other_work
    new_reference = {"message_id": other["message_id"], "candidate_id": other_work["id"], "view": "paper"}
    switched = _send(chat, cid, "switched", "灰线又代表什么？", direction_source=new_reference)
    assert "Password strength meter feedback" in switched["content"]
    assert "各次单独的预报" not in switched["content"]
    assert switched["direction_discovery"]["figure_reading"]["figure"] is None
    history = chat.client.get(f"/api/projects/p1/conversations/{cid}/messages?tail=true").json()["messages"]
    assert next(m for m in history if m["message_id"] == result["message_id"])["direction_discovery"]["candidates"][0]["figure"] == figure
    assert queries == ["coastal ocean satellite chlorophyll forecasting", "password strength meter usability"]
    assert not chat.calls
