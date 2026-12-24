"""Bounded file identity clues and project-local, revision-protected decisions."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from difflib import SequenceMatcher
from hashlib import sha256
import json
from pathlib import Path
import re
from uuid import uuid4
from threading import Lock, BoundedSemaphore

from pydantic import BaseModel, Field
from typing import Literal

from core.knowledge import KnowledgeStore
from core.knowledge.store import StoreError
from core.workspace.conversation_lock import hold, is_held
from core.tools.bibliography import lookup
from core.invocation_audit import AuditScope

POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="paper-identity")
PENDING = set()
PENDING_LOCK = Lock()
CAPACITY = BoundedSemaphore(8)


def submit_query(service):
    key = (str(service.db.resolve()), service.paper_id)
    with PENDING_LOCK:
        if key in PENDING:
            return
        if not CAPACITY.acquire(blocking=False):
            raise ValueError("核验任务较多，请稍后重试")
        PENDING.add(key)
    def run():
        try:
            service.query()
        finally:
            with PENDING_LOCK:
                PENDING.discard(key)
            CAPACITY.release()
    POOL.submit(run)


STATUSES = {
    "unqueried": "尚未查询", "querying": "正在核验", "matched": "已自动匹配",
    "review": "需要确认", "confirmed": "用户已确认", "corrected": "用户已更正",
    "rejected": "已拒绝全部候选", "not_found": "查询完成但未找到", "unavailable": "服务暂时不可用",
}


class Correction(BaseModel):
    title: str = Field(min_length=1, max_length=1000)
    authors: list[str] = Field(default_factory=list, max_length=200)
    year: int | None = Field(default=None, ge=1000, le=2200)
    venue: str = Field(default="", max_length=1000)
    work_type: str = Field(default="", max_length=100)
    doi: str = Field(default="", max_length=300)
    paper_form: Literal["", "short", "demo", "findings", "workshop", "technical-brief",
                        "summary", "preprint", "full", "regular", "unknown"] = ""


class Decision(BaseModel):
    revision: int
    action: Literal["confirm", "reject", "correct"]
    candidate_id: str | None = None
    correction: Correction | None = None


def now():
    return datetime.now(timezone.utc).isoformat()


def normalize_doi(value):
    value = re.sub(r"^(?:doi\s*:\s*|https?://(?:dx\.)?doi\.org/)", "", value.strip(), flags=re.I)
    value = value.rstrip(".,;。")
    while value.endswith(")") and value.count(")") > value.count("("):
        value = value[:-1]
    return value.lower() if re.fullmatch(r"10\.\d{4,9}/\S+", value, re.I) else ""


def clean(value):
    return "".join(c for c in value.casefold() if c.isalnum())


def extract(store, paper):
    chunks = store.get_paper_chunks(paper.paper_id)
    first = [c for c in chunks if c.page == 1]
    text = "\n".join(c.text for c in (first[:3] or chunks[:1]))[:6500]
    filename = paper.metadata.get("original_filename") or (Path(paper.pdf_path).name.removeprefix(paper.paper_id + "_") if paper.pdf_path else "")
    authors = list(paper.authors)
    title = paper.title
    title_source = "材料原有题名，尚未核实"
    if (paper.source_stage == "upload" and paper.pdf_path
            and Path(paper.pdf_path).resolve().is_relative_to(store._db_path.resolve().parent)):
        try:
            from pypdf import PdfReader
            pdf = PdfReader(paper.pdf_path)
            text = (pdf.pages[0].extract_text() or "")[:6500]
            author_meta = str((pdf.metadata or {}).get("/Author") or "").strip()
            if author_meta and not re.search(r"anonymous|unknown|latex|microsoft", author_meta, re.I):
                authors = [a.strip() for a in re.split(r";|\band\b", author_meta) if a.strip()][:200]
            meta = str((pdf.metadata or {}).get("/Title") or "").strip()
            if len(meta) > 10 and not re.search(r"untitled|microsoft|latex", meta, re.I):
                title, title_source = meta, "PDF 内嵌题名"
        except Exception:
            # Extraction is advisory. The uploaded material remains readable.
            pass
    if clean(paper.title) and clean(paper.title) in clean(text):
        title, title_source = paper.title, "PDF 首页与材料题名一致"
    if paper.source_stage == "upload" and (title.lower().endswith(".pdf") or title_source.startswith("材料")):
        lines = [line.strip() for line in text.splitlines()[:25] if line.strip()]
        plausible = [line for line in lines if len(line) > 15 and not re.search(
            r"@|https?://|arxiv|proceedings|copyright|university|department|^\d+$", line, re.I)]
        if plausible:
            title, title_source = plausible[0], "PDF 首页首部题名线索，需核对"
    front = re.split(r"\b(?:abstract|references|bibliography)\b|摘要|参考文献", text, maxsplit=1, flags=re.I)[0]
    clues = []
    for match in re.finditer(r"(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)(10\.\d{4,9}/[^\s<>]+)", front, re.I):
        line = front[max(0, front.rfind("\n", 0, match.start())):front.find("\n", match.end()) if "\n" in front[match.end():] else len(front)]
        clues.append({"value": normalize_doi(match.group(1)), "page": 1,
                      "text": line.strip()[:400], "start": match.start(),
                      "usable": not bool(re.search(r"cite|published|accepted|正式|引用", line, re.I))})
    usable = {c["value"] for c in clues if c["usable"] and c["value"]}
    doi = next(iter(usable)) if len(usable) == 1 else ""
    if paper.source_stage != "upload" and not doi:
        doi = normalize_doi(paper.doi or "")
    arxiv = re.search(r"arxiv\s*:\s*(\d{4}\.\d{4,5}(?:v\d+)?)", text, re.I)
    version = "preprint" if arxiv or re.search(r"preprint|预印本", front, re.I) else "unknown"
    return {"filename": filename, "title": title, "title_source": title_source,
            "authors": authors, "year": paper.year, "doi": doi, "doi_clues": clues,
            "arxiv_id": arxiv.group(1) if arxiv else paper.arxiv_id,
            "version": version, "front_text": front[:5000],
            "fingerprint": sha256(text.encode()).hexdigest(),
            "notice": "仅核对首页及材料已有元数据。未识别字段留空，不能据此断言全文没有 DOI。"}


def assess(local, record):
    similarity = SequenceMatcher(None, clean(local["title"]), clean(record["title"])).ratio()
    author = bool(record["authors"] and clean(record["authors"][0]) and
                  (len(clean(record["authors"][0])) >= 6 and clean(record["authors"][0]) in clean(local["front_text"]) or
                   local["authors"] and clean(record["authors"][0]) == clean(local["authors"][0])))
    same_doi = bool(local["doi"] and local["doi"] == normalize_doi(record.get("doi") or ""))
    reasons = [f"题名相似度 {similarity:.0%}", "第一作者可核对" if author else "第一作者尚未核对"]
    conflicts = []
    if same_doi:
        reasons.append("已有线索 DOI 与来源 DOI 相同")
    elif local.get("doi") and record.get("doi"):
        conflicts.append("DOI 不同，须核对是否为同一作品")
    if similarity < .9:
        conflicts.append("题名存在明显差异")
    if local["authors"] and record["authors"] and not author:
        # Omitted initials still require review, without implying two people.
        conflicts.append("第一作者署名不一致" if same_doi else "第一作者不同")
    if local["year"] and record["year"] and local["year"] != record["year"]:
        conflicts.append("年份不同，可能涉及版本差异")
    if local["version"] == "preprint":
        reasons.append("上传的是预印本；正式版关联须由用户确认")
    accepted = same_doi and similarity >= .95 and author and not conflicts and local["version"] != "preprint"
    return accepted, reasons, conflicts


def candidate_for(work, checked_at):
    """Build a proposal only from a server-owned discovery record."""
    return dict(work, doi=normalize_doi(work.get("doi") or ""),
                candidate_id=sha256(json.dumps(work, sort_keys=True).encode()).hexdigest()[:24],
                queried_at=checked_at, automatic=False,
                reasons=["作品与署名来自 " + work.get("provider", "书目来源") + " 的同一条记录。"],
                conflicts=[])


def initial_discovery_identity(work, checked_at):
    candidate = candidate_for(work, checked_at)
    version = "preprint" if (work.get("work_type") in ("preprint", "posted-content")
                             or normalize_doi(work.get("doi") or "").startswith("10.48550/arxiv.")) else "unknown"
    local = {"title": work["title"], "authors": work["authors"], "year": work.get("year"),
             "doi": normalize_doi(work.get("doi") or ""), "title_source": "检索书目题名",
             "front_text": "", "version": version, "filename": "", "doi_clues": [],
             "notice": "书目线索尚未核实。仅有同一来源时需要人工确认。"}
    return {"revision": 0, "status": "review", "local": local, "candidates": [candidate],
            "adopted": None, "decision": None, "errors": [], "seed_provider": work.get("provider"),
            "seed_work": work, "seed_checked_at": checked_at}


def _remember(data):
    """Freeze adopted metadata and the then-current edition before mutation."""
    if not data.get("adopted"):
        return
    data.setdefault("history", []).append({
        "revision": data["revision"], "record": data["adopted"],
        "decided_at": data.get("decided_at") or data.get("queried_at"),
        # A pre-upgrade decision did not store its evaluation. A modern
        # directory must never be presented as the historical version.
        "decision": data.get("decision") or "matched", "evaluation": data.get("evaluation_snapshot"),
    })


def _freeze(data):
    from core.workspace.channel_evaluation import evaluate
    if data.get("adopted"):
        data["evaluation_snapshot"] = evaluate(data)
    else:
        data.pop("evaluation_snapshot", None)


class IdentityService:
    def __init__(self, db, paper_id, *, recommendation=None):
        self.db = Path(db)
        self.paper_id = paper_id
        self.key = "paper-identity:" + paper_id
        self.recommendation = recommendation

    def read(self):
        store = KnowledgeStore(self.db, read_only=True)
        try:
            paper = store.get_paper(self.paper_id)
        except StoreError:
            if not self.recommendation:
                raise
            from core.workspace.discovery import work_key
            key = work_key(self.recommendation["work"])
            if self.paper_id != "discovery_" + sha256(key.encode()).hexdigest()[:24]:
                raise
            paper = None
        data = store.get_kv(self.key)
        if data is None and paper is None:
            data = initial_discovery_identity(self.recommendation["work"], self.recommendation["checked_at"])
        elif data is None:
            data = {"revision": 0, "status": "unqueried", "local": extract(store, paper),
                    "candidates": [], "adopted": None, "decision": None, "errors": []}
        else:
            data = dict(data)
        if self.recommendation:
            proposed = candidate_for(self.recommendation["work"], self.recommendation["checked_at"])
            if not any(c["candidate_id"] == proposed["candidate_id"] for c in data["candidates"]):
                _, reasons, conflicts = assess(data["local"], proposed)
                proposed["reasons"].extend(reasons)
                proposed["conflicts"] = conflicts
                data["candidates"].append(proposed)
        if data["status"] == "querying" and not is_held(self.db, self.key + ":network"):
            data["status"] = "unavailable"
            data["errors"] = ["原核验进程已停止，请主动重试"]
        data["status_label"] = STATUSES[data["status"]]
        return data

    def save(self, data):
        data.pop("status_label", None)
        KnowledgeStore(self.db).save_kv(self.key, data)

    def query(self):
        # Worker serializes duplicate clicks with the existing OS-held lock.
        with hold(self.db, self.key + ":network") as acquired:
            if not acquired:
                return
            with hold(self.db, self.key) as update:
                if not update:
                    return
                data = self.read()
                token = uuid4().hex
                data.update(query_token=token, status="querying")
                self.save(data)
            local = dict(data["local"])
            if data.get("query_title"):
                local["title"] = data["query_title"]
                local["doi"] = data.get("query_doi", "")
            candidates, errors = [], []
            if not local["doi"] and (len(clean(local["title"])) < 8 or local["title"].lower().endswith(".pdf")):
                errors.append("题名线索不足，请先手动更正题名，再补查")
            else:
                for provider in ("Crossref", "OpenAlex"):
                    try:
                        with AuditScope(self.db, self.db.parent.name, "paper-identity:" + token,
                                        limits={"model": 0, "source": 2}).activate():
                            records = lookup(provider, local["doi"], local["title"][:500])
                        for record in records:
                            record["doi"] = normalize_doi(record["doi"])
                            record["queried_at"] = now()
                            record["candidate_id"] = sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()[:24]
                            automatic, reasons, conflicts = assess(local, record)
                            record.update(automatic=automatic, reasons=reasons, conflicts=conflicts)
                            candidates.append(record)
                    except Exception as exc:
                        response = getattr(exc, "response", None)
                        code = getattr(response, "status_code", None)
                        errors.append(provider + " 暂不可用" + (f"（HTTP {code}）" if code else "（超时或连接/响应异常）"))
            # A result cannot corroborate itself. Keep the seed for comparison
            # in particular when the other provider has a different year.
            if data.get("seed_provider"):
                # The same rule applies to saved records opened in the library.
                seed = data.get("seed_work")
                if not seed and self.recommendation:
                    seed = self.recommendation["work"]
                if seed:
                    candidates.append(candidate_for(seed, data.get("seed_checked_at") or data.get("queried_at")))
            from core.workspace.channel_evaluation import identifiers, kind, normal
            for candidate in candidates:
                peers = [other for other in candidates if candidate["doi"] and other["doi"] == candidate["doi"]]
                for field, label in (("venue", "发表出处"), ("year", "年份"), ("authors", "作者署名或顺序")):
                    values = {normal(other[field]) if field == "venue" else
                              tuple(map(clean, other[field])) if field == "authors" else other[field]
                              for other in peers if other.get(field)}
                    if len(values) > 1:
                        candidate["conflicts"].append("不同来源的" + label + "不一致")
                        candidate["automatic"] = False
                if len({kind(r) for r in peers} - {"unknown"}) > 1:
                    candidate["conflicts"].append("不同来源的发表类型不一致")
                    candidate["automatic"] = False
                if any(identifiers(r) and identifiers(candidate) and
                       identifiers(r).isdisjoint(identifiers(candidate)) for r in peers):
                    candidate["conflicts"].append("不同来源的期刊标识不一致")
                    candidate["automatic"] = False
                if data.get("seed_provider") and (not candidate.get("venue") or not candidate.get("year")
                                                  or kind(candidate) == "unknown"):
                    candidate["automatic"] = False
                    candidate["reasons"].append("缺少完整的发表类型、渠道或年份，需核对正式出处。")
                if data.get("seed_provider") == candidate["provider"]:
                    candidate["automatic"] = False
                    candidate["reasons"].append("需不同来源或人工核对，不能用原检索记录自证。")
            with hold(self.db, self.key) as update:
                if not update:
                    return
                latest = self.read()
                if latest.get("query_token") != token:
                    return
                old_adopted = latest.get("adopted")
                latest.update(candidates=candidates, errors=errors)
                if latest.get("decision"):
                    latest["status"] = {"confirm": "confirmed", "correct": "corrected", "reject": "rejected"}[latest["decision"]]
                elif candidates:
                    auto = [r for r in candidates if r["automatic"]]
                    agreeing = len({(r["doi"], clean(r["venue"]), r["year"], tuple(map(clean,r["authors"]))) for r in auto}) == 1
                    agreeing = agreeing and not errors and not any(c["conflicts"] for c in candidates if c["doi"] == local["doi"])
                    latest["status"] = "matched" if auto and agreeing else "review"
                    if old_adopted and (not auto or not agreeing or old_adopted != auto[0]):
                        _remember(latest)
                    latest["adopted"] = auto[0] if auto and agreeing else None
                else:
                    latest["status"] = "unavailable" if errors else "not_found"
                    _remember(latest)
                    latest["adopted"] = None
                latest["queried_at"] = now()
                latest.pop("query_token", None)
                latest["revision"] += 1
                if not latest.get("decision"):
                    _freeze(latest)
                self.save(latest)

    def decide(self, decision):
        with hold(self.db, self.key) as acquired:
            if not acquired:
                raise ValueError("正在保存，请稍后重试")
            data = self.read()
            if data["revision"] != decision.revision:
                raise ValueError("记录已更新，请重新打开后核对")
            _remember(data)
            if decision.action == "confirm":
                selected = next((c for c in data["candidates"] if c["candidate_id"] == decision.candidate_id), None)
                if selected is None:
                    raise ValueError("候选已变化，请重新核对")
                data["adopted"] = selected
                data.pop("query_title", None)
                data.pop("query_doi", None)
            elif decision.action == "correct":
                if decision.correction is None:
                    raise ValueError("请填写更正内容")
                corrected = decision.correction.model_dump()
                if not corrected["title"].strip():
                    raise ValueError("请填写题名")
                if corrected["doi"] and not normalize_doi(corrected["doi"]):
                    raise ValueError("DOI 格式无效")
                corrected.update(doi=normalize_doi(corrected["doi"]), provider="用户提供", queried_at=now())
                data["adopted"] = corrected
                data["query_title"] = corrected["title"]
                data["query_doi"] = corrected["doi"]
            else:
                data["adopted"] = None
                data.pop("query_title", None)
                data.pop("query_doi", None)
            data.update(decision=decision.action, revision=data["revision"] + 1, decided_at=now())
            data.pop("query_token", None)
            data["status"] = {"confirm": "confirmed", "correct": "corrected", "reject": "rejected"}[decision.action]
            _freeze(data)
            self.save(data)
            return self.read()
