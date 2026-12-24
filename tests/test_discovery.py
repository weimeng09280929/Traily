"""Discovery proofs: controlled increments, isolated accounts and existing project entrypoints."""
from pathlib import Path
import json
from copy import deepcopy
from threading import Event,Thread
import pytest
from core.workspace.discovery import DiscoveryStore,ObjectInput,Work,public_url,work_key,add_to_project
from core.tools.discovery_sources import parse_publications
from core.knowledge import KnowledgeStore
from core.workspace.paper_identity import IdentityService,Decision
from core.workspace.channel_evaluation import evaluate
from tests.test_local_account_isolation import isolated,_login

@pytest.fixture
def service(tmp_path):return DiscoveryStore(tmp_path/'discovery.sqlite','alice')

def test_source_snapshots_are_tied_to_lab_not_institution(service):
    for key in ('nisl','seclab'):
        obj=service.get(key);assert len(obj['works'])>=2 and obj['members']
        for raw in obj['works']:Work.model_validate(raw);assert raw['relation_url'].endswith('/publications/')
    assert service.get('chao-zhang-nisl')['scholar_url'] is None
    # A person's current institution is distinct from authors' affiliations at publication.
    assert 'institution' not in service.get('nisl')['works'][0]


def test_follow_increment_dedup_failure_and_seen(service,monkeypatch):
    import core.workspace.discovery as module
    obj=service.get('nisl');works=deepcopy(obj['works'])
    service.follow('nisl',True);assert not service.detail('nisl')['new_works']
    monkeypatch.setattr(module,'refresh_publications',lambda key:works)
    no_new=service.refresh('nisl');assert not no_new['new_works']
    added=dict(works[0],title='CONTROLLED added paper',doi='10.1234/added',source_url='https://example.org/added')
    works.append(added)
    increment=service.refresh('nisl');assert len(increment['new_works'])==1
    repeated=service.refresh('nisl');assert len(repeated['new_works'])==1
    before=service.detail('nisl')
    monkeypatch.setattr(module,'refresh_publications',lambda key:(_ for _ in ()).throw(TimeoutError()))
    after=service.refresh('nisl')
    assert after['works']==before['works'] and after['last_success_at']==before['last_success_at'] and after['last_error']
    seen=service.mark_seen('nisl');assert not seen['new_works']
    service.follow('nisl',False);assert service.detail('nisl')['follow'] is None
    assert DiscoveryStore(service.path,'bob').detail('nisl')['follow'] is None
    import os
    if evidence:=os.environ.get('SRA_DISCOVERY_EVIDENCE'):
        Path(evidence).write_text(json.dumps({'mode':'controlled offline provider; synthetic addition never enters a project','baseline_count':len(obj['works']),'unchanged_new_count':len(no_new['new_works']),'increment_new_count':len(increment['new_works']),'repeat_new_count':len(repeated['new_works']),'repeat_total_count':len(repeated['works']),'failure_last_success_preserved':after['last_success_at']==before['last_success_at'],'failure_works_preserved':after['works']==before['works'],'after_mark_seen_new_count':len(seen['new_works']),'other_account_follow':None},indent=2),encoding='utf8')


def custom(**changes):
    return {'kind':'author','name':'Chao Zhang','homepage':'https://example.org/person','institution':'Different Lab','source_kind':'author_homepage',**changes}


def test_homonyms_and_local_only_custom_source(service):
    first=service.save_custom(custom())
    second=service.save_custom(custom(homepage='https://example.org/other',institution='Another Lab'))
    assert first['id']!=second['id'] and first['verification']=='用户提供，未独立核验'
    assert service.get('chao-zhang-nisl')['institution']!=first['institution']
    assert DiscoveryStore(service.path,'other').objects()==service.seeds()
    after=service.refresh(first['id']);assert '未访问该网址' in after['last_error'] and after.get('last_success_at') is None

@pytest.mark.parametrize('url',['http://127.0.0.1/a','http://10.0.0.1','http://[::1]/','http://localhost/','file:///tmp/x','https://user:pass@example.org','http://example.org:9999/'])
def test_supplied_urls_are_public_links_only(url):
    with pytest.raises(ValueError):public_url(url)


def test_original_call_not_awards_or_submission(service,tmp_path):
    db=tmp_path/'project.db';KnowledgeStore(db)
    for kind in ('award_news','submission'):
        obj=service.save_custom(custom(kind='challenge',source_kind=kind,name='Only '+kind))
        with pytest.raises(ValueError):add_to_project(db,obj)
    obj=service.detail('challenge-2024-24')
    assert obj['event_status'].startswith('已结束')
    assert not add_to_project(db,obj)['already_added']
    assert add_to_project(db,obj)['already_added']
    m=KnowledgeStore(db).get_kv('discovery.requirements')[0]
    assert m['issuer'] and m['sources'][0]['location'].endswith('第1–5页')


def test_add_reuses_identity_and_channel_and_deduplicates(service,tmp_path):
    db=tmp_path/'project.db';store=KnowledgeStore(db)
    obj=service.get('nisl');work=next(w for w in obj['works'] if w['title']=='Test Suites Guided Vulnerability Validation for Node.js Applications')
    first=add_to_project(db,obj,work_key(work));assert not first['already_added']
    again=add_to_project(db,obj,work_key(work));assert again['already_added'] and len(store.list_papers())==1
    identity=IdentityService(db,first['paper_id']);data=identity.read()
    assert data['adopted'] is None and evaluate(data)['status']=='pending'
    confirmed=identity.decide(Decision(revision=0,action='confirm',candidate_id=data['candidates'][0]['candidate_id']))
    assert evaluate(confirmed)['ccf']['entry']['rank']=='A'
    p=store.get_paper(first['paper_id']);assert not p.pdf_path and not store.get_paper_chunks(p.paper_id) and p.metadata['discovery_origins'][0]['object_id']=='nisl'


def test_late_refresh_does_not_overwrite_manual_edit(service,monkeypatch):
    import core.workspace.discovery as module
    obj=service.save_custom(custom());oid=obj['id']
    obj['refresh_key']='nisl'
    with service.connect() as c:c.execute('UPDATE objects SET value=? WHERE owner=? AND id=?',(json.dumps(obj),service.user,oid))
    started,release=Event(),Event();errors=[]
    def slow(key):started.set();assert release.wait(5);return service.get('nisl')['works']
    monkeypatch.setattr(module,'refresh_publications',slow)
    def refresh():
        try:service.refresh(oid)
        except ValueError as e:errors.append(str(e))
    thread=Thread(target=refresh);thread.start();assert started.wait(5)
    service.save_custom(custom(institution='User just corrected'),oid,obj['revision'])
    release.set();thread.join(5)
    assert errors and service.get(oid)['institution']=='User just corrected'


def test_http_workflow_accounts_requirements_attachments_and_pdf_link(isolated,monkeypatch):
    _,_,a,b,pa,pb=isolated;_login(a,'tester-a@example.com',pa);_login(b,'tester-b@example.com',pb)
    pid=a.post('/api/projects',json={'topic':'Discovery isolated','domain':'security'}).json()['project_id']
    assert a.post('/api/discovery/objects/nisl/follow',json={'active':True}).status_code==200
    assert b.get('/api/discovery/objects/nisl').json()['follow'] is None
    obj=a.get('/api/discovery/objects/nisl').json();work=next(w for w in obj['works'] if w['title']=='Test Suites Guided Vulnerability Validation for Node.js Applications')
    route=f'/api/projects/{pid}/discovery/add'
    first=a.post(route,json={'object_id':'nisl','work_key':work['key']});assert first.status_code==200,first.text
    paper=first.json()['paper_id']
    assert a.post(route,json={'object_id':'nisl','work_key':work['key']}).json()['already_added']
    assert b.post(route,json={'object_id':'nisl','work_key':work['key']}).status_code==404
    for kind in ('award_news','submission'):
        other=a.post('/api/discovery/objects',json={'object':custom(kind='challenge',source_kind=kind,name='Only '+kind)}).json()
        assert a.post(route,json={'object_id':other['id']}).status_code==409
    identity=a.get(f'/api/projects/{pid}/papers/{paper}/identity').json()
    assert a.put(f'/api/projects/{pid}/papers/{paper}/identity',json={'action':'confirm','revision':0,'candidate_id':identity['candidates'][0]['candidate_id']}).status_code==200
    assert a.get(f'/api/projects/{pid}/papers/{paper}/channel-evaluation').json()['ccf']['label']=='CCF A 类'
    assert a.post(route,json={'object_id':'challenge-2024-24'}).status_code==200
    _login(a,'tester-a@example.com',pa)
    assert a.get(f'/api/projects/{pid}/discovery/materials').json()['requirements'][0]['name']=='基于信创环境的网络安全测试验证靶场平台'
    attached=a.post('/api/discovery/attachments',files={'file':('source.txt',b'Original source paragraph','text/plain')})
    assert attached.status_code==200,attached.text
    aid=attached.json()['attachment_id']
    assert a.get('/api/discovery/attachments/'+aid).content==b'Original source paragraph'
    assert b.get('/api/discovery/attachments/'+aid).status_code==404
    saved=a.post('/api/discovery/objects',json={'object':custom(attachment_id=aid)});assert saved.status_code==200,saved.text
    assert b.get('/api/discovery/objects/'+saved.json()['id']).status_code==404
    assert b.put('/api/discovery/objects/'+saved.json()['id'],json={'object':custom(),'revision':1}).status_code==404
    from tests.question_paper_reading_fixture import make_pdf
    import core.tools
    monkeypatch.setattr(core.tools,'mineru_is_available',lambda:False)
    raw=make_pdf(['Original uploaded version has its own page 1.'])
    pdf=a.post(f'/api/projects/{pid}/upload-paper',files={'file':('original.pdf',raw,'application/pdf')}).json()['paper_id']
    response=a.post(f'/api/projects/{pid}/discovery/link-pdf',json={'clue_id':paper,'pdf_id':pdf});assert response.status_code==200,response.text
    assert a.get(f'/api/projects/{pid}/papers/{pdf}/pdf').content==raw
    listing=a.get(f'/api/projects/{pid}/papers').json()['papers']
    assert next(p for p in listing if p['paper_id']==pdf)['discovery_origins'][0]['object_id']=='nisl'
    assert next(p for p in listing if p['paper_id']==paper)['bibliographic_only']


def test_bounded_http_never_follows_redirect_and_rejects_oversize(monkeypatch):
    import requests
    from core.tools.http import http_get
    class Response:
        status_code=302;headers={'Location':'http://127.0.0.1/private'}
        def iter_content(self,size):return iter([b'abc',b'def'])
        def close(self):self.closed=True
    r=Response();calls=[]
    def get(url,**kwargs):calls.append(kwargs);return r
    monkeypatch.setattr(requests,'get',get)
    with pytest.raises(requests.RequestException):http_get('https://example.org/',timeout=1,max_bytes=4)
    assert r.closed and len(calls)==1 and calls[0]['allow_redirects'] is False and calls[0]['stream'] is True


def test_same_institution_different_labs_not_merged(service):
    a=service.save_custom(custom(kind="team",name="Lab One",institution="Same University",homepage="https://example.org/lab1",source_kind="team_homepage"))
    b=service.save_custom(custom(kind="team",name="Lab Two",institution="Same University",homepage="https://example.org/lab2",source_kind="team_homepage"))
    assert a["id"]!=b["id"] and a["works"]==[] and b["works"]==[]


def test_bibliographic_only_reading_stops_before_model_call(tmp_path):
    from tests.research_partner_fixture import sample,create,send
    with sample(tmp_path) as state:
        obj=DiscoveryStore(tmp_path/"discovery.sqlite","fixture").get("nisl")
        result=add_to_project(state["api"]._CONFIG.paths.project_db(state["pid"]),obj,work_key(obj["works"][0]))
        cid=create(state)
        response=send(state,cid,"只看这篇论文的方法怎样工作",rid="metadata-no-text",selected_paper_ids=[result["paper_id"]])
        assert "仅书目线索" in response.text and not state["calls"]
        assert state["store"].get_paper(result["paper_id"])


def test_canonical_source_url_and_doi_keys():
    assert public_url("HTTPS://EXAMPLE.ORG:443/paper#top")=="https://example.org/paper"
    assert work_key({"doi":"https://doi.org/10.1234/ABC","source_url":"https://example.org/a"})==work_key({"doi":"10.1234/abc","source_url":"https://example.org/b"})
