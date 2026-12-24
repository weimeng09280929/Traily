"""Provenance of stored preview text and lossless, bounded text windows."""
from __future__ import annotations

import re


TEXT_LABELS = {
    "author_abstract": "作者摘要",
    "source_abstract": "来源提供的摘要",
    "body_opening": "正文开头摘录",
    "imported_excerpt": "导入文本摘录",
    "generated_summary": "模型生成摘要",
    "unknown": "已有文本摘录（摘要来源未核实）",
}


def preview_origin(paper):
    origin = paper.metadata.get("text_origin")
    if origin in TEXT_LABELS:
        return origin
    if paper.metadata.get("manually_imported"):
        return "imported_excerpt"
    # The older upload path explicitly stored the start of the extracted body.
    if paper.source_stage == "upload" and paper.metadata.get("parse_mode"):
        return "body_opening"
    return "unknown"


def preview_label(paper):
    return TEXT_LABELS[preview_origin(paper)] if (paper.abstract or "").strip() else None


def text_windows(text, size, overlap=0):
    """Yield exact offsets, including the tail of long unbroken paragraphs."""
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            # Prefer a sentence/line break near the end, never drop the suffix.
            tail = text[start + size * 3 // 4:end]
            breaks = list(re.finditer(r"[。！？\n]|[.!?;](?=\s)", tail))
            if breaks:
                end = start + size * 3 // 4 + breaks[-1].end()
        if text[start:end].strip():
            yield start, end
        if end == len(text):
            return
        start = max(start + 1, end - overlap)


# 一个 chunk 的正文预算。1600 是历史值：整篇 PDF 切下来大约几百片，
# 单片的语义密度不至于散成「一句话一片」。
SECTION_CHUNK_CHARS = 1600
SECTION_CHUNK_OVERLAP = 180
# 章节标题最长认多少字。超过这个长度的一定是折行的正文，不是标题。
MAX_HEADING_CHARS = 120
# 单个块（表格 / 公式）超过这个大小就切开，否则一片装不下会撑爆检索预算。
MAX_BLOCK_CHARS = 3000


def _heading_line(heading):
    """把章节标题规整成「可以写在片段第一行」的纯文本。

    为什么标题必须写进正文而不是只留元数据：``PaperChunk`` 没有 section
    字段，而 ``paper_reading._score`` 的章节命中判断读的就是片段首行
    （``text.lstrip().split("\\n", 1)[0]``）。标题落在别处等于没写——
    问「这篇的方法怎样工作」时，方法章首段和其它段落一样拿不到那 10 分。

    为什么**不加** markdown 的 ``##`` 前缀：``_SKELETON`` 用
    ``^[ \\t]*(?:\\d+\\.?)?(?:method|...)`` 认标题，``_score`` 用
    ``^[\\d.\\sivx、．]+`` 剥编号。``#`` 既不是编号也不在白名单里，
    加上去两个正则同时失配——标题写进去了却谁也认不出来，比不写更糟。
    """
    return " ".join((heading or "").split())[:MAX_HEADING_CHARS]


def _split_oversized(text, size, overlap):
    """超长块按句子边界切开，切不动就硬切，绝不丢尾。"""
    if len(text) <= MAX_BLOCK_CHARS:
        return [text]
    spans = list(text_windows(text, size, overlap))
    if not spans:
        return [text]
    return [text[start:end] for start, end in spans]


def section_chunks(blocks, size=SECTION_CHUNK_CHARS, overlap=SECTION_CHUNK_OVERLAP):
    """把 MinerU 的有序内容块切成「保留章节归属」的检索片段。

    与 ``text_windows`` 的区别（也是本次改动的全部目的）：
    ``text_windows`` 对一坨纯文本做等长窗口，切点由字符位置决定，于是
    1) 章节标题经常落在一片的中段或上一片末尾，片段开头没有章节线索；
    2) 表格被从中间切断，行列关系散落在两片里；
    3) 公式与它解释的那句话被切开。
    MinerU 已经把结构解析出来了（sections / table_body / equations），
    这里按结构切，而不是按字符位置切。

    三条规则：
    - **表格整块不切**：表格的价值在行列关系，切开就只剩下数字串。
      只有超过 ``MAX_BLOCK_CHARS`` 的巨型表才退化为按行切，且每片都重复
      题注，保证任何一片都能被「表 2」这种问法找回。
    - **标题进正文首行**：见 ``_heading_line``。
    - **公式跟上下文走**：公式单独成片没有检索价值（LaTeX 词面匹配不上
      自然语言问题），所以并进当前章节的正文，跟着它前后的解释一起走。

    ``blocks`` 每项形如
    ``{"kind": "heading"|"text"|"table"|"equation", "text": str,
       "page": int|None, "level": int}``。
    返回 ``[(text, page, heading), ...]``：heading 是这一片所属的章节名，
    供调用方决定要不要额外记进元数据。
    """
    pieces = []          # [(text, page, heading)]
    buffer = []          # 攒着的正文行
    buffer_page = None
    buffer_heading = ""

    def flush():
        """把攒着的正文吐成一到多片，每片都带上所属章节标题。"""
        nonlocal buffer, buffer_page
        if not buffer:
            return
        body = "\n".join(buffer).strip()
        # 页号先存下来。这里绝不能读循环变量 ``page``：flush 会在遇到
        # 下一个 heading / table 时触发，那一刻 ``page`` 已经是**新块**的
        # 页码，会把上一章正文错标成下一章的页，引用定位整个偏一页。
        page = buffer_page
        buffer = []
        buffer_page = None
        if not body:
            return
        header = _heading_line(buffer_heading)
        for piece in _split_oversized(body, size, overlap):
            # 每个切片都重复一次标题。只给第一片加的话，第二节之后的所有
            # 片段又变回「无头无尾的正文」——正是这次要修的问题。
            pieces.append(("\n".join(part for part in (header, piece) if part),
                           page, buffer_heading))

    for block in blocks or []:
        if not isinstance(block, dict):
            continue
        kind = (block.get("kind") or "text").lower()
        text = (block.get("text") or "").strip()
        page = block.get("page") or None

        if kind == "heading":
            flush()
            buffer_heading = _heading_line(text)
            continue

        if kind == "table":
            # 表格前面攒的正文先落地。否则这张表会被挂到上一章的尾巴上，
            # 问「表 2 说什么」时片段首行写的是上一章的名字，章节分给错。
            flush()
            if not text:
                continue
            caption = " ".join((block.get("caption") or "").split())
            header = _heading_line(buffer_heading)
            for piece in _split_oversized(text, size, overlap):
                # 题注并进片里：`Table 2:` 是最强的检索锚点，只放在元数据
                # 里就永远匹配不到「表 2 比 BM25 高多少」这种问法。
                # 已经含着就不重复拼，否则会得到「Table 2: ... Table 2: ...」
                # ——mineru_parse 构造块时通常已经把题注写在 text 开头了。
                body = piece if (not caption or caption in piece) else caption + "\n" + piece
                pieces.append(("\n".join(part for part in (header, body) if part),
                               page, buffer_heading))
            continue

        if kind == "equation":
            # 公式不单独成片：它没有可检索的自然语言，独立出去只会占掉
            # 一个名额。并进当前正文，跟着解释它的那句话一起走。
            # 上限按字符算而不是按条数：一篇方法论论文能有上百条公式，
            # 按条数限制会把一整节正文顶成纯 LaTeX 墙。
            if text and sum(len(part) for part in buffer) + len(text) <= size:
                buffer.append("Equation: " + text)
            continue

        if not text:
            continue
        if buffer_page is None:
            buffer_page = page
        buffer.append(text)
        # 用「累计长度 >= 预算」而不是「单块长度 == 预算」：单块就超预算时
        # 后者永远不触发，会一直攒到全文结束，切出一整条巨片。
        if sum(len(part) for part in buffer) >= size:
            flush()

    flush()
    return pieces
