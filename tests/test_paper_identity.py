"""Project identity, immutable source binding, source failure and choice races."""
from threading import Event, Thread
import pytest

from core.knowledge import KnowledgeStore
from core.knowledge.schema import Paper, PaperChunk
from core.workspace import paper_identity as identity
from core.workspace.paper_identity import IdentityService, Decision, Correction
from tests.test_local_account_isolation import isolated, _login


@pytest.fixture
def stored(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.db")
    store.save_paper(Paper(paper_id="p", title="A Reliable Security Study", source_stage="upload"))
    store.save_paper_chunks([PaperChunk(paper_id="p",chunk_id="c",chunk_index=0,page=1,
        text="A Reliable Security Study\nAlice Smith\nDOI: https://doi.org/10.1234/security.1\nAbstract\nBody")])
    return store, IdentityService(tmp_path / "knowledge.db", "p")


def record(**fields):
    return {"provider":"Crossref", "source_url":"https://api.crossref.org/works/10.1234/security.1",
            "title":"A Reliable Security Study","authors":["Alice Smith","Bob Wu"],"year":2024,
            "doi":"10.1234/security.1","venue":"IEEE Symposium on Security and Privacy",
            "work_type":"proceedings-article",**fields}


def test_exact_doi_and_trace(stored,monkeypatch):
    store, service=stored
    monkeypatch.setattr(identity,"lookup",lambda *a:[record()])
    original=store.get_paper("p").model_dump()
    service.query()
    data=service.read()
    assert data["status"]=="matched" and data["adopted"]["authors"]==["Alice Smith","Bob Wu"]
    assert store.get_paper("p").model_dump()==original
    assert IdentityService(service.db,"p").read()==data
    assert data["local"]["doi_clues"][0]["page"]==1


@pytest.mark.parametrize("text",[
    "A Reliable Security Study\nAlice Smith\nAbstract\nReferences\nDOI: 10.9999/cited.1",
    "A Reliable Security Study\nAlice Smith\nPlease cite DOI: 10.9999/formal.1\nAbstract",
])
def test_cited_doi_never_becomes_upload_identity(stored,text):
    store,service=stored
    store.save_paper_chunks([PaperChunk(paper_id="p",chunk_id="c",chunk_index=0,page=1,text=text)])
    assert service.read()["local"]["doi"]==""


@pytest.mark.parametrize("changed",[
    {"title":"Different Topic"}, {"authors":["Other Author"]},
    {"work_type":"posted-content","venue":"arXiv"},
])
def test_conflicts_require_review(stored,monkeypatch,changed):
    _,service=stored
    monkeypatch.setattr(identity,"lookup",lambda provider,*a:[record(**changed)] if provider=="Crossref" else [])
    service.query()
    if changed.get("work_type")=="posted-content":
        # Type is an external field. It must be retained verbatim, not guessed from name.
        assert service.read()["adopted"]["work_type"]=="posted-content"
    else:
        assert service.read()["status"]=="review"


def test_preprint_relation_and_workshop(stored,monkeypatch):
    store,service=stored
    store.save_paper_chunks([PaperChunk(paper_id="p",chunk_id="c",chunk_index=0,page=1,
        text="arXiv:2401.12345v2\nA Reliable Security Study\nAlice Smith\nDOI: 10.1234/security.1\nAbstract")])
    monkeypatch.setattr(identity,"lookup",lambda *a:[record(venue="IEEE Security and Privacy Workshops")])
    service.query()
    data=service.read()
    assert data["status"]=="review" and data["local"]["arxiv_id"]=="2401.12345v2"
    adopted=service.decide(Decision(revision=data["revision"],action="confirm",candidate_id=data["candidates"][0]["candidate_id"]))
    assert adopted["adopted"]["venue"].endswith("Workshops")
    assert adopted["local"]==data["local"]


def test_failure_retry_late_response_and_isolation(stored,monkeypatch,tmp_path):
    store,service=stored
    def fail(*a):raise TimeoutError()
    monkeypatch.setattr(identity,"lookup",fail)
    service.query()
    assert service.read()["status"]=="unavailable"
    started,release=Event(),Event()
    def slow(*a):
        started.set();assert release.wait(5)
        return [record()]
    monkeypatch.setattr(identity,"lookup",slow)
    thread=Thread(target=service.query);thread.start();assert started.wait(5)
    data=service.read()
    corrected=service.decide(Decision(revision=data["revision"],action="correct",
        correction=Correction(title="User correction",authors=["Human"],venue="User venue")))
    release.set();thread.join(6);assert not thread.is_alive()
    assert service.read()["adopted"]==corrected["adopted"] and service.read()["status"]=="corrected"
    assert service.read()["local"]==corrected["local"]
    other=KnowledgeStore(tmp_path/"other.db");other.save_paper(store.get_paper("p"))
    assert IdentityService(tmp_path/"other.db","p").read()["status"]=="unqueried"
    with pytest.raises(ValueError):
        service.decide(Decision(revision=0,action="reject"))
    monkeypatch.setattr(identity,"lookup",lambda *a:[])
    service.query()
    assert service.read()["adopted"]==corrected["adopted"]


def test_empty_success_and_rejection(stored,monkeypatch):
    _,service=stored
    monkeypatch.setattr(identity,"lookup",lambda *a:[])
    service.query()
    assert service.read()["status"]=="not_found"
    current=service.read()
    service.decide(Decision(revision=current["revision"],action="reject"))
    assert service.read()["status"]=="rejected"


def test_http_ownership_list_and_persistence(isolated,monkeypatch):
    _,_,a,b,pa,pb=isolated
    _login(a,"tester-a@example.com",pa);_login(b,"tester-b@example.com",pb)
    pid=a.post("/api/projects",json={"topic":"Identity test","domain":"ai"}).json()["project_id"]
    uploaded=a.post(f"/api/projects/{pid}/upload-paper",files={"file":("identity.txt",b"A Reliable Security Study\nAlice Smith\nAbstract", "text/plain")})
    assert uploaded.status_code==200,uploaded.text
    paper=uploaded.json()["paper_id"]
    route=f"/api/projects/{pid}/papers/{paper}/identity"
    data=a.get(route).json();assert data["status"]=="unqueried"
    assert b.get(route).status_code==404
    assert b.post(route + "/query").status_code==404
    assert b.put(route,json={"revision":0,"action":"reject"}).status_code==404
    assert a.get(f"/api/projects/{pid}/papers/foreign/identity").status_code==404
    result=a.put(route,json={"revision":0,"action":"correct","correction":{
        "title":"Corrected title","authors":["张三","Alice"],"year":2024,"venue":"完整会议名","work_type":"proceedings-article"}})
    assert result.status_code==200,result.text
    listing=a.get(f"/api/projects/{pid}/papers").json()["papers"][0]
    assert listing["title"]=="Corrected title" and listing["authors"]==["张三","Alice"]
    _login(a,"tester-a@example.com",pa)
    assert a.get(route).json()["status"]=="corrected"
def test_doi_normalization_and_adapter_fields():
    from core.tools.bibliography import crossref_record, openalex_record
    assert identity.normalize_doi("https://doi.org/10.1234/AbC).")=="10.1234/abc"
    source={"DOI":"10.1234/j","title":["中文期刊论文"],"author":[{"family":"张三"},{"given":"Alice","family":"Smith","ORCID":"https://orcid.org/0000-0001-0002-0003"}],
            "type":"journal-article","container-title":["完整期刊名称"],"ISSN":["1234-5678"],
            "issn-type":[{"type":"electronic","value":"1234-5678"}],"published":{"date-parts":[[2024]]}}
    parsed=crossref_record(source)
    assert parsed["work_type"]=="journal-article" and parsed["authors"]==["张三","Alice Smith"]
    assert parsed["issn_types"][0]["type"]=="electronic"
    empty=openalex_record({"id":"https://openalex.org/W1","title":"Unknown venue","authorships":[]})
    assert empty["venue"]=="" and empty["source_id"] is None


def test_duplicate_query_admission(stored,monkeypatch):
    _,service=stored
    entered,release=Event(),Event()
    def lookup(*a):
        entered.set()
        assert release.wait(5)
        return []
    monkeypatch.setattr(identity,"lookup",lookup)
    identity.submit_query(service)
    assert entered.wait(5)
    for _ in range(10):
        identity.submit_query(service)
    assert len(identity.PENDING)==1
    release.set()
    import time
    for _ in range(100):
        if not identity.PENDING:break
        time.sleep(.02)
    assert not identity.PENDING
def test_existing_reading_snapshots_survive_formal_version_association(tmp_path,monkeypatch):
    from tests.research_partner_fixture import sample,create,send
    from tests.question_paper_reading_fixture import seed,explain
    with sample(tmp_path) as state:
        paper=seed(state)
        state["control"]["result"]=explain
        cid=create(state)
        response=send(state,cid,"只看这篇论文的方法",rid="before",selected_paper_ids=[paper])
        assert response.status_code==200,response.text
        snapshot=response.json()["messages"][-1]
        assert snapshot["reading_citations"]
        store=state["store"]
        original=store.get_paper(paper)
        chunks=store.get_paper_chunks(paper)
        service=IdentityService(state["api"]._CONFIG.paths.project_db(state["pid"]),paper)
        monkeypatch.setattr(identity,"lookup",lambda *a:[record()])
        service.query()
        current=service.read()
        service.decide(Decision(revision=current["revision"],action="confirm",candidate_id=current["candidates"][0]["candidate_id"]))
        messages=state["a"].get(f"/api/projects/{state['pid']}/conversations/{cid}/messages").json()["messages"]
        saved=next(m for m in messages if m["message_id"]==snapshot["message_id"])
        assert saved["reading_citations"]==snapshot["reading_citations"]
        assert saved["reading_materials"]==snapshot["reading_materials"]
        assert store.get_paper(paper)==original and store.get_paper_chunks(paper)==chunks


def test_same_title_different_author_no_doi_stays_pending(stored,monkeypatch):
    store,service=stored
    original=store.get_paper("p");original.authors=["Alice Smith"];store.save_paper(original)
    store.save_paper_chunks([PaperChunk(paper_id="p",chunk_id="c",chunk_index=0,page=1,
        text="A Reliable Security Study\nAlice Smith\nAbstract")])
    monkeypatch.setattr(identity,"lookup",lambda *a:[record(authors=["Another Person"])])
    service.query()
    data=service.read()
    assert data["status"]=="review" and not data["adopted"]
    assert data["candidates"][0]["conflicts"]==["第一作者不同"]
@pytest.mark.parametrize("index",[0,1,2])
def test_real_record_fixed_replay_through_pdf_upload(isolated,monkeypatch,index):
    import json
    from pathlib import Path
    from tests.question_paper_reading_fixture import make_pdf
    source=json.loads((Path(__file__).parent/"fixtures/paper_identity_records.json").read_text(encoding="utf8"))[index]
    _,_,a,_,password,_=isolated
    _login(a,"tester-a@example.com",password)
    pid=a.post("/api/projects",json={"topic":"Controlled bibliography replay","domain":"ai"}).json()["project_id"]
    import core.tools
    monkeypatch.setattr(core.tools,"mineru_is_available",lambda:False)
    text=source["title"]+"\n"+"; ".join(source["authors"])+"\nDOI: "+source["doi"]+"\nAbstract\nControlled PDF fixture"
    pdf_bytes=make_pdf([text])
    response=a.post(f"/api/projects/{pid}/upload-paper",files={"file":("fixture.pdf",pdf_bytes,"application/pdf")},
                    data={"title":source["title"]})
    assert response.status_code==200,response.text
    paper=response.json()["paper_id"]
    from web import api
    service=IdentityService(api._CONFIG.paths.project_db(pid),paper)
    monkeypatch.setattr(identity,"lookup",lambda *args:[dict(source)])
    service.query()
    data=a.get(f"/api/projects/{pid}/papers/{paper}/identity").json()
    assert data["status"]=="matched"
    assert data["adopted"]["authors"]==source["authors"]
    assert data["adopted"]["venue"]==source["venue"]
    assert data["adopted"]["work_type"]==source["work_type"]
    assert data["adopted"]["doi"]==source["doi"]
    assert a.get(f"/api/projects/{pid}/papers/{paper}/pdf").content==pdf_bytes
def test_audited_http_sends_only_bibliography_identifiers(stored,monkeypatch):
    from types import SimpleNamespace
    from core.tools.bibliography import lookup
    import requests
    import sqlite3
    _,service=stored
    sent=[]
    def get(url,**kwargs):
        sent.append((url,kwargs))
        item={"DOI":"10.1234/security.1","title":["A Reliable Security Study"],"author":[{"given":"Alice","family":"Smith"}]}
        payload={"message":item} if "crossref" in url else {"results":[]}
        return SimpleNamespace(status_code=200,headers={},raise_for_status=lambda:None,json=lambda:payload)
    monkeypatch.setattr(requests,"get",get)
    monkeypatch.setattr(identity,"lookup",lookup)
    service.query()
    assert len(sent)==2
    for url,kwargs in sent:
        assert kwargs["timeout"]==10 and kwargs["allow_redirects"] is False
        assert "front_text" not in str(kwargs) and "Abstract" not in str(kwargs)
    with sqlite3.connect(service.db) as db:
        entries=db.execute("select kind,name from sra_call_audit where event='network'").fetchall()
    assert len(entries)==2 and all(row[0]=="source" for row in entries)
def test_cross_provider_conflict_is_visible(stored,monkeypatch):
    _,service=stored
    monkeypatch.setattr(identity,"lookup",lambda provider,*args:[record(
        provider=provider,year=2023 if provider=="Crossref" else 2024)])
    service.query()
    data=service.read()
    assert data["status"]=="review" and data["adopted"] is None
    assert all("不同来源的年份不一致" in c["conflicts"] for c in data["candidates"])
