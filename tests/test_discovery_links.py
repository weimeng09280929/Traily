"""PDF association boundary regressions; all data/providers are isolated."""
from copy import deepcopy
from pathlib import Path
import json
import pytest
from core.knowledge import KnowledgeStore
from core.knowledge.schema import Paper
from tests.test_local_account_isolation import isolated,_login
from tests.question_paper_reading_fixture import make_pdf


def setup_project(isolated,monkeypatch):
    _,_,a,b,pa,pb=isolated
    _login(a,'tester-a@example.com',pa);_login(b,'tester-b@example.com',pb)
    pid=a.post('/api/projects',json={'topic':'PDF correction isolated','domain':'security'}).json()['project_id']
    import core.tools
    monkeypatch.setattr(core.tools,'mineru_is_available',lambda:False)
    ids=[]
    for name in ('PDF A','PDF B'):
        raw=make_pdf([name+' methods source text.'])
        r=a.post(f'/api/projects/{pid}/upload-paper',files={'file':(name+'.pdf',raw,'application/pdf')},data={'title':name})
        assert r.status_code==200,r.text
        ids.append(r.json()['paper_id'])
    from web import api
    store=KnowledgeStore(api._CONFIG.paths.project_db(pid))
    origin={'object_id':'team-one','name':'Team One','kind':'team','url':'https://example.org/team','verification':'Controlled test'}
    store.save_paper(Paper(paper_id='clue',title='Clue one',metadata={'bibliographic_only':True,'discovery_origins':[origin]}))
    return a,b,pid,store,ids,origin


def test_api_can_replace_mistaken_pdf(isolated,monkeypatch):
    a,_,pid,store,ids,_=setup_project(isolated,monkeypatch)
    route=f'/api/projects/{pid}/discovery/link-pdf'
    assert a.post(route,json={'clue_id':'clue','pdf_id':ids[0]}).status_code==200
    changed=a.post(route,json={'clue_id':'clue','pdf_id':ids[1],'expected_revision':1})
    assert changed.status_code==200,changed.text
    assert store.get_paper('clue').metadata['discovery_pdf_id']==ids[1]


def test_api_can_unlink_pdf(isolated,monkeypatch):
    a,_,pid,store,ids,_=setup_project(isolated,monkeypatch)
    route=f'/api/projects/{pid}/discovery/link-pdf'
    assert a.post(route,json={'clue_id':'clue','pdf_id':ids[0]}).status_code==200
    changed=a.post(route,json={'clue_id':'clue','pdf_id':None,'expected_revision':1})
    assert changed.status_code==200,changed.text
    assert not store.get_paper('clue').metadata.get('discovery_pdf_id')

@pytest.fixture
def linked_store(tmp_path):
    from core.knowledge.schema import PaperChunk
    store=KnowledgeStore(tmp_path/'knowledge.db')
    origins={key:{'object_id':key,'name':key,'url':'https://example.org/'+key,'verification':'controlled'} for key in ('own','shared','other')}
    for name in ('A','B'):
        path=tmp_path/(name+'.pdf');path.write_bytes(make_pdf([name+' original page text.']))
        store.save_paper(Paper(paper_id=name,title='PDF '+name,pdf_path=str(path),metadata={'discovery_origins':[deepcopy(origins['own'])] if name=='A' else []}))
        store.save_paper_chunks([PaperChunk(chunk_id=name+'-page1',paper_id=name,chunk_index=0,page=1,text=name+' original page text.')])
    for name,key in (('c1','shared'),('c2','other')):
        store.save_paper(Paper(paper_id=name,title='Clue '+name,metadata={'bibliographic_only':True,'discovery_origins':[deepcopy(origins[key])]}))
    store.save_kv('reading.snapshot',{'paper_id':'A','page':1,'quote':'A original page text.'})
    return store,origins


def test_shared_pdf_edges_and_independent_sources_survive_rebind(linked_store):
    from core.workspace.discovery_links import change_link
    store,origins=linked_store;db=store._db_path
    before_files={p.paper_id:Path(p.pdf_path).read_bytes() for p in store.list_papers() if p.pdf_path}
    before_chunks={p.paper_id:[c.model_dump(mode='json') for c in store.get_paper_chunks(p.paper_id)] for p in store.list_papers()}
    snapshot=store.get_kv('reading.snapshot')
    change_link(db,'c1','A',0);change_link(db,'c2','A',0)
    change_link(db,'c1','B',1)
    a=store.get_paper('A');b=store.get_paper('B')
    assert set(a.metadata['discovery_origin_edges'])=={'c2'}
    assert {o['object_id'] for o in a.metadata['discovery_origins']}=={'own','other'}
    assert set(b.metadata['discovery_origin_edges'])=={'c1'}
    assert {o['object_id'] for o in b.metadata['discovery_origins']}=={'shared'}
    change_link(db,'c1',None,2)
    assert store.get_paper('B').metadata['discovery_origins']==[]
    assert store.get_paper('c2').metadata['discovery_pdf_id']=='A'
    assert store.get_kv('reading.snapshot')==snapshot
    for pid,raw in before_files.items():assert Path(store.get_paper(pid).pdf_path).read_bytes()==raw
    for pid,chunks in before_chunks.items():assert [c.model_dump(mode='json') for c in store.get_paper_chunks(pid)]==chunks


def test_same_source_explicit_independent_evidence_is_not_removed(linked_store):
    from core.workspace.discovery_links import change_link,add_independent_origin
    store,origins=linked_store;db=store._db_path
    change_link(db,'c1','B',0)
    pdf=store.get_paper('B');add_independent_origin(pdf,origins['shared']);store.save_paper(pdf)
    change_link(db,'c1',None,1)
    remaining=store.get_paper('B').metadata['discovery_origins']
    assert len(remaining)==1 and remaining[0]['object_id']=='shared' and remaining[0]['origin_scope']=='independent'


def test_duplicate_and_stale_operations_are_safe(linked_store):
    from core.workspace.discovery_links import change_link,LinkError,read_link
    store,_=linked_store;db=store._db_path
    change_link(db,'c1','A',0)
    change_link(db,'c1','B',1)
    duplicate=change_link(db,'c1','B',1)
    assert duplicate['already_applied'] and duplicate['revision']==2
    with pytest.raises(LinkError,match='迟到操作'):change_link(db,'c1',None,1)
    assert read_link(db,'c1')['pdf_id']=='B'
    change_link(db,'c1',None,2)
    assert change_link(db,'c1',None,2)['already_applied']


def test_transaction_rolls_back_both_sides_on_failure(linked_store,monkeypatch):
    import core.workspace.discovery_links as module
    store,_=linked_store;db=store._db_path
    module.change_link(db,'c1','A',0)
    before={p.paper_id:p.model_dump(mode='json') for p in store.list_papers()}
    original=module._write_paper;calls=[]
    def fail_second(conn,paper):
        calls.append(paper.paper_id)
        if len(calls)==2:raise RuntimeError('controlled transaction failure')
        original(conn,paper)
    monkeypatch.setattr(module,'_write_paper',fail_second)
    with pytest.raises(RuntimeError):module.change_link(db,'c1','B',1)
    assert len(calls)==2
    assert {p.paper_id:p.model_dump(mode='json') for p in store.list_papers()}==before


def test_legacy_link_read_is_non_mutating_and_ambiguous_sources_preserved(linked_store):
    from core.workspace.discovery_links import change_link,read_link
    store,origins=linked_store;db=store._db_path
    pdf=store.get_paper('A');pdf.metadata['discovery_origins'] += [deepcopy(origins['shared']),deepcopy(origins['other'])];store.save_paper(pdf)
    for pid in ('c1','c2'):
        clue=store.get_paper(pid);clue.metadata['discovery_pdf_id']='A';store.save_paper(clue)
    before={p.paper_id:p.model_dump(mode='json') for p in store.list_papers()}
    assert read_link(db,'c1')['revision']==0
    assert {p.paper_id:p.model_dump(mode='json') for p in store.list_papers()}==before
    result=change_link(db,'c1','B',0)
    assert result['warnings']
    old=store.get_paper('A').metadata
    assert set(old['discovery_origin_edges'])=={'c2'}
    assert {o['object_id'] for o in old['discovery_origins']}=={'own','shared','other'}
    ambiguous=next(o for o in old['discovery_origins'] if o['object_id']=='shared')
    assert ambiguous['legacy_unattributed'] and '历史待核对' in ambiguous['association_note']
    assert store.get_paper('c2').metadata['discovery_pdf_id']=='A'


def test_missing_or_out_of_project_pdf_cannot_change_link(linked_store,tmp_path):
    from core.workspace.discovery_links import change_link,LinkError
    store,_=linked_store;db=store._db_path
    Path(store.get_paper('B').pdf_path).unlink()
    with pytest.raises(LinkError) as error:change_link(db,'c1','B',0)
    assert error.value.status==422 and not store.get_paper('c1').metadata.get('discovery_pdf_id')
    with pytest.raises(LinkError) as error:change_link(db,'c1','foreign',0)
    assert error.value.status==422


def test_shared_same_origin_keeps_other_clue_edge(linked_store):
    from core.workspace.discovery_links import change_link
    store,origins=linked_store;db=store._db_path
    clue=store.get_paper('c2');clue.metadata['discovery_origins']=[deepcopy(origins['shared'])];store.save_paper(clue)
    change_link(db,'c1','B',0);change_link(db,'c2','B',0)
    change_link(db,'c1',None,1)
    row=store.get_paper('B').metadata['discovery_origins'][0]
    assert row['object_id']=='shared' and row['linked_clue_ids']==['c2']
