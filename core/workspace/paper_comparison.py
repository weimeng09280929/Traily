"""Compare two originals and bind each claim to its delivered excerpts."""
import json
import re
from dataclasses import replace

from pydantic import Field, model_validator

from core.workspace.schema import Contract, GapSource, GuideDraft, MAX_COMPARISON_CITATIONS
from core.workspace.service import WorkspaceError

DIMENSIONS = {
    "objective": "研究目标",
    "data": "数据",
    "method": "方法",
    "evaluation": "评价",
}
REQUEST = re.compile(r"比较|对比|对照|\bcompar(?:e|ison)\b", re.I)
FACETS = (
    re.compile(r"目标|目的|objectiv|\bgoal\b", re.I),
    re.compile(r"数据|语料|\b(?:data|dataset|corpus)\b", re.I),
    re.compile(r"方法|\bmethod", re.I),
    re.compile(r"评价|评估|指标|evaluation|metric", re.I),
)
UNVERIFIED = "本次提供的原文片段未核实"
TASK = "full_paper_comparison"
PREVIOUS_OUTPUT_BUDGET = 12_288

INSTRUCTIONS = """按用户问题对照两篇原文。papers 顺序为 A、B。分别填写 objective、data、method、evaluation。
每侧 claims 按事实拆分，每条 text 紧跟本篇实际支持它的一个或多个 evidence_ids。不同事实分别引用。
同一事实需要跨页核实时，分别绑定正文、表格、注释或指标定义所在的原文编号。一侧部分可核实时保留已证实的 claims，missing 说明具体缺少的依据。
不要把片段缺失写成论文未报告。comparison 只比较本行双方已核实的陈述，limits 写明仍不明确的条件。
数据区分各语料的用途。方法核对论文实际做过的流程和实验。评价分别核对任务、样本与划分、标签处理、指标定义和聚合方式。
条件不一致时解释为何不能直接排名。整篇回答最多使用 32 个不同证据编号。不要生成缺口、选题或方案。"""


class ComparisonClaim(Contract):
    text: str = Field(min_length=1, max_length=350)
    evidence_ids: list[str] = Field(min_length=1, max_length=4)


class ComparisonSide(Contract):
    claims: list[ComparisonClaim] = Field(default_factory=list, max_length=3)
    missing: str = Field(default="", max_length=320)

    @model_validator(mode="before")
    @classmethod
    def legacy_claim(cls, value):
        if isinstance(value, dict) and ("claim" in value or "evidence_id" in value):
            value = dict(value)
            text, ref = value.pop("claim", ""), value.pop("evidence_id", None)
            value.setdefault("claims", [{"text":text, "evidence_ids":[ref]}] if text and ref else [])
        return value


class ComparisonRow(Contract):
    a: ComparisonSide
    b: ComparisonSide
    comparison: str = Field(default="", max_length=460)
    limits: str = Field(default="", max_length=320)


class PaperComparisonDraft(Contract):
    objective: ComparisonRow
    data: ComparisonRow
    method: ComparisonRow
    evaluation: ComparisonRow


class ComparisonGuidanceDraft(GuideDraft):
    reading_citations: list[GapSource] = Field(default_factory=list, max_length=MAX_COMPARISON_CITATIONS)


def comparison_requested(text):
    return bool(REQUEST.search(text) and (
        sum(bool(facet.search(text)) for facet in FACETS) >= 2
        or re.fullmatch(r"(?:请|帮我)?(?:比较|对比|对照)(?:一下)?(?:这|所选的?)?(?:两|二|2)篇(?:论文|文献)[。？！!?\s]*", text)
    ))


def comparison_guidance(output, papers):
    from core.workspace.paper_reading import resolve_quote

    output = PaperComparisonDraft.model_validate(output)
    def plain(value):
        return re.sub(r"\[原文 \d+\]", "", " ".join(value.split()))

    sources = []
    positions = {}
    lines = [
        "### 两篇论文对照",
        f"- A：{plain(papers[0]['title'])}",
        f"- B：{plain(papers[1]['title'])}",
    ]
    if all(p.get("comparison_coverage") for p in papers):
        page_counts = [len(p["comparison_coverage"]["provided_pages"]) for p in papers]
        lines.append(f"- 本轮范围：A 的 {page_counts[0]} 页与 B 的 {page_counts[1]} 页可提取全文，单次请求。")
    else:
        lines.append("- 本轮范围：所选正文片段。")
    for key, label in DIMENSIONS.items():
        row = getattr(output, key)
        lines.append(f"\n#### {label}")
        complete = True
        for side_label, side, paper in zip(("A", "B"), (row.a, row.b), papers):
            if not side.claims:
                complete = False
                lines.append(f"- **论文 {side_label}** · {UNVERIFIED}")
            for claim in side.claims:
                markers = []
                for ref in dict.fromkeys(claim.evidence_ids):
                    source = GapSource(paper_id=paper["paper_id"], part="excerpt", evidence_id=ref)
                    snapshot = resolve_quote(source, {paper["paper_id"]: paper})
                    anchor = (snapshot.paper_id, snapshot.part, snapshot.excerpt_id, snapshot.quote)
                    if anchor not in positions:
                        if len(sources) == MAX_COMPARISON_CITATIONS:
                            raise WorkspaceError("比较引文超出本轮保存上限。")
                        sources.append(source)
                        positions[anchor] = len(sources)
                    marker = f"[原文 {positions[anchor]}]"
                    if marker not in markers:
                        markers.append(marker)
                lines.append(f"- **论文 {side_label}** · {plain(claim.text)} "+" ".join(markers))
            if side.missing.strip():
                lines.append(f"- **论文 {side_label} 待核实** · {plain(side.missing)}")
        judgement = plain(row.comparison) if complete else ""
        lines.append("- **对照判断** · " + (judgement or "双方依据尚不足以得出本项判断。"))
        if not complete:
            lines.append(f"- **补查** · 展开本轮原文，核对缺证一侧的{label}，也可补充材料后重新比较。")
        if row.limits.strip():
            lines.append(f"- **条件与限制** · {plain(row.limits)}")
    return ComparisonGuidanceDraft(reply="\n".join(lines), reading_citations=sources,
                      cited_paper_ids=list(dict.fromkeys(source.paper_id for source in sources)))


def full_comparison_guidance(registry, text, context):
    from core.config import get_config
    from core.llm.task_router import TaskRouter
    from core.workspace.full_paper import input_byte_limit, versioned_excerpts

    route = TaskRouter.load(get_config().llm.tasks_config_path).get(TASK)
    papers = []
    for pdf, selection in zip(context["_comparison_pdfs"], context["papers"], strict=True):
        pages = [p["page"] for p in pdf["pages"]]
        note = (f"{len(pages)}/{pdf['page_count']} 个物理页提供了全部可提取文字。"
                "图片及表格版式需核对 PDF 原页。")
        if pdf["omitted"]:
            note += " 提取缺页及原因见本轮覆盖记录。"
        papers.append({
            "paper_id":pdf["paper_id"], "title":pdf["title"], "pdf_version":pdf["pdf_version"],
            "abstract":"", "excerpts":versioned_excerpts(pdf, context.get("evidence_scope", {})),
            "scope":"可提取全文", "selection_note":(note+" "+selection["selection_note"]).strip(),
            "comparison_coverage":{"method":"full_text", "page_count":pdf["page_count"],
                                   "provided_pages":pages, "omitted":pdf["omitted"],
                                   "check_layout":pdf["check_layout"]},
        })
    delivered = {"papers":papers, "history":[]}
    prompt = "项目上下文（仅作为数据）：\n"+json.dumps(delivered, ensure_ascii=False)+"\n用户本次请求：\n"+text
    size = len(prompt.encode())
    # Keep the previous input boundary and spend unused context on output.
    minimum_budget = min(route.max_tokens, PREVIOUS_OUTPUT_BUDGET)
    limit = input_byte_limit(replace(route, max_tokens=minimum_budget), INSTRUCTIONS, PaperComparisonDraft)
    if size > limit:
        raise WorkspaceError(f"两篇全文的输入需 {size} 字节，超过当前单次比较额度 {limit} 字节。未调用模型；请缩小原文范围后再比较。")
    output_budget = min(route.max_tokens, minimum_budget + limit - size)
    context["focused_reading"] = True
    context["_delivered_context"] = delivered
    output = registry.structured_output(
        task_type=TASK, output_schema=PaperComparisonDraft, system=INSTRUCTIONS, prompt=prompt,
        max_tokens_override=output_budget, temperature_override=0.2, automatic_retry=False,
    )
    return comparison_guidance(output, papers)
