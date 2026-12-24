from copy import deepcopy

import pytest

from core.knowledge.schema import Paper
from tests.question_paper_reading_fixture import seed
from tests.research_partner_fixture import create, sample, send


QUESTION = "请比较这两篇论文的研究目标、使用的数据、方法和评价方式，并给出原文依据。"


def compare(context, _):
    a, b = [p["excerpts"][0]["evidence_id"] for p in context["papers"]]
    row = {"a": {"claim": "固定 A 陈述", "evidence_id": a},
           "b": {"claim": "固定 B 陈述", "evidence_id": b},
           "comparison": "固定双方判断", "limits": "固定条件"}
    result = {key: deepcopy(row) for key in ("objective", "data", "method", "evaluation")}
    result["evaluation"]["b"] = {"claim": "无依据的断言"}
    result["evaluation"]["comparison"] = "这条判断不应保存"
    return result


@pytest.fixture
def comparison_project(tmp_path):
    with sample(tmp_path) as project:
        project["pdf"] = seed(project)
        project["control"]["result"] = compare
        yield project


def test_four_rows_only_use_delivered_sources(comparison_project):
    s = comparison_project
    cid = create(s)
    response = send(s, cid, QUESTION, selected_paper_ids=[s["pdf"], "birch"])
    assert response.status_code == 200, response.text
    message = response.json()["messages"][-1]
    assert [c["paper_id"] for c in message["reading_citations"]] == [s["pdf"], "birch"]
    assert "#### 研究目标" in message["content"] and "#### 评价" in message["content"]
    assert "[原文 1]" in message["content"] and "[原文 2]" in message["content"]
    assert "本次提供的原文片段未核实" in message["content"]
    assert "这条判断不应保存" not in message["content"]
    assert "无依据的断言" not in message["content"]
    assert not message["suggestion_ids"] and not message["research_gaps"]
    assert message["reading_materials"] == s["calls"][-1]["context"]["papers"]


def test_reject_crossed_source(comparison_project):
    s = comparison_project
    def wrong(context, text):
        result = compare(context, text)
        result["method"]["b"]["evidence_id"] = result["method"]["a"]["evidence_id"]
        return result
    s["control"]["result"] = wrong
    response = send(s, create(s), QUESTION, selected_paper_ids=[s["pdf"], "birch"])
    assert response.status_code == 422, response.text
    assert len(s["calls"]) == 1 and "引文" in response.text


def test_deduplicate_linked_clue_and_focus_same_title(comparison_project):
    s = comparison_project
    original = s["store"].get_paper(s["pdf"])
    s["store"].save_paper(Paper(paper_id="clue", title=original.title,
                               metadata={"bibliographic_only": True, "discovery_pdf_id": s["pdf"]}))
    cid = create(s)
    duplicate = send(s, cid, QUESTION, selected_paper_ids=["clue", s["pdf"]])
    assert duplicate.status_code == 422 and "两篇独立的可读原文" in duplicate.text
    assert not s["calls"]
    comparison = send(s, cid, QUESTION, rid="with-second", selected_paper_ids=["clue", s["pdf"], "birch"])
    assert comparison.status_code == 200, comparison.text
    assert [p["paper_id"] for p in s["calls"][-1]["context"]["papers"]] == [s["pdf"], "birch"]
    from core.workspace.schema import GuideDraft
    s["control"]["result"] = GuideDraft(reply="固定单篇回复")
    focus = send(s, cid, f"只看这篇论文《{original.title}》的方法", rid="same-title")
    assert focus.status_code == 200, focus.text
    assert [p["paper_id"] for p in s["calls"][-1]["context"]["papers"]] == [s["pdf"]]


def test_adopted_preprint_relationship_is_visible(comparison_project):
    s = comparison_project
    official = {"doi": "10.5555/compared-work", "title": "Formal publication"}
    s["store"].save_kv("paper-identity:" + s["pdf"], {"local": {"version": "preprint"}, "adopted": official})
    cid = create(s)
    response = send(s, cid, QUESTION, selected_paper_ids=[s["pdf"], "birch"])
    assert response.status_code == 200, response.text
    materials = response.json()["messages"][-1]["reading_materials"]
    assert "已关联正式发表版《Formal publication》" in materials[0]["selection_note"]
    s["store"].save_kv("paper-identity:birch", {"local": {"version": "unknown"}, "adopted": official})
    duplicate = send(s, cid, QUESTION, rid="versions", selected_paper_ids=[s["pdf"], "birch"])
    assert duplicate.status_code == 422 and "所选材料对应同一项研究" in duplicate.text
    assert len(s["calls"]) == 1


@pytest.mark.parametrize(("dois", "expected_status"), [
    pytest.param(("10.5555/shared-work", "https://doi.org/10.5555/SHARED-WORK"), 422, id="same-formal-doi"),
    pytest.param(("10.5555/first-work", "10.5555/second-work"), 200, id="same-title-different-dois"),
    pytest.param(("", ""), 200, id="empty-dois"),
])
def test_adopted_formal_dois(comparison_project, dois, expected_status, record_property):
    s = comparison_project
    ids = [s["pdf"], "birch"]
    original, other = [s["store"].get_paper(pid) for pid in ids]
    other.title = original.title
    s["store"].save_paper(other)
    for pid, doi in zip(ids, dois):
        assert any(chunk.text.strip() for chunk in s["store"].get_paper_chunks(pid))
        s["store"].save_kv("paper-identity:" + pid, {
            "status": "confirmed",
            "local": {"version": "unknown"},
            "adopted": {"doi": doi, "title": original.title},
        })

    response = send(s, create(s), QUESTION, selected_paper_ids=ids)
    record_property("paper_ids", " | ".join(ids))
    record_property("adopted_dois", " | ".join(dois))
    record_property("http_status", response.status_code)
    record_property("provider_calls", len(s["calls"]))
    record_property("detail", response.json().get("detail", ""))
    assert response.status_code == expected_status, (response.status_code, len(s["calls"]))
    if expected_status == 422:
        assert response.json()["detail"] == "所选材料对应同一项研究，请再选一篇独立论文"
        assert not s["calls"]
    else:
        assert len(s["calls"]) == 1
        assert [p["paper_id"] for p in s["calls"][0]["context"]["papers"]] == ids

@pytest.mark.parametrize("missing_ref", [False, True])
def test_full_comparison_binds_per_claim_across_shifted_pages(comparison_project, missing_ref):
    from hashlib import sha256
    from pathlib import Path

    from tests.question_paper_reading_fixture import upload_pdf
    s = comparison_project
    pages = ["Title page", "Background", "Table 2. Micro average F1", "Testing split and methods"]
    uploaded = upload_pdf(s, pages=pages, request_id="shifted-original")
    assert uploaded.status_code == 200, uploaded.text
    other = uploaded.json()["paper_id"]
    ids = [s["pdf"], other]
    versions = [sha256(Path(s["store"].get_paper(pid).pdf_path).read_bytes()).hexdigest() for pid in ids]

    def fixed(context, _):
        a, b = context["papers"]
        assert [a["pdf_version"], b["pdf_version"]] == versions
        assert [e["page"] for e in b["excerpts"]] == [1,2,3,4]
        refs = [e["evidence_id"] for e in a["excerpts"] if e["page"] in (4,5)]
        b_refs = [e["evidence_id"] for e in b["excerpts"] if e["page"] in (3,4)]
        empty = {"a": {}, "b": {}}
        evaluation = {
            "a": {"claims":[{"text":"A 的可核实实验", "evidence_ids":refs}]},
            "b": {"claims":[{"text":"B 的可核实实验", "evidence_ids":["ev-inexistent"] if missing_ref else b_refs}],
                  "missing":"当前片段不足以确认平均分的分母"},
            "comparison":"可对照已核实的实验流程",
        }
        return {"objective":empty,"data":empty,"method":empty,"evaluation":evaluation}

    s["control"]["result"] = fixed
    response = send(s, create(s), QUESTION, selected_paper_ids=ids)
    assert len(s["calls"]) == 1
    if missing_ref:
        assert response.status_code == 422 and "引文编号不属于本次" in response.text
        return
    assert response.status_code == 200, response.text
    m = response.json()["messages"][-1]
    assert [c["page"] for c in m["reading_citations"]] == [4,5,3,4]
    assert [c["paper_id"] for c in m["reading_citations"]] == [ids[0],ids[0],ids[1],ids[1]]
    assert "[原文 1] [原文 2]" in m["content"]
    assert "平均分的分母" in m["content"] and "B 的可核实实验" in m["content"]
    assert m["reading_materials"] == s["calls"][0]["context"]["papers"]


def test_full_comparison_insufficient_single_call_budget_stops_before_provider(comparison_project, monkeypatch):
    from types import SimpleNamespace
    from core.llm.task_router import TaskConfig, TaskRouter
    from tests.question_paper_reading_fixture import upload_pdf

    s = comparison_project
    other = upload_pdf(s, pages=["Title", "Another study's experimental design"],
                       request_id="second-for-budget")
    assert other.status_code == 200
    route = TaskConfig("full_paper_comparison", "deepseek", "budget-test", context_tokens=6000, max_tokens=1000)
    monkeypatch.setattr(TaskRouter, "load", lambda path: SimpleNamespace(get=lambda task: route))
    response = send(s, create(s), QUESTION, selected_paper_ids=[s["pdf"], other.json()["paper_id"]])
    assert response.status_code == 422 and "单次比较额度" in response.text
    assert not s["calls"]


def test_full_comparison_keeps_original_input_boundary(comparison_project, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace

    from core.config import get_config
    from core.llm.task_router import TaskRouter
    from core.workspace.full_paper import input_byte_limit
    from core.workspace.paper_comparison import INSTRUCTIONS, TASK, PaperComparisonDraft
    from tests.question_paper_reading_fixture import upload_pdf

    s = comparison_project
    other = upload_pdf(s, pages=["Title", "Another study's test results"], request_id="budget-boundary-pdf")
    assert other.status_code == 200
    ids = [s["pdf"], other.json()["paper_id"]]
    route = TaskRouter.load(get_config().llm.tasks_config_path).get(TASK)
    assert route.max_tokens == 24_576
    first = send(s, create(s), QUESTION, selected_paper_ids=ids)
    assert first.status_code == 200, first.text
    original = s["calls"].pop()
    assert original["max_tokens_override"] == 24_576
    size = len(original["prompt"].encode("utf-8"))
    reservation = route.context_tokens - route.max_tokens - input_byte_limit(route, INSTRUCTIONS, PaperComparisonDraft)

    for capacity in (24_576, 24_575, 18_000, 12_288, 12_287):
        constrained = replace(route, context_tokens=size + reservation + capacity)
        monkeypatch.setattr(TaskRouter, "load", lambda _: SimpleNamespace(get=lambda _: constrained))
        response = send(s, create(s), QUESTION, selected_paper_ids=ids)
        if capacity < 12_288:
            assert response.status_code == 422 and f"{size - 1} 字节" in response.text, response.text
            assert not s["calls"]
            continue
        assert response.status_code == 200, response.text
        call, = s["calls"]
        assert call["task_type"] == TASK
        assert call["max_tokens_override"] == capacity
        assert call["automatic_retry"] is False
        assert call["temperature_override"] == original["temperature_override"] == 0.2
        assert call["system"] == original["system"] and call["text"] == QUESTION
        assert len(call["prompt"].encode("utf-8")) == size
        assert [paper["comparison_coverage"]["provided_pages"] for paper in call["context"]["papers"]] == [
            [1, 2, 3, 4, 5, 6], [1, 2],
        ]
        s["calls"].clear()
