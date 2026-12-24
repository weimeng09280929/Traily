"""Actual conversation input/output and saved citation bindings, fixed provider only."""
from pathlib import Path
import pytest
from core.knowledge.schema import Paper
from core.workspace.schema import GuideDraft
from tests.research_partner_fixture import sample,create,send
from tests.question_paper_reading_fixture import upload_pdf

@pytest.fixture
def project(tmp_path):
    with sample(tmp_path) as s:
        uploaded=upload_pdf(s).json();s['pdf']=uploaded['paper_id']
        s['store'].save_paper(Paper(paper_id='clue',title='Clue without full text',metadata={'bibliographic_only':True}))
        def fixed(ctx,text):
            citations=[]
            for p in ctx['papers']:
                if p['excerpts']:
                    e=p['excerpts'][0];citations.append({'paper_id':p['paper_id'],'part':'excerpt','excerpt_id':e['excerpt_id'],'quote':e['text'][:240]})
            return GuideDraft(reply='受控回答：以下仅检查实际提供材料及引文，不代表模型理解能力。',reading_citations=citations)
        s['control']['result']=fixed
        yield s


def test_auto_mixed_reads_body_and_reports_skipped(project):
    s=project;cid=create(s)
    r=send(s,cid,'梳理项目中已有原文的论文方法',rid='mixed')
    assert r.status_code==200,r.text
    ctx=s['calls'][-1]['context'];assert [p['paper_id'] for p in ctx['papers']]==[s['pdf']]
    assert any(p['paper_id']=='clue' for p in ctx['reading_selection']['skipped_materials'])
    message=r.json()['messages'][-1]
    assert 'Clue without full text' in message['reading_materials'][0]['selection_note']
    assert {c['paper_id'] for c in message['reading_citations']}=={s['pdf']}

@pytest.mark.parametrize('selected',[['clue'],['clue','PDF']])
def test_linked_clue_resolves_pdf_once(project,selected):
    s=project;clue=s['store'].get_paper('clue');clue.metadata['discovery_pdf_id']=s['pdf'];s['store'].save_paper(clue)
    cid=create(s);selected=[s['pdf'] if p=='PDF' else p for p in selected]
    r=send(s,cid,'解释所选论文的方法',rid='linked',selected_paper_ids=selected)
    assert r.status_code==200,r.text
    assert [p['paper_id'] for p in s['calls'][-1]['context']['papers']]==[s['pdf']]
    assert {c['paper_id'] for c in r.json()['messages'][-1]['reading_citations']}=={s['pdf']}
    assert s['calls'][-1]['context']['papers'][0]['excerpts']

@pytest.mark.parametrize('linked',[None,'foreign-or-stale'])
def test_explicit_unavailable_clue_stops_before_model(project,linked):
    s=project
    if linked:
        p=s['store'].get_paper('clue');p.metadata['discovery_pdf_id']=linked;s['store'].save_paper(p)
    r=send(s,create(s),'只看这篇论文的方法',selected_paper_ids=['clue'])
    assert '仅书目线索' in r.text and not s['calls']


def test_all_bibliography_stops_with_clear_result(project):
    s=project;p=s['store'].get_paper(s['pdf']);p.metadata['bibliographic_only']=True;s['store'].save_paper(p)
    r=send(s,create(s),'梳理项目中已有原文的论文方法')
    assert not s['calls'] and '原文' in r.text


def test_abstract_does_not_count_as_full_text(project):
    s=project;p=s['store'].get_paper(s['pdf']);p.metadata['bibliographic_only']=True;s['store'].save_paper(p)
    # Fixture already contains an abstract-only paper and a title-only paper.
    r=send(s,create(s),'梳理项目中已有原文的论文方法')
    assert not s['calls']
