"""Stage 3 fix 4: links OR account-owned local attachments for challenge sources."""
from hashlib import sha256
import pytest
from tests.test_local_account_isolation import isolated, _login


def challenge(**changes):
    return {'kind':'challenge','name':'Attachment-only controlled challenge','homepage':'',
            'source_kind':'original_call','requirements':'Controlled requirement paragraph',
            'edition':'Isolated test 2026','issuer':'Controlled test issuer',**changes}


def login_users(isolated):
    _,_,a,b,pa,pb=isolated
    _login(a,'tester-a@example.com',pa);_login(b,'tester-b@example.com',pb)
    return a,b,pa


def upload(a,name='original.txt',raw=b'Controlled original attachment.'):
    response=a.post('/api/discovery/attachments',files={'file':(name,raw,'text/plain')})
    assert response.status_code==200,response.text
    return response.json()['attachment_id']


@pytest.mark.parametrize('mode',['attachment','link','both','neither'])
def test_challenge_link_or_attachment_contract(isolated,mode):
    a,_,_=login_users(isolated)
    aid=upload(a)
    value=challenge()
    if mode in ('attachment','both'):
        value['attachment_id']=aid
        value['attachment_name']='untrusted-client-name.txt'
    if mode in ('link','both'):value['homepage']='https://example.org/original-call'
    response=a.post('/api/discovery/objects',json={'object':value})
    if mode=='neither':
        assert response.status_code==422,response.text
        assert '链接或本地附件至少提供一项' in response.text
    else:
        assert response.status_code==200,response.text
        result=response.json()
        assert result['verification']=='用户提供，未独立核验'
        if mode in ('attachment','both'):
            assert result['attachment_name']=='original.txt'
            assert a.get('/api/discovery/attachments/'+aid).content==b'Controlled original attachment.'


@pytest.mark.parametrize('kind,source_kind',[('team','team_homepage'),('author','author_homepage')])
def test_team_and_author_still_require_homepage(isolated,kind,source_kind):
    a,_,_=login_users(isolated)
    aid=upload(a)
    response=a.post('/api/discovery/objects',json={'object':challenge(kind=kind,source_kind=source_kind,attachment_id=aid)})
    assert response.status_code==422,response.text


def test_distinct_attachment_challenges_and_account_ownership(isolated):
    a,b,_=login_users(isolated)
    first=upload(a,'first.txt',b'First original text')
    second=upload(a,'second.txt',b'Second original text')
    ids=[]
    for aid in (first,second):
        response=a.post('/api/discovery/objects',json={'object':challenge(attachment_id=aid)})
        assert response.status_code==200,response.text
        ids.append(response.json()['id'])
    assert ids[0]!=ids[1]
    assert b.get('/api/discovery/attachments/'+first).status_code==404
    assert b.post('/api/discovery/objects',json={'object':challenge(attachment_id=first)}).status_code==404
    foreign=b.post('/api/discovery/objects',json={'object':challenge(homepage='https://example.org/own')}).json()
    assert b.put('/api/discovery/objects/'+foreign['id'],json={'object':challenge(attachment_id=first),'revision':foreign['revision']}).status_code==404


def test_attachment_challenge_project_persistence_and_pdf_hash(isolated):
    a,_,pa=login_users(isolated)
    from tests.question_paper_reading_fixture import make_pdf
    raw=make_pdf(['Controlled original challenge, page one.'])
    response=a.post('/api/discovery/attachments',files={'file':('local-original.pdf',raw,'application/pdf')})
    assert response.status_code==200,response.text
    aid=response.json()['attachment_id']
    saved=a.post('/api/discovery/objects',json={'object':challenge(attachment_id=aid)}).json()
    assert saved.get('id'),saved
    pid=a.post('/api/projects',json={'topic':'Controlled attachment challenge','domain':'security'}).json()['project_id']
    assert a.post(f'/api/projects/{pid}/discovery/add',json={'object_id':saved['id']}).status_code==200
    _login(a,'tester-a@example.com',pa)
    material=a.get(f'/api/projects/{pid}/discovery/materials').json()['requirements'][0]
    assert material['attachment_name']=='local-original.pdf'
    assert material['attachment_id']==aid and not material['origin']['url']
    assert sha256(a.get('/api/discovery/attachments/'+aid).content).hexdigest()==sha256(raw).hexdigest()
    # Existing historical challenge keeps its original deadline explanation.
    assert a.post(f'/api/projects/{pid}/discovery/add',json={'object_id':'challenge-2024-24'}).status_code==200
    historical=a.get(f'/api/projects/{pid}/discovery/materials').json()['requirements'][1]
    assert '8月1日前' in historical['deadline_note'] and '7月31日前' in historical['deadline_note']
