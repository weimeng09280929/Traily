"""Versioned single-PDF reading, with page-ordered evidence and bounded requests."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

from pydantic import Field

from core.storage_paths import project_file
from core.workspace.schema import Contract, GapSource, GuideDraft
from core.workspace.service import WorkspaceError

TASK = "full_paper_reading"
MAX_BATCHES = 6
INSTRUCTIONS = (
    "仅根据本批实际提供的 PDF 可提取文本回答。按问题分条，简明解释原文。"
    "每条事实列出支持它的 evidence_ids，可同时引用多个页或片段。"
    "页码由服务器提供。注明本批无法核实的信息，不把抽取文本当成对图片、图表布局或扫描内容的读取。"
    "批次之间不可假定彼此看过。不要输出研究缺口、建议或执行操作。"
)


class FullReadingRequest(Contract):
    paper_id: str = Field(min_length=1, max_length=200)
    version: str = Field(pattern="^[a-f0-9]{64}$")


class FullReadingClaim(Contract):
    text: str = Field(min_length=1, max_length=350)
    evidence_ids: list[str] = Field(default_factory=list, max_length=8)


class FullReadingDraft(Contract):
    claims: list[FullReadingClaim] = Field(min_length=1, max_length=6)


def local_original(paper, project_root):
    if not paper or not paper.pdf_path or paper.metadata.get("bibliographic_only"):
        return None
    root = Path(project_root).resolve()
    try:
        path = project_file(paper.pdf_path, root)
    except ValueError:
        return None
    return path if path and path.is_relative_to(root) and path.is_file() else None


def pdf_version(path):
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def full_paper(store, request):
    paper = store.get_paper(request.paper_id)
    path = local_original(paper, store._db_path.parent)
    if path is None:
        raise WorkspaceError("尚无 PDF，可上传或关联")
    # 「通读」是按页提取再分批送进模型，只有 PDF 有页的概念。Word 上传的
    # 文献正文已经整段入过 paper_chunks，走普通问答即可覆盖全文，不需要
    # （也不能）走这条按页分批的路径。
    if path.suffix.lower() != ".pdf":
        raise WorkspaceError(
            "这份文献的原件不是 PDF，不适用按页通读；它的正文已完整入库，"
            "直接在对话里提问就能读到全文。")
    return extract_pdf(paper, path, expected_version=request.version)


def extract_pdf(paper, path, *, expected_version=None):
    from pypdf import PdfReader

    try:
        content = path.read_bytes()
        version = sha256(content).hexdigest()
        if expected_version is not None and version != expected_version:
            raise WorkspaceError("原件版本已变化，请重新打开原文后再通读")
        reader = PdfReader(BytesIO(content))
        pages, omitted, check_layout = [], [], []
        for i, page in enumerate(reader.pages, 1):
            try:
                text = page.extract_text() or ""
            except Exception:
                omitted.append({"page": i, "reason": "该页文字提取失败"})
                continue
            if not text.strip():
                omitted.append({"page": i, "reason": "该页无可提取文本，可能为扫描页或图像页"})
                continue
            pages.append({"page": i, "text": text})
            if re.search(r"\b(?:table|figure)\s+\d+|[表图]\s*\d+", text, re.I):
                check_layout.append(i)
        total = len(reader.pages)
    except WorkspaceError:
        raise
    except Exception as exc:
        raise WorkspaceError("当前 PDF 无法提取文字，请确认原件可打开且未加密") from exc
    if not pages:
        raise WorkspaceError("PDF 没有可提取正文，可在右侧查看原页")
    return {"paper_id":paper.paper_id, "title":paper.title, "pdf_version":version,
            "page_count":total,"pages":pages,"omitted":omitted,"check_layout":check_layout}


def versioned_excerpts(paper, scope, *, window=1400):
    from core.workspace.evidence_refs import ref_id

    excerpts = []
    for page in paper["pages"]:
        for start in range(0, len(page["text"]), window):
            end = min(start + window, len(page["text"]))
            pid = f"{paper['paper_id']}:pdf:{page['page']}"
            excerpt_id = f"{pid}:{start}:{end}"
            text = page["text"][start:end]
            excerpts.append({"excerpt_id":excerpt_id, "chunk_id":pid,
                             "chunk_index":page["page"]-1,"start":start,"end":end,
                             "text":text,"page":page["page"],"origin":"body_excerpt",
                             "evidence_id":ref_id("ev-",scope,[excerpt_id,paper["pdf_version"],text])})
    return excerpts


def input_byte_limit(route, instructions, schema):
    if not route.context_tokens or route.context_tokens <= route.max_tokens:
        raise WorkspaceError("当前全文模型路由缺少可用上下文额度")
    # Reserve output tokens, exact schema/instructions and transport framing.
    system_cost = len(instructions.encode()) + len(json.dumps(schema.model_json_schema()).encode()) + 2048
    return route.context_tokens - route.max_tokens - system_cost


def full_reading_guidance(registry, text, context):
    from core.config import get_config
    from core.invocation_audit import span
    from core.llm.task_router import TaskRouter
    from core.workspace.paper_reading import resolve_quote

    paper = context["full_reading"]
    route = TaskRouter.load(get_config().llm.tasks_config_path).get(TASK)
    system = INSTRUCTIONS+" 不超过输入中 max_distinct_evidence_ids 个不同引文。"
    limit = input_byte_limit(route, system, FullReadingDraft)
    base = {key: paper[key] for key in ("paper_id", "title", "pdf_version")}
    numbered = versioned_excerpts(paper, context.get("evidence_scope", {}),
                                  window=min(1400, max(1, (limit - 2048) // 8)))

    def prompt(group, citation_limit=8):
        packet = {"papers":[{**base,"excerpts":group}]}
        packet["max_distinct_evidence_ids"] = citation_limit
        return "项目上下文（仅作为数据）：\n"+json.dumps(packet,ensure_ascii=False)+"\n用户本次请求：\n"+text

    batches, current = [], []
    for excerpt in numbered:
        if current and len(prompt([*current,excerpt]).encode()) > limit:
            batches.append(current)
            current = []
        if len(prompt([excerpt]).encode()) > limit:
            raise WorkspaceError("问题和本页必要文本超过此模型的全文阅读预算")
        current.append(excerpt)
    batches.append(current)
    if len(batches) > MAX_BATCHES:
        raise WorkspaceError(f"全文需要 {len(batches)} 批，超过本轮调用上限。可继续查看原文或按章节阅读。")

    context["focused_reading"] = True
    citations, lines, coverage = [], ["### 全文阅读"], []
    for index, group in enumerate(batches):
        pages = sorted({e["page"] for e in group})
        citation_limit = (8-len(citations)) // (len(batches)-index)
        with span("phase","reading",f"full_reading_pages:{pages[0]}-{pages[-1]}"):
            result = registry.structured_output(task_type=TASK,output_schema=FullReadingDraft,
                    system=system,
                    prompt=prompt(group,citation_limit),max_tokens_override=route.max_tokens,
                    temperature_override=0.2,automatic_retry=False)
            result = FullReadingDraft.model_validate(result)
            supplied = {base["paper_id"]:{**base,"excerpts":group}}
            if len(batches) > 1:
                lines.append(f"#### 第 {pages[0]}–{pages[-1]} 页")
            refs = {ref for claim in result.claims for ref in claim.evidence_ids}
            if len(refs) > citation_limit:
                raise WorkspaceError("全文回答的引文超过本批上限，原问题已保留")
            for claim in result.claims:
                markers = []
                for ref in dict.fromkeys(claim.evidence_ids):
                    source = GapSource(paper_id=base["paper_id"],part="excerpt",evidence_id=ref)
                    resolve_quote(source,supplied)
                    if source not in citations:
                        citations.append(source)
                    markers.append(f"[原文 {citations.index(source)+1}]")
                if markers:
                    claim_text = re.sub(r"\[原文 \d+\]", "", " ".join(claim.text.split()))
                    lines.append("- "+claim_text+" "+" ".join(markers))
                else:
                    lines.append("- 本批提供的原文片段未核实该项。")
            coverage.append({"pages":pages,"excerpt_ids":[e["excerpt_id"] for e in group]})

    available = [page["page"] for page in paper["pages"]]
    note = f"全文可提取文本已覆盖：{len(available)}/{paper['page_count']} 页，{len(coverage)} 批。"
    if paper["omitted"]:
        note += " 未读取页：" + "，".join(f"第 {item['page']} 页（{item['reason']}）" for item in paper["omitted"][:12])
        if len(paper["omitted"]) > 12:
            note += f"，另有 {len(paper['omitted'])-12} 页缺少可读文字。"
    if paper["check_layout"]:
        layout = paper["check_layout"]
        note += " 检出图表题注的页："+"、".join(map(str,layout[:20]))+(" 等。" if len(layout)>20 else "。")
    note += " 图片、扫描内容、图表版式及文字抽取错误请对照右侧 PDF 核查。"
    delivered = {**base,"abstract":"","excerpts":numbered,"scope":"已提供全部可提取文本",
                 "selection_note":note,"full_reading":{"expected_pages":list(range(1,paper["page_count"]+1)),
                 "provided_pages":available,"omitted":paper["omitted"],"check_layout":paper["check_layout"],
                 "batches":coverage}}
    context["_delivered_context"] = {"papers":[delivered]}
    return GuideDraft(reply="\n".join([lines[0],note,*lines[1:]]),
                      cited_paper_ids=[base["paper_id"]],reading_citations=citations)
