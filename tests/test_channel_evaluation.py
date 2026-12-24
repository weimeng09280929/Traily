"""Channel-level rankings; authoritative CCF copy and synthetic licensed-data fixtures."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3

import pytest

from core.workspace.channel_evaluation import evaluate,import_rows,normal,catalogs,summary,journal_rows
from core.workspace.paper_identity import IdentityService
from tests.test_local_account_isolation import isolated,_login

TDSC="IEEE Transactions on Dependable and Secure Computing"
CCS="Proceedings of the 2014 ACM SIGSAC Conference on Computer and Communications Security"


def chosen(venue=TDSC,work_type="journal-article",year=2023,**kwargs):
    return {"status":"confirmed","revision":2,"local":{},"adopted":{
        "venue":venue,"work_type":work_type,"year":year,**kwargs}}


def row(system="JCR_JIF",year=2023,subject="COMPUTER SCIENCE, INFORMATION SYSTEMS",**kwargs):
    return {"system":system,"year":year,"version":str(year)+"-fixture","channel_id":"tdsc",
            "name":TDSC,"issns":["1545-5971"],"source_id":None,"aliases":[],
            "subject":subject,"subject_level":"jif_category","quartile":2,"indexed":None,
            "source_url":"https://example.org/isolated-fixture","source_name":"隔离合成测试数据",
            "license_note":"仅隔离测试，无真实分区含义",**kwargs}


def load(tmp_path,rows):
    path=tmp_path/"batch.json";path.write_text(json.dumps(rows),encoding="utf8")
    db=tmp_path/"journal.sqlite"
    return db,path,import_rows(path,db)


def test_bundled_catalog_and_positive_negative(tmp_path):
    catalog=catalogs()[0]
    assert len(catalog["entries"])==63
    assert catalog["coverage"]=={"journals":17,"conferences":46}
    assert catalog["publication_date"] == "2026-03-31"
    assert catalog["official_notice_url"].endswith("/2026-03-31/870181.shtml")
    assert catalog["copy_sha256"] == "271b630b576bf8a4f802e767f5694caded93680e22b3a19bef7902591c45c1d3"
    tdsc=evaluate(chosen(),db=tmp_path/"empty")
    assert tdsc["ccf"]["entry"]["rank"]=="A"
    assert tdsc["ccf"]["entry"]["name"]==TDSC
    assert all(s["label"]=="该年度未核验" for s in tdsc["journals"].values())
    assert evaluate(chosen("Communications of the ACM"),db=tmp_path/"empty")["ccf"]["status"]=="unmatched"
    assert evaluate(chosen("CCS","proceedings-article"),db=tmp_path/"empty")["ccf"]["status"]=="unmatched"


@pytest.mark.parametrize("venue,expected",[
    (CCS,"matched"),
    ("Proceedings of the 2009 ACM workshop on Cloud computing security","unmatched"),
    ("Proceedings of the ACM SIGSAC Conference on Computer and Communications Security Companion","unmatched"),
    ("ACM Conference on Computer and Communications Security Satellite","unmatched"),
    ("IEEE Computer Security Foundations Workshop","matched"),
])
def test_preserve_distinguishing_words(tmp_path,venue,expected):
    result=evaluate(chosen(venue,"proceedings-article"),db=tmp_path/"empty")
    assert result["ccf"]["status"]==expected
    assert all(v["label"]=="不适用" for v in result["journals"].values())


def test_candidates_rejected_and_changed_identity(tmp_path):
    for status in ("review","rejected","unqueried"):
        identity=chosen();identity["status"]=status
        assert evaluate(identity,db=tmp_path/"empty")["status"]=="pending"
    identity=chosen(CCS,"proceedings-article")
    assert evaluate(identity,db=tmp_path/"empty")["ccf"]["label"]=="CCF A 类"
    identity["adopted"]["venue"]+=" workshop"
    assert evaluate(identity,db=tmp_path/"empty")["ccf"]["label"]=="当前已收录目录未匹配"


def test_years_all_subjects_and_missing(tmp_path):
    rows=[row(),row(subject="COMPUTER SCIENCE, SOFTWARE ENGINEERING",quartile=3),row(year=2024,quartile=1),
          row(system="SCIE",subject="SCIE",subject_level="coverage",quartile=None,indexed=None),
          row(system="CAS",subject="计算机科学",subject_level="major",quartile=2),
          row(system="CAS",subject="计算机：信息系统",subject_level="minor",quartile=3)]
    db,_,_=load(tmp_path,rows)
    result=evaluate(chosen(issn=["1545-5971"]),db=db)
    assert [r["quartile"] for r in result["journals"]["JCR_JIF"]["rows"]]==[2,3]
    assert result["journals"]["SCIE"]["rows"][0]["indexed"] is None
    assert {r["subject_level"] for r in result["journals"]["CAS"]["rows"]}=={"major","minor"}
    assert evaluate(chosen(year=2022,issn=["1545-5971"]),db=db)["journals"]["JCR_JIF"]["status"]=="missing"
    assert evaluate(chosen(issn=["1545-5971"]),year=2024,db=db)["journals"]["JCR_JIF"]["rows"][0]["quartile"]==1
    assert "2 条学科结果" in summary(result)
    assert "中科院大类 计算机科学 2 区" in summary(result)
    assert "中科院小类 计算机：信息系统 3 区" in summary(result)


def test_identifier_name_conflict_and_ambiguous_alias(tmp_path):
    db,_,_=load(tmp_path,[row()])
    assert evaluate(chosen("Completely Different Journal",issn=["1545-5971"]),db=db)["journals"]["JCR_JIF"]["status"]=="review"
    db2=tmp_path/"second.sqlite"
    rows=[row(aliases=["Shared complete journal alias"]),
          row(channel_id="second",name="Another Journal of Security",issns=["1939-1374"],aliases=["Shared complete journal alias"])]
    f=tmp_path/"ambiguous.json";f.write_text(json.dumps(rows))
    import_rows(f,db2)
    assert evaluate(chosen("Shared complete journal alias"),db=db2)["journals"]["JCR_JIF"]["status"]=="review"


def test_atomic_import_duplicate_and_conflict(tmp_path):
    db,path,result=load(tmp_path,[row()])
    assert result["inserted"]==1 and import_rows(path,db)["inserted"]==0
    path.write_text(json.dumps([row(subject="new subject"),row(quartile=4)]))
    with pytest.raises(ValueError):import_rows(path,db)
    assert len(journal_rows(db))==1


@pytest.mark.parametrize("change",[
    {"quartile":5},{"quartile":True},{"indexed":"true"},{"year":"2023"},{"system":"JCR"},{"year":None},{"version":""},{"subject":""},
    {"issns":["1545-5972"]},{"issns":[]},{"source_id":"https://openalex.org/W123"},
    {"system":"SCIE"},{"source_url":"javascript:alert(1)"},{"license_note":""},{"source_url":"https://"},{"source_url":"https://user:secret@example.org"},
])
def test_invalid_import_does_not_publish(tmp_path,change):
    path=tmp_path/"bad.json";path.write_text(json.dumps([row(**change)]))
    with pytest.raises(ValueError):import_rows(path,tmp_path/"bad.sqlite")
    assert journal_rows(tmp_path/"bad.sqlite")==[]


def test_multiple_versions_explicit_selection(tmp_path):
    db,_,_=load(tmp_path,[row(),row(version="2023-revised-fixture",quartile=1)])
    assert evaluate(chosen(),db=db)["journals"]["JCR_JIF"]["status"]=="review"
    data=evaluate(chosen(),journal_versions={"JCR_JIF":"2023-fixture"},db=db)
    assert data["journals"]["JCR_JIF"]["rows"][0]["quartile"]==2


def test_http_changes_invalidate_and_preserve_original(isolated,monkeypatch,tmp_path):
    _,_,a,b,pa,pb=isolated
    monkeypatch.setenv("SRA_CHANNEL_DATA_DB",str(tmp_path/"missing"))
    _login(a,"tester-a@example.com",pa);_login(b,"tester-b@example.com",pb)
    pid=a.post("/api/projects",json={"topic":"Channel test","domain":"ai"}).json()["project_id"]
    upload=a.post(f"/api/projects/{pid}/upload-paper",files={"file":("original.txt",b"Unchanged original","text/plain")}).json()
    paper=upload["paper_id"];route=f"/api/projects/{pid}/papers/{paper}/identity"
    assert b.get(route.replace("identity","channel-evaluation")).status_code==404
    for rev,venue in enumerate((CCS,CCS+" Workshop")):
        response=a.put(route,json={"revision":rev,"action":"correct","correction":{
            "title":"Original title","venue":venue,"work_type":"proceedings-article","year":2014,
            "issn":["1545-5971"],"source_id":"https://openalex.org/S123"}})
        assert response.status_code==200,response.text
        assert not response.json()["adopted"].get("issn")
        value=a.get(route).json()
        assert value["channel_evaluation"]["ccf"]["status"]==("matched" if rev==0 else "unmatched")
    assert a.put(route,json={"revision":2,"action":"reject"}).status_code==200
    assert a.get(route).json()["channel_evaluation"]["status"]=="pending"
    listing=a.get(f"/api/projects/{pid}/papers").json()["papers"]
    assert listing[0]["channel_evaluation_summary"]=="待确认发表出处"


def test_source_id_conflict_even_with_same_issn(tmp_path):
    db,_,_=load(tmp_path,[row(source_id="https://openalex.org/S123")])
    result=evaluate(chosen(issn=["1545-5971"],source_id="https://openalex.org/S456"),db=db)
    assert result["journals"]["JCR_JIF"]["status"]=="review"


def test_catalog_upgrade_and_preprint_label(tmp_path,monkeypatch):
    import core.workspace.channel_evaluation as module
    original=catalogs()[0]
    identity=chosen();identity["local"]={"version":"preprint"}
    first=evaluate(identity,db=tmp_path/"empty")
    assert first["linked_formal_version"]
    updated=deepcopy(original);updated["version"]="test-upgrade"
    updated["entries"][0]["rank"]="B"
    monkeypatch.setattr(module,"catalogs",lambda:[updated])
    second=evaluate(identity,db=tmp_path/"empty")
    assert second["ccf"]["label"]=="CCF B 类" and second["fingerprint"]!=first["fingerprint"]
    identity["adopted"]["work_type"]="preprint"
    assert not evaluate(identity,db=tmp_path/"empty")["linked_formal_version"]


def test_cli_atomic_and_idempotent(tmp_path):
    import subprocess,sys
    path=tmp_path/"batch.json";db=tmp_path/"journal.sqlite"
    path.write_text(json.dumps([row()]),encoding="utf8")
    cmd=[sys.executable,"-m","tools.import_channel_evaluations",str(path),"--database",str(db)]
    first=subprocess.run(cmd,capture_output=True,text=True)
    assert first.returncode==0 and json.loads(first.stdout)["inserted"]==1
    again=subprocess.run(cmd,capture_output=True,text=True)
    assert again.returncode==0 and json.loads(again.stdout)["inserted"]==0
    path.write_text(json.dumps([row(subject="new category"),row(quartile=4)]),encoding="utf8")
    failure=subprocess.run(cmd,capture_output=True)
    assert failure.returncode==2 and len(journal_rows(db))==1


@pytest.mark.parametrize("index,ccf",[(0,"unmatched"),(1,"matched"),(2,"unmatched")])
def test_stage1_real_bibliography_fixed_replay(index,ccf,tmp_path):
    records=json.loads((Path(__file__).parent/"fixtures/paper_identity_records.json").read_text(encoding="utf8"))
    source=records[index]
    result=evaluate({"status":"confirmed","adopted":source,"local":{}},db=tmp_path/"empty")
    assert result["ccf"]["status"]==ccf
    if index==1:
        assert result["ccf"]["entry"]["rank"]=="A"
    if index in (1,2):
        assert all(v["status"]=="not_applicable" for v in result["journals"].values())


def test_first_batch_conflict_leaves_readable_empty_store(tmp_path):
    path=tmp_path/"conflict.json";db=tmp_path/"new.sqlite"
    path.write_text(json.dumps([row(),row(quartile=4)]),encoding="utf8")
    with pytest.raises(ValueError):import_rows(path,db)
    assert journal_rows(db)==[]
    assert evaluate(chosen(),db=db)["journals"]["JCR_JIF"]["status"]=="missing"


def test_short_canonical_journal_name_with_identifier(tmp_path):
    db,_,_=load(tmp_path,[row(name="Cell",channel_id="cell",issns=["0092-8674"])])
    result=evaluate(chosen("Cell",issn=["0092-8674"]),db=db)
    assert result["journals"]["JCR_JIF"]["status"]=="verified"
