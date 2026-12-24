"""Source-backed discovery, account-scoped follows and links into existing projects."""
from contextlib import closing
from datetime import datetime,timezone
from hashlib import sha256
import ipaddress,json,re,sqlite3,unicodedata
from pathlib import Path
from urllib.parse import urlsplit,urlunsplit
from pydantic import BaseModel,ConfigDict,Field,field_validator,model_validator
from typing import Literal
from core.knowledge import KnowledgeStore
from core.knowledge.schema import Paper
from core.workspace.conversation_lock import hold
from core.tools.discovery_sources import refresh_publications

SEEDS=Path(__file__).resolve().parents[2]/'content/discovery/security.json'
def now():return datetime.now(timezone.utc).isoformat()
def public_url(value):
    p=urlsplit(value.strip())
    if p.scheme not in ('http','https') or not p.hostname or p.username or p.password or p.port not in (None,80,443):raise ValueError('只允许无凭据的公开 HTTP(S) 链接')
    host=p.hostname.lower()
    if host=='localhost' or host.endswith(('.localhost','.local')) or any(c.isspace() for c in value):raise ValueError('不能录入本地或内网地址')
    try:
        if not ipaddress.ip_address(host).is_global:raise ValueError('不能录入内网地址')
    except ValueError as e:
        if ':' in host or re.fullmatch(r'[\d.]+',host):raise ValueError('不能录入内网地址') from e
    netloc=('['+host+']' if ':' in host else host)
    if p.port and (p.scheme,p.port) not in (('http',80),('https',443)):netloc+=':'+str(p.port)
    return urlunsplit((p.scheme,netloc,p.path or '/',p.query,''))

def _work_doi(value):
    from core.workspace.paper_identity import normalize_doi
    value=normalize_doi(value or '')
    return value if re.fullmatch(r'10\.\d{4,9}/[^\s]+',value) else ''

def _title_key(value):
    return ''.join(c for c in unicodedata.normalize('NFKC',value).casefold() if c.isalnum())

def _description_key(work):
    return (_title_key(work.get('title') or ''),tuple(_title_key(a) for a in work.get('authors',[])))

def _legacy_url_key(work):
    return 'url:'+public_url(work['source_url'])

def work_key(work):
    """DOI identifies a work; an unclassified provenance URL does not.

    Explicit single-work links retain a URL identity. List/unknown URLs also
    require the title and author identity, so two entries on one list survive.
    """
    doi=_work_doi(work.get('doi'))
    if doi:return 'doi:'+doi
    url=public_url(work['source_url'])
    if work.get('source_url_kind')=='work':return 'url:'+url
    description=_description_key(work)
    if not description[0]:raise ValueError('缺少可区分作品的题名，请重新核对')
    digest=sha256(json.dumps(description,ensure_ascii=False).encode()).hexdigest()[:24]
    return 'source:'+url+'#work:'+digest

def _seen_keys(obj,state):
    """Expand old broad URL baselines against the pre-refresh snapshot only."""
    seen=set(state.get('seen',[]));result={k for k in seen if not k.startswith('url:')}
    for w in obj.get('works',[]):
        if _legacy_url_key(w) in seen:result.add(work_key(w))
    return result

def _select_work(works,key):
    candidates=[w for w in works if work_key(w)==key]
    if not candidates and isinstance(key,str) and key.startswith('url:'):
        candidates=[w for w in works if _legacy_url_key(w)==key]
    identities={(work_key(w),_description_key(w)) for w in candidates}
    if len(identities)>1:raise ValueError('旧来源链接对应多篇作品，存在歧义；请重新打开并选择具体题名')
    if not candidates:raise ValueError('作品已变化，请重新打开')
    return candidates[0]

class Work(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    title:str=Field(min_length=1,max_length=1000)
    authors:list[str]=Field(min_length=1,max_length=200)
    year:int|None=Field(default=None,ge=1900,le=2200)
    venue:str=Field(default='',max_length=1000)
    venue_as_listed:str=Field(default='',max_length=1000)
    work_type:str=Field(default='article',max_length=100)
    doi:str=Field(default='',max_length=300)
    source_url:str
    source_url_kind:Literal['unknown','work','list']='unknown'
    provider:str=Field(default='用户提供',max_length=100)
    relation_url:str
    relation_excerpt:str=Field(min_length=1,max_length=3000)
    @field_validator('doi')
    @classmethod
    def normalized_doi(cls,value):
        from core.workspace.paper_identity import normalize_doi
        value=normalize_doi(value)
        if value and not re.fullmatch(r'10\.\d{4,9}/[^\s]+',value):raise ValueError('DOI格式无效')
        return value
    _urls=field_validator('source_url','relation_url')(public_url)

class ObjectInput(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    kind:Literal['team','author','challenge']
    name:str=Field(min_length=1,max_length=300)
    homepage:str=''
    institution:str=Field(default='',max_length=500)
    relation:str=Field(default='用户补充的信息安全线索，尚未独立核验。',max_length=1000)
    topics:list[str]=Field(default_factory=list,max_length=20)
    members:list[str]=Field(default_factory=list,max_length=100)
    evidence_excerpt:str=Field(default='',max_length=5000)
    source_kind:Literal['team_homepage','author_homepage','original_call','submission','award_news']
    works:list[Work]=Field(default_factory=list,max_length=200)
    edition:str=Field(default='',max_length=300)
    issuer:str=Field(default='',max_length=500)
    requirements:str=Field(default='',max_length=10000)
    deliverables:str=Field(default='',max_length=10000)
    deadline:str=Field(default='',max_length=100)
    attachment_id:str|None=None
    attachment_name:str=Field(default='',max_length=300)
    @field_validator('homepage')
    @classmethod
    def optional_homepage(cls,value):
        return public_url(value) if value else ''
    @model_validator(mode='after')
    def source_required(self):
        if self.kind=='challenge':
            if not self.homepage and not self.attachment_id:
                raise ValueError('榜题链接或本地附件至少提供一项，请填写公告链接或上传原始附件')
        elif not self.homepage:
            raise ValueError('学者和团队仍需提供公开主页链接')
        return self

class DiscoveryStore:
    def __init__(self,path,user):self.path=Path(path);self.user=user
    def connect(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        c=sqlite3.connect(self.path,timeout=10);c.row_factory=sqlite3.Row
        c.execute('CREATE TABLE IF NOT EXISTS objects (owner TEXT,id TEXT,value TEXT,PRIMARY KEY(owner,id))')
        c.execute('CREATE TABLE IF NOT EXISTS follows (owner TEXT,id TEXT,value TEXT,PRIMARY KEY(owner,id))')
        return c
    def seeds(self):return json.loads(SEEDS.read_text(encoding='utf8'))
    def objects(self):
        data={o['id']:o for o in self.seeds()}
        if self.path.is_file():
            with closing(self.connect()) as c:
                for r in c.execute('SELECT id,value FROM objects WHERE owner=?',(self.user,)):data[r['id']]=json.loads(r['value'])
        return list(data.values())
    def get(self,oid):
        obj=next((o for o in self.objects() if o['id']==oid),None)
        if not obj:raise KeyError('对象不存在')
        return obj
    def follow_state(self,oid):
        if not self.path.is_file():return None
        with closing(self.connect()) as c:
            row=c.execute('SELECT value FROM follows WHERE owner=? AND id=?',(self.user,oid)).fetchone()
            return json.loads(row[0]) if row else None
    def detail(self,oid):
        obj=dict(self.get(oid));follow=self.follow_state(oid);obj['follow']=follow
        seen=_seen_keys(obj,follow) if follow else set()
        obj['new_works']=[w for w in obj.get('works',[]) if follow and work_key(w) not in seen]
        if obj['kind']=='challenge':
            obj['event_status']='已结束（历史届次）' if obj.get('deadline') and re.fullmatch(r'\d{4}-\d{2}-\d{2}',obj['deadline']) and obj['deadline']<now()[:10] else '状态未核实'
        return obj
    def save_custom(self,payload,oid=None,revision=None):
        value=ObjectInput.model_validate(payload).model_dump(mode='json')
        for w in value['works']:w['provider']='用户提供（未独立核验）'
        if oid and not oid.startswith('user_'):raise ValueError('初始来源快照不能手工覆盖；请另存用户对象')
        source_identity=value['homepage'] or 'attachment:'+value['attachment_id']
        oid=oid or 'user_'+sha256((value['kind']+'|'+source_identity+'|'+value['name']).encode()).hexdigest()[:24]
        with closing(self.connect()) as c,c:
            c.execute('BEGIN IMMEDIATE')
            prior=c.execute('SELECT value FROM objects WHERE owner=? AND id=?',(self.user,oid)).fetchone()
            prior=json.loads(prior[0]) if prior else {}
            if prior and revision!=prior.get('revision',0):raise ValueError('对象已变化，请重新打开；未覆盖现有记录')
            sources=[]
            if value['homepage']:
                sources.append({'url':value['homepage'],'excerpt':value['evidence_excerpt'],'location':'用户录入'})
            if value['attachment_id']:
                sources.append({'url':'/api/discovery/attachments/'+value['attachment_id'],
                                'excerpt':value['evidence_excerpt'],
                                'location':'用户上传附件：'+(value['attachment_name'] or '旧附件（原名未保存）')})
            value.update(id=oid,verification='用户提供，未独立核验',verified_at=None,updated_at=now(),revision=prior.get('revision',0)+1,sources=sources)
            c.execute('INSERT OR REPLACE INTO objects VALUES (?,?,?)',(self.user,oid,json.dumps(value,ensure_ascii=False)))
        return self.detail(oid)
    def follow(self,oid,active):
        obj=self.get(oid)
        if obj['kind']=='challenge':raise ValueError('关注仅适用于团队或学者')
        with closing(self.connect()) as c,c:
            if not active:c.execute('DELETE FROM follows WHERE owner=? AND id=?',(self.user,oid))
            elif not c.execute('SELECT 1 FROM follows WHERE owner=? AND id=?',(self.user,oid)).fetchone():
                value={'since':now(),'viewed_at':now(),'seen':sorted({work_key(w) for w in obj.get('works',[])})}
                c.execute('INSERT INTO follows VALUES (?,?,?)',(self.user,oid,json.dumps(value)))
        return self.detail(oid)
    def mark_seen(self,oid):
        obj=self.get(oid)
        with closing(self.connect()) as c,c:
            old=c.execute('SELECT value FROM follows WHERE owner=? AND id=?',(self.user,oid)).fetchone()
            if old:
                state=json.loads(old[0]);state.update(viewed_at=now(),seen=sorted(_seen_keys(obj,state)|{work_key(w) for w in obj.get('works',[])}))
                c.execute('UPDATE follows SET value=? WHERE owner=? AND id=?',(json.dumps(state),self.user,oid))
        return self.detail(oid)
    def refresh(self,oid):
        # Serialize refreshes; late results never overwrite a later manual revision.
        with hold(self.path,sha256((self.user+oid).encode()).hexdigest()) as acquired:
            if not acquired:raise ValueError('该来源正在刷新，请稍后查看')
            obj=dict(self.get(oid));revision=obj.get('revision',0);previous=dict(obj)
            try:
                if not obj.get('refresh_key'):raise ValueError('此来源仅支持手动补录或本地快照，未访问该网址')
                works=refresh_publications(obj['refresh_key'])
                if obj['kind']=='author':works=[w for w in works if any(a.casefold() in {n.casefold() for n in obj.get('author_names',[obj['name']])} for a in w['authors'])]
                if not works:raise ValueError('未找到可确认的作者作品，保留原快照')
                # A partial remote page is not evidence that older works disappeared.
                merged={work_key(w):w for w in obj.get('works',[])}
                for raw in works:
                    w=Work.model_validate(raw).model_dump();merged[work_key(w)]=w
                obj.update(works=list(merged.values()),last_success_at=now(),last_error=None,verification='官网作品页已核验；成员/方向仍以各自来源快照为准')
            except Exception as exc:
                obj['last_error']=str(exc) if isinstance(exc,ValueError) else '来源暂时不可用，保留上次成功结果'
            obj['last_attempt_at']=now();obj['revision']=revision+1
            with closing(self.connect()) as c,c:
                c.execute('BEGIN IMMEDIATE')
                old=c.execute('SELECT value FROM objects WHERE owner=? AND id=?',(self.user,oid)).fetchone()
                if old and json.loads(old[0]).get('revision',0)!=revision:raise ValueError('记录已更新，迟到响应未覆盖')
                follow=c.execute('SELECT value FROM follows WHERE owner=? AND id=?',(self.user,oid)).fetchone()
                if follow:
                    state=json.loads(follow[0]);state['seen']=sorted(_seen_keys(previous,state))
                    c.execute('UPDATE follows SET value=? WHERE owner=? AND id=?',(json.dumps(state),self.user,oid))
                c.execute('INSERT OR REPLACE INTO objects VALUES (?,?,?)',(self.user,oid,json.dumps(obj,ensure_ascii=False)))
            return self.detail(oid)

def _matching_paper(papers,work,identities=None):
    """Never let a shared URL or a stale key overrule conflicting DOIs."""
    doi=_work_doi(work.get('doi'));key=work_key(work)
    url=public_url(work['source_url']);description=_description_key(work)
    matching=[]
    for paper in papers:
        adopted = (identities or {}).get(paper.paper_id, {})
        # A confirmed formal version can be attached to an uploaded original
        # whose own metadata has no DOI. Files are never relabelled in place.
        association = _work_doi(adopted.get('doi'))
        if doi and association == doi:
            matching.append(paper)
            continue
        if (not doi and not association and adopted.get('source_url') == url
                and work.get('source_url_kind') == 'work'):
            matching.append(paper)
            continue
        paper_doi=_work_doi(paper.doi)
        if not paper_doi:
            # Relationship edges describe why a clue uses this PDF, not the
            # PDF's independent bibliographic identity (the link may be wrong).
            origins = paper.metadata.get('discovery_direct_origins', []) if paper.metadata.get('discovery_origin_tracking') == 1 else paper.metadata.get('discovery_origins', [])
            if paper.metadata.get('discovery_origin_tracking') != 1 and any(
                    p.metadata.get('bibliographic_only') and p.metadata.get('discovery_pdf_id') == paper.paper_id for p in papers):
                origins = []  # Legacy copied sources have no reliable owner.
            recorded={_work_doi(o.get('work_doi')) for o in origins if not o.get('legacy_unattributed')}-{''}
            legacy=paper.metadata.get('discovery_work_key','')
            if legacy.startswith('doi:'):recorded.add(_work_doi(legacy[4:]))
            recorded.discard('')
        else:recorded={paper_doi}
        if doi and recorded:
            if recorded=={doi}:matching.append(paper)
            continue
        try:
            paper_url=public_url(paper.url) if paper.url and paper.url.startswith(('https://','http://')) else None
        except ValueError:
            paper_url=None  # Unrelated legacy URLs must not block a valid import.
        same_description=description==_description_key({'title':paper.title,'authors':paper.authors})
        # A composite key is safe across the same described work. Old URL-only
        # metadata must still be checked against the selected title/authors.
        same_key=paper.metadata.get('discovery_work_key')==key
        if same_key and (not key.startswith('url:') or work.get('source_url_kind')=='work' or same_description):
            matching.append(paper)
        elif paper_url==url and (work.get('source_url_kind')=='work' or same_description):
            matching.append(paper)
    linked = {p.metadata.get('discovery_pdf_id') for p in matching if p.metadata.get('bibliographic_only')}
    matching = [p for p in matching if p.paper_id not in linked]
    if len(matching)>1:raise ValueError('项目中有多条可能相同的论文，存在歧义；请核对已有材料，不自动合并')
    return matching[0] if matching else None

def project_library(conn):
    """Resolve the same identities for previews, single imports and batch saves."""
    papers = {row["paper_id"]: Paper.model_validate_json(row["content"])
              for row in conn.execute("SELECT paper_id,content FROM papers")}
    adopted = {}
    for row in conn.execute("""SELECT substr(key,16) AS paper_id, json_extract(value,'$.adopted') AS record
            FROM kv_store WHERE key LIKE 'paper-identity:%' AND json_valid(value)
            AND json_extract(value,'$.status') IN ('confirmed','corrected','matched','querying')"""):
        if row["record"] and row["paper_id"] in papers:
            adopted[row["paper_id"]] = json.loads(row["record"])
    return papers, adopted


def discovery_paper_id(work):
    return 'discovery_' + sha256(work_key(work).encode()).hexdigest()[:24]


def attach_source(conn, library, obj, key=None):
    """Called under discovery-add + BEGIN IMMEDIATE, even for a mixed selection."""
    from core.workspace.discovery_links import add_independent_origin, sync_origin
    from core.workspace.paper_identity import initial_discovery_identity

    papers, adopted = library
    origin = {k: obj[k] for k in ('name', 'kind', 'verification')}
    origin.update(object_id=obj['id'], url=obj['homepage'], added_at=now())
    if obj['kind'] == 'challenge':
        if obj['source_kind'] != 'original_call':
            raise ValueError('只有原始榜题依据可以作为需求；参赛作品和获奖新闻不能替代原榜题')
        row = conn.execute("SELECT value FROM kv_store WHERE key='discovery.requirements'").fetchone()
        materials = json.loads(row[0]) if row else []
        if any(m['origin']['object_id'] == obj['id'] for m in materials):
            return {'already_added': True, 'kind': 'requirement'}
        evidence = ('organizers', 'published_at', 'topic_number', 'attachment_url',
                    'registration_evidence', 'finished_notice', 'verified_at', 'verification', 'static_snapshot',
                    'registration_label', 'last_success_at')
        fields = ('name', 'edition', 'issuer', 'requirements', 'deliverables', 'deadline', 'event_status',
                  'sources', 'attachment_id', 'attachment_name', 'bundled_attachment', 'deadline_note')
        materials.append({k: obj.get(k) for k in fields} | {k: obj[k] for k in evidence if k in obj} | {'origin': origin})
        conn.execute("INSERT OR REPLACE INTO kv_store(key,value,updated_at) VALUES ('discovery.requirements',?,?)",
                     (json.dumps(materials, ensure_ascii=False), now()))
        return {'already_added': False, 'kind': 'requirement'}

    work = _select_work(obj.get('works', []), key)
    origin.update(work_source_url=public_url(work['source_url']), work_doi=_work_doi(work.get('doi')),
                  relation_url=work.get('relation_url'), relation_excerpt=work.get('relation_excerpt'))
    existing = _matching_paper(list(papers.values()), work, adopted)
    if existing:
        add_independent_origin(existing, origin)
        sync_origin(conn, papers, existing)
        return {'already_added': True, 'paper_id': existing.paper_id, 'kind': 'paper'}
    paper_id = discovery_paper_id(work)
    if paper_id in papers:
        raise ValueError("书目记录与当前身份冲突，请核对后再保存")
    paper = Paper(paper_id=paper_id, title=work['title'], authors=work['authors'], year=work.get('year'),
                  venue=work.get('venue'), doi=work.get('doi') or None, url=work['source_url'],
                  source_stage='discovery', metadata={'discovery_work_key': work_key(work),
                  'discovery_origins': [origin], 'reading_scope': '仅书目线索，尚无原文；请先导入并关联 PDF。',
                  'bibliographic_only': True})
    conn.execute('INSERT INTO papers VALUES (?,?,?)', (paper.paper_id, paper.model_dump_json(), paper.created_at.isoformat()))
    papers[paper_id] = paper
    identity = initial_discovery_identity(work, obj.get('last_success_at') or obj.get('verified_at'))
    # A student may already have checked this work without adding a library row.
    conn.execute('INSERT OR IGNORE INTO kv_store(key,value,updated_at) VALUES (?,?,?)',
                 ('paper-identity:' + paper_id, json.dumps(identity, ensure_ascii=False), now()))
    return {'already_added': False, 'paper_id': paper_id, 'kind': 'paper'}


def add_to_project(db, obj, key=None):
    """Only metadata enters the existing library; never manufacture full text."""
    db = Path(db)
    with hold(db, 'discovery-add') as acquired:
        if not acquired:
            raise ValueError('正在添加，请稍后重试')
        with KnowledgeStore(db)._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            return attach_source(conn, project_library(conn), obj, key)
