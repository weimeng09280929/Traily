"""Full reading through the ordinary conversation API with a fixed provider."""
from hashlib import sha256

from pypdf import PdfReader

from tests.question_paper_reading_fixture import upload_pdf
from tests.research_partner_fixture import create, sample, send


def test_local_original_and_full_delivery(tmp_path):
    with sample(tmp_path) as s:
        result = upload_pdf(s, pages=["PAGE ONE: introduction", "PAGE TWO: methods",
                                      "PAGE THREE: evaluation"])
        assert result.status_code == 200, result.text
        pid = result.json()["paper_id"]
        route = f"/api/projects/{s['pid']}/papers/{pid}/pdf/preview"
        original = s["a"].get(route)
        assert original.status_code == 200
        assert original.headers["content-disposition"].startswith("inline")
        digest = sha256(original.content).hexdigest()
        assert original.headers["x-pdf-version"] == digest
        assert s["a"].get(route, params={"version":"0"*64}).status_code == 409
        assert s["b"].get(route).status_code == 404
        assert s["a"].get(route.replace(pid,"abstract-only")).status_code == 404
        missing = s["a"].get(route.replace(pid,"unavailable-original"))
        assert missing.status_code == 404 and "尚无 PDF" in missing.json()["detail"]
        assert not s["calls"]

        def fixed(context, _):
            pages = context["papers"][0]["excerpts"]
            return {"claims":[{"text":"固定验收，定位方法和评价。",
                               "evidence_ids":[p["evidence_id"] for p in pages[1:]]}]}

        s["control"]["result"] = fixed
        cid = create(s)
        request = {"paper_id":pid,"version":digest}
        result = send(s,cid,"请通读论文并核对方法与评价",full_reading=request)
        assert result.status_code == 200, result.text
        m = result.json()["messages"][-1]
        pdf = PdfReader(s["store"].get_paper(pid).pdf_path)
        windows = s["calls"][0]["context"]["papers"][0]["excerpts"]
        assert [e["page"] for e in windows] == [1,2,3]
        assert [e["text"] for e in windows] == [page.extract_text() for page in pdf.pages]
        assert [c["page"] for c in m["reading_citations"]] == [2,3]
        assert m["reading_materials"][0]["full_reading"]["provided_pages"] == [1,2,3]
        assert m["reading_materials"][0]["pdf_version"] == digest
        wrong = send(s,cid,"请通读",rid="version",full_reading={**request,"version":"0"*64})
        assert wrong.status_code == 422 and len(s["calls"]) == 1


def test_full_delivery_batches_keep_order_and_unreadable_pages(monkeypatch):
    import json
    from types import SimpleNamespace

    from core.llm.task_router import TaskRouter
    from core.workspace.full_paper import full_reading_guidance

    route = SimpleNamespace(context_tokens=10000, max_tokens=1000)
    monkeypatch.setattr(TaskRouter,"load",lambda _: SimpleNamespace(get=lambda task: route))
    expected = {i: (f"page {i} "*240) for i in range(1,7) if i!=3}
    context = {"full_reading":{"paper_id":"paper","title":"PDF","pdf_version":"0"*64,
                "page_count":6,"pages":[{"page":i,"text":text} for i,text in expected.items()],
                "omitted":[{"page":3,"reason":"无可提取文本"}],"check_layout":[6]}}
    calls = []

    class Provider:
        def structured_output(self, **kwargs):
            assert not kwargs["automatic_retry"]
            packet = kwargs["prompt"].split("\n",1)[1].split("\n",1)[0]
            sent = json.loads(packet)["papers"][0]["excerpts"]
            calls.append(sent)
            return {"claims":[{"text":"固定验收","evidence_ids":[sent[0]["evidence_id"]]}]}

    draft = full_reading_guidance(Provider(),"核对全文",context)
    assert len(calls)>1 and "5/6 页" in draft.reply and "第 3 页" in draft.reply
    pages = {}
    for excerpt in [excerpt for call in calls for excerpt in call]:
        pages[excerpt["page"]] = pages.get(excerpt["page"],"")+excerpt["text"]
    assert pages == expected
    saved = context["_delivered_context"]["papers"][0]["full_reading"]
    assert len(saved["batches"]) == len(calls) and saved["provided_pages"] == list(expected)
