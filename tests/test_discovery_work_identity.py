"""Regression: a provenance list page is not a unique paper identifier."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from core.knowledge import KnowledgeStore
from core.knowledge.schema import Paper
from core.workspace.discovery import DiscoveryStore, add_to_project, work_key
from tests.test_local_account_isolation import isolated, _login

SHARED = 'https://example.org/lab/publications/'

def work(title='Paper Alpha', doi='', url=SHARED, **extra):
    return dict(title=title, authors=['Alice Researcher'], year=2024, venue='Example Conference',
                doi=doi, work_type='proceedings-article', source_url=url, provider='Controlled fixture',
                relation_url=SHARED, relation_excerpt='Controlled source lists this named work.', **extra)

def team(works, oid='fixture-team'):
    return dict(id=oid, kind='team', name=oid, homepage='https://example.org/'+oid,
                verification='Controlled fixture, not real publication verification', works=works)

@pytest.mark.parametrize('mode',['different-doi-shared-page','same-doi-different-pages','no-doi-shared-list'])
def test_independent_selection_addition_and_origin(tmp_path,mode):
    db=tmp_path/'project.db';store=KnowledgeStore(db)
    if mode=='different-doi-shared-page':
        a,b=work(doi='10.1234/alpha'),work('Paper Beta',doi='10.1234/beta')
    elif mode=='same-doi-different-pages':
        a,b=work(doi='10.1234/alpha',url='https://example.org/lab-a/paper'),work(doi='https://doi.org/10.1234/ALPHA',url='https://example.org/lab-b/paper')
    else:a,b=work(),work('Paper Beta')
    first=add_to_project(db,team([a]),work_key(a))
    obj=team([a,b] if mode!='same-doi-different-pages' else [b], 'team-b')
    second=add_to_project(db,obj,work_key(b))
    papers=store.list_papers()
    if mode=='same-doi-different-pages':
        assert second['already_added'] and second['paper_id']==first['paper_id'] and len(papers)==1
        assert {o['object_id'] for o in papers[0].metadata['discovery_origins']}=={'fixture-team','team-b'}
        assert {o['work_source_url'] for o in papers[0].metadata['discovery_origins']}=={a['source_url'],b['source_url']}
    else:
        assert not second['already_added'] and second['paper_id']!=first['paper_id'] and len(papers)==2
        assert store.get_paper(second['paper_id']).title=='Paper Beta'
        again=add_to_project(db,obj,work_key(b))
        assert again['already_added'] and again['paper_id']==second['paper_id'] and len(store.list_papers())==2


def test_legacy_shared_url_selection_is_ambiguous(tmp_path):
    db=tmp_path/'project.db';KnowledgeStore(db)
    with pytest.raises(ValueError,match='歧义|多篇|重新'):
        add_to_project(db,team([work(),work('Paper Beta')]),'url:'+SHARED)


def test_existing_old_ids_and_baseline_survive(tmp_path,monkeypatch):
    import core.workspace.discovery as module
    a,b=work(),work('Paper Beta')
    db=tmp_path/'project.db';store=KnowledgeStore(db)
    original=Paper(paper_id='old-paper-id',title=a['title'],authors=a['authors'],url=SHARED,
                   metadata={'bibliographic_only':True,'discovery_work_key':'url:'+SHARED,'discovery_origins':[]})
    store.save_paper(original)
    obj=team([a,b]);again=add_to_project(db,obj,work_key(a))
    assert again['paper_id']=='old-paper-id' and again['already_added']
    added=add_to_project(db,obj,work_key(b));assert added['paper_id']!='old-paper-id' and not added['already_added']
    assert len(store.list_papers())==2
    before=[p.paper_id for p in store.list_papers()]
    service=DiscoveryStore(tmp_path/'discovery.sqlite','alice')
    seed=team([a]);seed.update(refresh_key='nisl',revision=0)
    monkeypatch.setattr(service,'seeds',lambda:[deepcopy(seed)])
    with service.connect() as c:
        c.execute('INSERT INTO follows VALUES (?,?,?)',('alice',seed['id'],json.dumps({'since':'legacy','viewed_at':'legacy','seen':['url:'+SHARED]})))
    assert service.detail(seed['id'])['new_works']==[]
    assert [p.paper_id for p in store.list_papers()]==before
    monkeypatch.setattr(module,'refresh_publications',lambda key:[a,b])
    first=service.refresh(seed['id'])
    assert len(first['works'])==2 and [w['title'] for w in first['new_works']]==['Paper Beta']
    repeated=service.refresh(seed['id']);assert len(repeated['works'])==2 and len(repeated['new_works'])==1
    assert not service.mark_seen(seed['id'])['new_works']


def test_explicit_single_work_url_and_conflicting_dois(tmp_path):
    db=tmp_path/'project.db';store=KnowledgeStore(db)
    a=work(url='https://example.org/article/one',source_url_kind='work')
    original=add_to_project(db,team([a]),work_key(a))
    changed=dict(a,title='Corrected Paper Alpha')
    assert add_to_project(db,team([changed]),work_key(changed))['paper_id']==original['paper_id']
    # A single-work URL cannot override two different declared valid DOIs.
    first=work(doi='10.1234/one',url='https://example.org/article/two',source_url_kind='work')
    second=work('Different DOI',doi='10.1234/two',url=first['source_url'],source_url_kind='work')
    p1=add_to_project(db,team([first]),work_key(first))
    p2=add_to_project(db,team([second]),work_key(second))
    assert p1['paper_id']!=p2['paper_id'] and len(store.list_papers())==3


def test_same_doi_new_team_origin_updates_existing_pdf_edge(tmp_path):
    from core.workspace.discovery_links import change_link
    from tests.question_paper_reading_fixture import make_pdf
    db=tmp_path/'project.db';store=KnowledgeStore(db)
    a=work(doi='10.1234/alpha',url='https://example.org/team-a/paper')
    first=add_to_project(db,team([a]),work_key(a))
    pdf_path=tmp_path/'original.pdf';pdf_path.write_bytes(make_pdf(['Controlled original page one.']))
    store.save_paper(Paper(paper_id='pdf-alpha',title='PDF Alpha',pdf_path=str(pdf_path)))
    change_link(db,first['paper_id'],'pdf-alpha',expected_revision=0)
    b=work(doi='10.1234/ALPHA',url='https://example.org/team-b/paper')
    result=add_to_project(db,team([b],'team-b'),work_key(b))
    assert result['already_added'] and result['paper_id']==first['paper_id']
    pdf=store.get_paper('pdf-alpha')
    assert {o['object_id'] for o in pdf.metadata['discovery_origin_edges'][first['paper_id']]}=={'fixture-team','team-b'}
    change_link(db,first['paper_id'],None,expected_revision=1)
    assert store.get_paper('pdf-alpha').metadata['discovery_origins']==[]
    assert {o['object_id'] for o in store.get_paper(first['paper_id']).metadata['discovery_origins']}=={'fixture-team','team-b'}


@pytest.mark.parametrize('mode',['different-doi-shared-page','same-doi-different-pages','no-doi-shared-list'])
def test_http_selects_each_shared_page_work(isolated,mode):
    _,_,a,_,pa,_=isolated;_login(a,'tester-a@example.com',pa)
    pid=a.post('/api/projects',json={'topic':'shared page controlled acceptance','domain':'security'}).json()['project_id']
    if mode=='different-doi-shared-page':wa,wb=work(doi='10.1234/alpha'),work('Paper Beta',doi='10.1234/beta')
    elif mode=='same-doi-different-pages':wa,wb=work(doi='10.1234/alpha',url='https://example.org/team-a/paper'),work(doi='10.1234/ALPHA',url='https://example.org/team-b/paper')
    else:wa,wb=work(),work('Paper Beta')
    ids=[]
    for index,raw in enumerate((wa,wb)):
        response=a.post('/api/discovery/objects',json={'object':{'kind':'team','name':'Controlled team '+str(index),'homepage':'https://example.org/team-'+str(index),'source_kind':'team_homepage','works':[raw]}})
        assert response.status_code==200,response.text
        obj=a.get('/api/discovery/objects/'+response.json()['id']).json()
        candidate=obj['works'][0]
        assert candidate['title']==raw['title']
        result=a.post(f'/api/projects/{pid}/discovery/add',json={'object_id':obj['id'],'work_key':candidate['key']})
        assert result.status_code==200,result.text
        assert result.json()['already_added']==(mode=='same-doi-different-pages' and index==1)
        ids.append(result.json()['paper_id'])
    assert len(set(ids))==(1 if mode=='same-doi-different-pages' else 2)
    papers=a.get(f'/api/projects/{pid}/papers').json()['papers']
    assert {p['title'] for p in papers}==({'Paper Alpha'} if mode=='same-doi-different-pages' else {'Paper Alpha','Paper Beta'})
    if mode=='same-doi-different-pages':assert len(papers[0]['discovery_origins'])==2
