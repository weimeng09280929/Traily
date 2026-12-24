"""Revision-protected PDF links with source ownership per clue edge.

Only future selection changes. Files, chunks and saved reading snapshots are never
rewritten here. Unattributable legacy source copies are retained and labelled.
"""
from copy import deepcopy
from pathlib import Path
import json

from core.knowledge import KnowledgeStore
from core.knowledge.schema import Paper
from core.workspace.conversation_lock import hold


class LinkError(ValueError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def _origin_key(origin):
    # Preserve different source records, while ignoring refresh/aggregation fields.
    fields = ('object_id', 'url', 'work_source_url', 'relation_url', 'relation_excerpt')
    return json.dumps([origin.get(k) for k in fields], ensure_ascii=False, sort_keys=True)


def _merge_sources(metadata):
    effective = {}
    for origin in metadata.get('discovery_direct_origins', []):
        row = deepcopy(origin)
        row.pop('linked_clue_ids', None)
        row['origin_scope'] = ('legacy_unattributed' if row.get('legacy_unattributed') else 'independent')
        effective[_origin_key(row)] = row
    for clue_id, origins in metadata.get('discovery_origin_edges', {}).items():
        for origin in origins:
            key = _origin_key(origin)
            if key not in effective:
                effective[key] = deepcopy(origin)
                effective[key]['origin_scope'] = 'linked_clue'
                effective[key].pop('linked_clue_ids', None)
            row = effective[key]
            row['linked_clue_ids'] = sorted(set(row.get('linked_clue_ids', [])) | {clue_id})
    metadata['discovery_origins'] = list(effective.values())


def add_independent_origin(paper, origin):
    """For explicit discovery imports, including already-linked PDFs. No DB I/O."""
    metadata = paper.metadata
    field = 'discovery_direct_origins' if metadata.get('discovery_origin_tracking') == 1 else 'discovery_origins'
    origins = metadata.setdefault(field, [])
    key = _origin_key(origin)
    prior = next((o for o in origins if _origin_key(o) == key), None)
    if prior is None:
        origins.append(deepcopy(origin))
    elif prior.get('legacy_unattributed'):
        # An explicit new import supplies an independent source for the old copy.
        prior.pop('legacy_unattributed', None)
        prior.pop('association_note', None)
        prior.pop('origin_scope', None)
    if field == 'discovery_direct_origins':
        _merge_sources(metadata)


def _track_sources(pdf, papers):
    metadata = pdf.metadata
    legacy = False
    if metadata.get('discovery_origin_tracking') != 1:
        edges = {p.paper_id: deepcopy(p.metadata.get('discovery_origins', []))
                 for p in papers.values()
                 if p.metadata.get('bibliographic_only')
                 and p.metadata.get('discovery_pdf_id') == pdf.paper_id}
        possible_copies = {_origin_key(o) for origins in edges.values() for o in origins}
        direct = deepcopy(metadata.get('discovery_origins', []))
        for origin in direct:
            if _origin_key(origin) in possible_copies:
                # Old code copied origins without recording their owner. The same
                # source may also have been independent; never guess and delete it.
                origin['legacy_unattributed'] = True
                origin['association_note'] = '旧版未记录来源归属，保留为历史待核对依据；不代表当前原文关联。'
                legacy = True
        metadata.update(discovery_origin_tracking=1,
                        discovery_direct_origins=direct,
                        discovery_origin_edges=edges)
    else:
        # Preserve independent additions made by older compatible writers.
        known = {_origin_key(o) for o in metadata.get('discovery_direct_origins', [])}
        known.update(_origin_key(o) for origins in metadata.get('discovery_origin_edges', {}).values() for o in origins)
        for origin in metadata.get('discovery_origins', []):
            if _origin_key(origin) not in known:
                metadata.setdefault('discovery_direct_origins', []).append(deepcopy(origin))
                known.add(_origin_key(origin))
    return legacy


def _pdf_exists(db, paper):
    if not paper or not paper.pdf_path:
        return False
    path = Path(paper.pdf_path)
    return (path.resolve().is_relative_to(Path(db).resolve().parent)
            and path.suffix.lower() == '.pdf' and path.is_file())


def _state(db, clue, papers):
    pdf_id = clue.metadata.get('discovery_pdf_id')
    pdf = papers.get(pdf_id)
    return {'clue_id': clue.paper_id, 'clue_title': clue.title,
            'pdf_id': pdf_id, 'pdf_title': pdf.title if pdf else None,
            'pdf_exists': _pdf_exists(db, pdf),
            'revision': clue.metadata.get('discovery_link_revision', 0),
            'notice': '关联只影响今后的材料选择；已保存的引用和页码仍指向当时的原文。'}


def _clue(papers, clue_id):
    clue = papers.get(clue_id)
    if clue is None:
        raise LinkError('材料不属于当前项目', 404)
    if not clue.metadata.get('bibliographic_only'):
        raise LinkError('请选择书目线索；不会替换原文件或复制页码', 422)
    return clue


def read_link(db, clue_id):
    if not Path(db).is_file():
        raise LinkError('项目资料不存在', 404)
    papers = {p.paper_id: p for p in KnowledgeStore(db, read_only=True).list_papers()}
    return _state(db, _clue(papers, clue_id), papers)


def _write_paper(conn, paper):
    if conn.execute('UPDATE papers SET content=? WHERE paper_id=?',
                    (paper.model_dump_json(), paper.paper_id)).rowcount != 1:
        raise LinkError('材料已变化，操作未保存')


def change_link(db, clue_id, pdf_id, expected_revision=None):
    db = Path(db)
    if not db.is_file():
        raise LinkError('项目资料不存在', 404)
    if expected_revision is not None and (type(expected_revision) is not int or expected_revision < 0):
        raise LinkError('关联版本须为非负整数，请重新打开核对', 422)
    if pdf_id is not None and (not isinstance(pdf_id, str) or not pdf_id):
        raise LinkError('请明确选择PDF，或选择解除关联', 422)
    with hold(db, 'discovery-add') as acquired:
        if not acquired:
            raise LinkError('正在保存，请稍后刷新核对')
        store = KnowledgeStore(db, initialize=False)
        with store._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            papers = {r['paper_id']: Paper.model_validate_json(r['content'])
                      for r in conn.execute('SELECT paper_id,content FROM papers')}
            clue = _clue(papers, clue_id)
            old_id = clue.metadata.get('discovery_pdf_id')
            current_revision = clue.metadata.get('discovery_link_revision', 0)
            if old_id == pdf_id:
                return dict(_state(db, clue, papers), already_applied=True, warnings=[])
            if expected_revision != current_revision and (old_id is not None or current_revision != 0 or expected_revision is not None):
                raise LinkError('原文关联已变化，请重新打开核对；迟到操作未覆盖当前选择')
            target = papers.get(pdf_id) if pdf_id else None
            if pdf_id and (pdf_id == clue_id or not _pdf_exists(db, target)):
                raise LinkError('请选择本项目真实存在的已上传PDF；原文件不会被替换', 422)
            warnings = []
            affected = {}
            old = papers.get(old_id)
            if old:
                if _track_sources(old, papers):
                    warnings.append('旧版来源归属无法可靠区分，已保留为历史待核对依据。')
                old.metadata['discovery_origin_edges'].pop(clue_id, None)
                _merge_sources(old.metadata)
                affected[old.paper_id] = old
            if target:
                if _track_sources(target, papers):
                    warnings.append('旧版来源归属无法可靠区分，已保留为历史待核对依据。')
                target.metadata['discovery_origin_edges'][clue_id] = deepcopy(clue.metadata.get('discovery_origins', []))
                _merge_sources(target.metadata)
                affected[target.paper_id] = target
            if pdf_id:
                clue.metadata['discovery_pdf_id'] = pdf_id
            else:
                clue.metadata.pop('discovery_pdf_id', None)
            clue.metadata['discovery_link_revision'] = current_revision + 1
            affected[clue.paper_id] = clue
            for paper in affected.values():
                _write_paper(conn, paper)
        return dict(_state(db, clue, papers), already_applied=False, warnings=warnings)

def save_paper_with_origin_sync(store, paper):
    """Save an explicit origin addition and its existing PDF edge atomically.

    Caller already owns discovery-add. This is also compatible with a normal PDF
    carrying independent sources; it never touches files, chunks or identity KV.
    """
    with store._connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        papers = {r['paper_id']: Paper.model_validate_json(r['content'])
                  for r in conn.execute('SELECT paper_id,content FROM papers')}
        sync_origin(conn, papers, paper)


def sync_origin(conn, papers, paper):
    """Update one provenance edge inside an existing project transaction."""
    papers[paper.paper_id] = paper
    target = papers.get(paper.metadata.get('discovery_pdf_id')) if paper.metadata.get('bibliographic_only') else None
    if target and target.paper_id != paper.paper_id:
        _track_sources(target, papers)
        target.metadata['discovery_origin_edges'][paper.paper_id] = deepcopy(paper.metadata.get('discovery_origins', []))
        _merge_sources(target.metadata)
        _write_paper(conn, target)
    _write_paper(conn, paper)
