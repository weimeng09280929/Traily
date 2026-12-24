"""Bounded lexical selection and verification for the existing guide context."""
from __future__ import annotations

import json
import logging
import os
import re
from collections import Counter
from typing import Optional

from core.knowledge.paper_text import TEXT_LABELS, preview_origin, text_windows
from core.workspace.evidence_refs import ref_id
from core.workspace.reading_coverage import asked_points, coverage_signals, covered_points, named_targets, procedural
from core.workspace.service import WorkspaceError

MAX_PAPERS = 6
MAX_PLAN_PAPERS = 12
PREVIEW_CHARS = 1600
EXCERPT_CHARS = 1300
TABLE_EXCERPT_CHARS = 2000
# 明确问到方法/实验/局限时，精准投放三段就够——多给反而稀释答案。
EXCERPTS_PER_PAPER = 3
# 泛问（「这篇讲了什么」「某某术语」）没有明确落点，需要铺开论文骨架：
# 摘要、方法、结果、结论各来一段，用户才不会只看到零散几句，误以为
# 系统没读到正文。这个上限只对泛问生效，不影响精准问法。
EXCERPTS_PER_PAPER_BROAD = 6
# 整个请求里所有论文正文的总预算。旧值 12000 从来没有被用满过：单篇论文
# 实际只产出 3×1050 片段 + 1200 摘要 ≈ 4350 字符，瓶颈在段数而不在这里。
# 现在段数放开，这个池子才真的会被用到，所以同步抬高到 36000——
# 单篇能把方法、实验、结论完整骨架装进去，多篇仍按篇数均分。
PAPER_TEXT_CHARS = 36000
# 序列化后的完整输入上限（system + prompt），必须明显大于论文正文预算，
# 否则 fit_prompt 只能在「丢掉项目背景」和「截断证据」之间二选一。
# 路由模型的工作台上下文是 98304 token（config/tasks.yaml 的 full_paper_reading）。
# 64000 字符即使按纯中文最坏折算（≈1 字 1 token）也只有 6.4 万 token，
# 加上 8192 输出仍在额度内；学术英文 1 token≈4 字符，实际占用远低于此。
INPUT_CHARS = 64000

_INTENTS = {
    "limitations": ("局限", "限制", "不足", "适用范围", "研究缺口", "没有研究", "没研究",
                    "缺陷", "缺点", "短板", "不适用", "边界条件", "失效", "风险", "鲁棒",
                    "research gap", "limitation", "caveat", "threats to validity", "not generalize",
                    "weakness", "shortcoming", "drawback", "fail", "future work"),
    "experiments": ("实验", "结果", "对照", "基线", "评价", "数据集", "指标", "命中率", "分母", "分子",
                    "准确率", "召回", "性能", "提升", "消融", "超参", "学习率", "训练集",
                    "experiment", "result", "baseline", "evaluation", "ablation", "accuracy",
                    "denominator", "metric", "precision", "recall", "f1", "hyperparameter",
                    "benchmark", "performance", "improve"),
    "method": ("方法", "步骤", "算法", "输入", "输出", "原理", "重排", "再排序", "编码方式", "相似度",
               "流程", "架构", "训练", "实现", "设计", "模块", "机制", "怎么算", "如何计算", "细节",
               "method", "algorithm", "procedure", "pipeline", "input", "output", "rerank", "re-rank",
               "architecture", "training", "implementation", "mechanism", "module", "design",
               "workflow", "how it works"),
    "overview": ("主要研究", "研究什么", "贡献", "目的", "这篇讲了什么", "讲什么", "说什么",
                 "大概内容", "总结", "概括", "梳理", "核心思想", "创新点", "有什么",
                 "contribution", "objective", "introduction", "research question",
                 "summarize", "overview", "what is this", "main idea"),
}
_FOCUS = re.compile(r"\b(?:only|just)\s+(?:read|look at|use|focus on)\s+(?:this|the selected)\s+(?:paper|article)\b|(?<!不)(?:只|仅)(?:想|需|需要)?(?:看|读|阅读|分析|解释|讨论|用|参考|基于|讲)(?:一下|一篇|所选|当前)?(?:这|此|该)(?:一)?(?:篇|份)(?:论文|文章|文献)?|(?<!不)(?:只|仅)看一篇", re.I)
_DIRECT_FOCUS = re.compile(r"\b(?:only|just)\s+(?:read|look at|use|focus on)\s+|(?<!不)(?:只|仅)(?:想|需要|需)?(?:阅读|读|看|分析|参考|基于|使用|用)", re.I)
_SWITCH_PAPER = re.compile(r"换(?:成|到|读|看)|改(?:读|看)|\bswitch (?:to|papers?)\b", re.I)
_DOI = re.compile(r"(?<![\w.])10\.\d{4,9}/[-._;()/:a-z0-9]+", re.I | re.ASCII)
_TITLE = re.compile(r"《([^》]+)》")
_QUOTED_TARGET = re.compile(r'^[“"「]([^”"」]+)[”"」]')
_TITLE_LIKE = re.compile(r"^[A-Z][a-zA-Z0-9-]+(?:\s+[A-Z][a-zA-Z0-9-]+)+\b")
_QUALIFIER = re.compile(r"\b(?:not|no|only|unless|except|however|cannot|without|limited)\b|不适用|仅限|不包括|没有|不能|除非|但", re.I)
_STOP = set("这篇 论文 文献 请问 请你 解释 什么 如何 怎样 怎么 帮我 哪些 说明 是否 研究 看看 看下 paper this that the and how what does only with please explain".split())
_CUE_WORDS = {word for words in _INTENTS.values() for word in words}
_REMOVE_ZH = sorted((word for word in _STOP | _CUE_WORDS if not word.isascii()), key=lambda word:(-len(word),word))
_TABLE = re.compile(r"(?:表\s*|\btable\s+)(\d+(?:\.\d+)*)(?![\d.])", re.I)
_TABLE_CAPTION = re.compile(r"^\s*(?:表\s*|table\s+)\d+(?:\.\d+)*\s*[:：]", re.I | re.M)
_TABLE_ROWS = re.compile(r"(?m)^[^\n]*(?:\d+\.\d+[^\S\n]*){3,}")
_RESULT_QUALIFIER = re.compile(
    r"\b(?:exception|however|we observe|compared (?:with|to)|worse than|similar (?:or|to)|whereas)\b"
    r"|例外|相比|观察到|在.{0,12}条件下", re.I,
)
_SECTION = re.compile(r"(?:§\s*|\bsection\s+|第\s*)(\d+(?:\.\d+)+)(?![\d.])", re.I)
_METHOD_ROLES = (
    re.compile(r"\b(?:given (?:a|an|the)|takes? as input|encod(?:e|es|er|ing)|input (?:is|consists))\b|输入为|以.+为输入", re.I),
    re.compile(r"\b(?:candidate generation|first stage|first pass|builds? an index|coarse search)\b|初步筛选|构建索引|第一阶段", re.I),
    re.compile(r"\b(?:re[- ]?rank(?:ing|s)?|second stage|second pass|inference|post[- ]?processing|compute[sd]? (?:the )?similarit|(?:dot|inner) product|forward pass|(?:independently|randomly) sampled)\w*\b|重排|第二阶段|推理过程", re.I),
    re.compile(r"\b(?:returns?|outputs?|resulting (?:list|set)|subsequently processed)\b|输出为|返回", re.I),
)
_METHOD_HEADING = re.compile(r"(?m)^\s*\d+(?:\.\d+)*\s+(?:model|method\w*|inference|(?:passage )?retrieval|candidate|re[- ]?rank\w*|algorithm|\w+[- ]stage|training|unsupervised|self-supervised|data (?:construction|preparation))\b", re.I)
_METHOD_SEQUENCE = re.compile(r"\b(?:then (?:we )?re[- ]?rank|we then |two[- ]stage|first stage|second stage|followed by)\b|第一阶段|第二阶段", re.I)
_METHOD_SCORE = re.compile(r"\b(?:dot|inner)\s+product\b|相似度计算", re.I)
_METHOD_EXECUTION = re.compile(r"\bat run[- ]?time\b|\bduring (?:retrieval|inference)\b|检索时|推理时", re.I)
# 骨架窗口的打分。必须严格大于 0（否则主循环的「零分即停」会把它跳过），
# 又必须明显小于任意一次真实词面命中（token 命中就有 4 分），保证骨架
# 只填空位、不顶掉真正相关的段落。
SKELETON_SCORE = 1
# _score(r) 里章节命中给的分值。低于这个分数的「命中」只是泛词偶合，
# 不足以证明片段真的落在用户想看的章节里，此时仍需要骨架兜底。
SECTION_HIT_SCORE = 10
logger = logging.getLogger(__name__)


def _rerank_adjust(query_text, pieces):
    """用重排模型给候选窗口补一个「语义相关度」微调项，返回 {下标: 加分}。

    为什么是微调而不是重排：``provided_paper`` 里有多处按分数重新排序
    （骨架并入、方法小节加分、要点补充各一次），直接改 ``pieces`` 的顺序会
    被后面的排序覆盖掉。把重排结果折算成一个小的分差，让它参与每一处
    排序，才是真正生效的接法。

    分差必须小到不能翻越结构化信号（章节命中 10 分）。重排模型擅长的是
    「同样都是词面命中，哪一段真的在回答这个问题」，不擅长替代章节结构——
    让它压过 SECTION_HIT_SCORE，就会出现「语义上很像但不在目标章节」的
    零散段落挤掉整节首段的退化。0~2 分的区间足够在相近候选间排序，
    又不会动摇骨架。

    取不到模型或调用失败时返回空字典，所有排序退化为改造前的行为。
    """
    if os.environ.get("SRA_RERANK_DISABLE") == "1" or len(pieces) < 3:
        return {}
    try:
        from core.knowledge.rerank import Reranker

        client = Reranker.from_env()
        if client is None:
            return {}
        texts = [chunk.text[first:last] for _, chunk, first, last in pieces]
        # top_n 只要头部几条：加分名额本来就只有 8 个，让上游把几百条
        # 候选全部打分既慢又贵，而尾部的分数我们也用不上。
        ranked = client.rerank(query_text, texts, top_n=min(8, len(texts)))
    except Exception as exc:  # 增强项不能让检索挂掉
        logger.warning("重排不可用，保留词面排序：%s", exc)
        return {}
    if not ranked:
        return {}
    # 只给重排分数最高的那几条加分：它们的语义相关度是模型明确判定的，
    # 后面的分数差距小、噪声大，加分反而会把噪声抬进来。
    top = ranked[0].score or 1.0
    return {
        item.index: 2.0 * (item.score / top)
        for item in ranked[:8]
        if 0 <= item.index < len(pieces) and top > 0
    }



# 每种意图在正文里对应的章节标题线索。用户问「方法怎样工作」时，
# 「方法」被当作意图词从检索词里去掉，正文里也几乎不会出现「方法」二字，
# 真正承载答案的地方是「3 Model」「3.1 Method」这样的标题。这张表让打分
# 能认出「这个片段处在该意图该看的章节里」，而不只是做词面匹配。
# 词形按 casefold 后比较，英文一律小写。
_SECTION_HINTS = {
    "method": ("method", "methods", "methodology", "approach", "model",
               "architecture", "algorithm", "framework", "implementation",
               "procedure", "pipeline",
               # 论文里方法章常被命名成具体系统的名字，标题里根本没有
               # 「method」二字（如「3 Dense Passage Retriever」）。下面这些
               # 是这类命名的高频词，命中就当作方法章。
               # 「overview」单独列在这里：方法章第一节常叫 3.1 Overview，
               # 标题里没有任何方法词，偏偏是最该先读的那节。
               "overview", "retriever", "encoder", "network", "module", "system",
               "design", "formulation", "objective", "loss", "preliminar",
               # 「training」放在最后单独注释：它既能是方法小节（3.2 Training），
               # 也是实验章常见小节（5.2 Ablation Study on Model Training）。
               # 留在这里是为了不丢召回，但排序时不该让它压过 Overview——
               # 用户问「方法怎样工作」，先要架构概览，训练细节在其次。
               "training",
               "背景", "方法", "模型", "算法", "框架"),
    "experiments": ("experiment", "experiments", "evaluation", "results",
                    "result", "analysis", "ablation", "benchmark", "setup",
                    "实验", "评估", "结果", "分析", "消融"),
    "limitations": ("limitation", "limitations", "discussion", "conclusion",
                    "conclusions", "future work", "threats", "caveat",
                    "局限", "讨论", "结论", "展望"),
    "overview": ("abstract", "introduction", "contribution", "contributions",
                 "related work", "background", "摘要", "引言", "背景"),
}
# 论文骨架的章节标题。泛问（「这篇讲了什么」）时用它把各章节的首段都铺出来，
# 否则打分只在少数几处非零，遇到零分段就停下，用户看到的永远是开头那几句。
_SKELETON = re.compile(
    r"(?m)^[ \t]*(?:(?:\d+(?:\.\d+)*\.?|[IVX]{1,4}\.)[ \t]*)?"
    r"(?:abstract|introduction|related[ \t]+work|background|preliminar\w+|"
    r"methods?|methodology|approach|model|architecture|"
    r"experiments?|evaluation|results?|findings|analysis|ablations?|"
    r"discussion|conclusions?|limitations?|future[ \t]+work)\b"
    r"|^[ \t]*(?:(?:\d+(?:\.\d+)*\.?|[一二三四五六七八九十]+)[、.．]?[ \t]*)"
    r"(?:摘要|引言|绪论|前言|相关工作|研究背景|背景|"
    r"方法|模型|算法|框架|实验|评估|结果|分析|消融|讨论|结论|局限|总结)",
    re.I,
)
# 编号标题行：`3 Model`、`3.2 Model Architecture`、`4.1 Results`。
# 只要求「行首是章节号 + 至少一个字母」，标题词本身不限定——
# 论文章节名千奇百怪，靠词表永远列不全。
_NUMBERED_HEADING = re.compile(
    r"(?m)^[ \t]*(?:\d{1,2}(?:\.\d{1,2}){0,3})\.?[ \t]+[A-Z][^\n]{0,58}$"
)
# 标题行判定：PDF 抽取会把表格首行、正文折行也顶到行首，只靠 _SKELETON
# 会把「Model Top 1 Top 20」当成 3 Model 章节。标题必须短、词少、数字少、
# 不以连字符或功能词收尾。
_TITLE_TAIL = frozenset({"of", "the", "a", "an", "and", "or", "to", "in", "on",
                         "with", "for", "is", "are", "was", "were", "that", "this", "by"})


def skeleton_spans(chunks, limit, intent=None):
    """One window per distinct section, in reading order.

    窗口从标题行开始，模型拿到的片段自带「4 Experiments」这样的章节线索，
    比给一段无头无尾的正文更容易定位。同名章节只取第一次出现的位置。

    两个来源合并：_SKELETON 认常见章节词（Abstract/Method/Conclusion），
    _NUMBERED_HEADING 认「编号 + 任意短标题」（3 Dense Passage Retriever）。
    只用前者会漏掉大量自定义章节名；只用后者会把表格编号行也当标题。

    顺序按 intent 调整：问「局限」时把 Conclusion/Discussion 排前面，
    问「方法」时把 Method/Model 排前面。文档顺序对「讲了什么」是对的，
    对具体意图就不对了——结论章节在最后一页，按顺序铺永远轮不到它。
    """
    # 标题落在 chunk 末尾时，从它起窗只能拿到一两行，凑不成片段。
    # 这种窗口挂着章节分进入候选，却白白占掉一个名额：问「表 1 里第一条
    # 和前二十条有什么区别」时，「4.1 Results」那个 105 字的窗口会先被
    # 选中，装有表格数字和比较结论的相邻片段反而挤不进来。
    # 章节正文本身一定在下一片里（下一片自己会产出以该标题起窗的窗口，
    # 或者它的开头就是这个标题的续文），丢掉这个碎窗口不会丢信息。
    #
    # 这一步必须在「按章节名去重」之前做。去重键是章节标题，而同一个标题
    # 常在两片里各出现一次：上一片末尾是标题本身（只能拿到几十字），下一片
    # 开头才是这一节真正的正文。先减长度再去重，留下的才是长的那个；
    # 顺序反了的话，碎片先登记了标题，正文那份就被当成重复丢弃。
    floor = EXCERPT_CHARS // 4

    def _collect(entries):
        kept, seen = [], set()
        for label, chunk, offset, end in entries:
            if end - offset < floor or label in seen:
                continue
            seen.add(label)
            kept.append((label, chunk, offset, end))
        return kept

    picks = _collect(
        [(label, chunk, offset, min(offset + EXCERPT_CHARS, len(chunk.text)))
         for chunk in chunks
         for offset, label in _heading_labels(chunk.text)]
        + [(label, chunk, offset, min(offset + EXCERPT_CHARS, len(chunk.text)))
           for chunk, offset, label in _numbered_headings(chunks)]
    )
    picks.sort(key=lambda item: (item[1].chunk_index, item[2]))
    if intent and intent in _SECTION_HINTS:
        hints = _SECTION_HINTS[intent]
        # 排序目标：让「目标是目标章节」的排在前面，其余保持文档顺序。
        #
        # 不用「提示词在表里的位置」当强度——实测它会挑出
        # 「5.2 Ablation Study on Model Training」而不是「3.1 Overview」：
        # 前者同时含 model 和 training 两个词，随便取哪个下标都比 overview
        # 靠前，但它其实是实验章的小节。词表顺序表达不了章节层级。
        #
        # 更可靠的信号是「章节编号在同级里的先后」，以及「标题越短越像
        # 主章节」：3.1 Overview 是方法章第一节，排在 5.2 之后一定错。
        def rank(item):
            label, chunk, offset, _ = item
            hit = any(h in label for h in hints)
            # 章节号越「表层」越可能是主章节：`3` 比 `5.2` 更像骨架。
            # 这里取路径深度和首段编号，用于同分时保持阅读顺序。
            number = re.match(r"\s*\d+(?:\.\d+)*", chunk.text[offset:offset + 16])
            depth = number.group(0).count(".") if number else 9
            # 问结果时，「4.1 Results」比「4 Experiments」更该排在前面。
            #
            # 主章节标题往往只是一层壳：BPR 的「4 Experiments」下面是数据集
            # 和训练细节，「4.1 Results」才开始讲主结果表。按 depth 升序排，
            # 壳排在小节前面，名额被它占掉，真正写着「只看第一条和前二十条
            # 差多少」的那一节反而挤不进来。
            # 所以带 results / ablation / analysis 这类「结论型」词的小节，
            # 给它一个比主章节更高的优先级。
            if intent == "experiments" and re.search(
                r"\b(?:results?|ablations?|analysis|comparisons?|findings)\b", label
            ):
                depth = -1
            return (not hit, depth, chunk.chunk_index, offset)
        picks.sort(key=rank)
    if intent in ("terms", "overview", None) and len(picks) > limit:
        # 泛问必须覆盖全文，不能只截取前几个，也不能纯等距抽样。
        #
        # 按文档顺序取前 N 个，在真实论文上总是落在前半篇：BPR 取 6 个是
        # Abstract / Introduction / 3 Model / 3.1 / 3.2 / 3.3，实验章和
        # 结论一个字都进不来。用户问「这篇讲了什么」，模型只能说清楚方法和
        # 背景，问到效果就露怯——看起来像「只读了摘要」。
        # 但纯等距抽样同样会漏：中间那几个点碰巧全落在方法章的小节上，
        # 实验结果照样缺席。
        #
        # 这里改成「主干章节保底 + 其余按文档顺序」：摘要、方法、实验、
        # 结论四类各保一个，剩下的名额按文档顺序补。一篇论文的概览就是
        # 这四件事，缺了实验等于没回答「做了什么、效果如何」。
        spine = (
            ("abstract", "introduction", "title"),
            ("method", "methods", "methodology", "approach", "model",
             "architecture", "algorithm", "framework", "system", "implementation"),
            ("experiment", "experiments", "evaluation", "results", "result",
             "analysis", "ablation", "benchmark", "setup"),
            ("conclusion", "conclusions", "discussion", "limitations",
             "future work", "summary"),
        )
        chosen, used = [], set()
        for group in spine:
            pick = next((i for i, item in enumerate(picks)
                         if i not in used and any(g in item[0] for g in group)), None)
            if pick is not None and len(chosen) < limit:
                used.add(pick)
                chosen.append(picks[pick])
        for index, item in enumerate(picks):
            if len(chosen) >= limit:
                break
            if index not in used:
                used.add(index)
                chosen.append(item)
        picks = sorted(chosen, key=lambda item: (item[1].chunk_index, item[2]))
    return picks[:limit]


def _heading_labels(text):
    """Return (offset, label) for lines that are plausibly section headings."""
    for match in _SKELETON.finditer(text):
        start = match.start()
        end = text.find("\n", start)
        end = len(text) if end < 0 else end
        title = text[start:end].strip()
        if not title or len(title) > 60:
            continue
        words = title.split()
        if len(words) > 6 or sum(ch.isdigit() for ch in title) > 1:
            continue
        if title.endswith(("-", ",", ";", ":", "(", "of", "and", "the", "with")):
            continue
        if words and words[-1].strip(".,;:").casefold() in _TITLE_TAIL:
            continue
        # 去掉章节编号后再比。编号可能是 `3`、`3.2`、也可能是罗马数字
        # `IV.` / `IV `，但它们后面必须跟分隔符（点号或空白）才算编号：
        # `Introduction` 的首字母 I 恰好是罗马数字字符，不带分隔符的剥离
        # 会把它啃掉，得到 `ntroduction`——和 _SECTION_HINTS 里的
        # "introduction" 永远对不上，问「这篇讲了什么」时引言章节就此失联。
        # 罗马数字后面若紧跟小写字母（IVx、Viii），那是单词而不是编号，
        # 因此要求 `[IVX]` 之后必须是行尾、点号或空白。
        label = re.sub(
            r"^(?:(?:\d+(?:\.\d+)*\.?|[IVX]{1,4}\.)\s*|\d+\s+|[IVX]{1,4}\s+)",
            "", title,
        ).strip().casefold()
        if label:
            yield start, label


def _numbered_headings(chunks):
    """编号章节标题，不限定标题词。

    _SKELETON 只认 abstract/method/conclusion 这类常见词，但论文里大量章节
    叫「3 Dense Passage Retriever」「4 Training」这种自定义名字——按词表
    永远抓不到，于是问「方法」时只能靠零散词面命中，选出三段无关半句。
    这里改为认「编号 + 短标题行」的结构：章节号是论文最稳定的结构线索。

    标题常常正好落在 chunk 边界上（上一片以「3 Dense Passage」结尾，
    下一片从「Retriever (DPR)」开始），单看一片会把它撕成两半。
    因此这里按 chunk 顺序把相邻两片拼起来再找，找到后用偏移量折算回
    「从哪一片的哪个位置起窗」——只要拼接后的标题完整，起窗位置就有效。
    """
    for index, chunk in enumerate(chunks):
        # 拼上下一片：标题跨边界时只有拼接后才完整。上限 200 字足够覆盖
        # 一个标题行，又不会把大片正文拖进来造成误判。
        following = chunks[index + 1].text[:200] if index + 1 < len(chunks) else ""
        joined = chunk.text + "\n" + following
        for match in _NUMBERED_HEADING.finditer(joined):
            title = match.group(0).strip()
            if len(title) > 60 or sum(ch.isdigit() for ch in title) > 4:
                continue
            words = title.split()
            if len(words) < 2 or len(words) > 7:
                continue
            # 括号内的缩写是章节名的常见写法（3 Dense Passage Retriever (DPR)），
            # 不能因为以 ( 或 ) 收尾就丢掉。只排除明显被截断的开口括号。
            if title.endswith("(") or title.count("(") != title.count(")"):
                continue
            if sum(ch.isdigit() for ch in title) > len(title) // 3:
                continue
            label = re.sub(r"^[\d.\s]+", "", title).strip().casefold()
            if not label:
                continue
            # 起点落在本片之外说明这是下一片的标题，下一轮会自己处理。
            if match.start() >= len(chunk.text):
                continue
            yield chunk, match.start(), label
_NATURAL_METHOD = re.compile(
    r"(?:怎么|怎样|如何).{0,22}(?:形成|构造|产生|生成|得到|配对|筛|选取|计算|转换|匹配|工作|训练|采样)"
    r"|(?:样本|候选|表示|训练数据|信号|分数).{0,12}(?:哪里来|从哪来|哪来的|如何来)"
    r"|\bhow\b.{0,65}\b(?:construct|form|build|sample|generate|encode|select|train|work)\w*\b", re.I,
)
_NATURAL_RESULT = re.compile(
    r"(?:哪(?:个|种|组)更[好快高低]|差多少|高多少|低多少|各是多少|比.{0,15}更[好快高低]|去掉.{0,14}(?:会怎样|变化))"
    r"|\b(?:by how much|which (?:one |method )?(?:performs better|is faster)|how much (?:higher|lower))\b", re.I,
)
_DEFINITION = re.compile(r"指的是什么|怎么定义|什么算|是什么意思|\bwhat (?:counts as|does .{1,40} mean)\b", re.I)
_FACETS = (
    ("正样本构造", r"正(?:样本|例|对)|\bpositive (?:pairs?|instances?|examples?|samples?)\b",
     r"positive (?:pairs?|instances?|examples?|samples?).{0,30}(?:take|form|construct|generate|consist)|(?:form|construct|generate|take).{0,45}(?:as|the) positive|identical positive pairs|predicts? (?:the )?input .{0,35} itself|two (?:forward|views)|正(?:样本|例|对).{0,12}(?:构造|形成|来自)"),
    ("负样本来源", r"负(?:样本|例|对)|\bnegative (?:pairs?|instances?|examples?|samples?)\b",
     r"in[- ]batch negatives?|negatives? (?:are|come|from|sampled|drawn)|(?:use|sample|draw|take)\w* .{0,55}(?:as negatives?|negative (?:pairs?|examples?|samples?))|负(?:样本|例).{0,15}(?:来自|取自|采样)"),
    ("候选来源", r"候选.{0,10}(?:哪|怎么|怎样|如何)|(?:怎么|怎样|如何).{0,8}(?:筛出|挑出|得到候选)|\bhow\b.{0,45}\bcandidates?\b",
     r"(?:select|obtain|generate|retrieve)\w* .{0,40}candidates?|candidate generation|候选.{0,12}(?:筛选|生成|来自)"),
)
_FACET_RULES = [(label, re.compile(question, re.I), re.compile(source, re.I))
                for label, question, source in _FACETS]
_READING_REGIMES = (
    (re.compile(r"无监督|\bunsupervised\b", re.I), re.compile(r"\bunsupervised\b|无监督", re.I)),
    (re.compile(r"自监督|\bself[- ]supervised\b", re.I), re.compile(r"\bself[- ]supervised\b|自监督", re.I)),
)
_METRIC_DEFINITION = re.compile(
    r"(?:recall|retrieval accuracy|hit rate|precision)[\s-]*(?:\(\s*(?:the )?(?:percentage|fraction|proportion)|,\s*which is (?:the )?(?:percentage|fraction|proportion))"
    r"|(?:指标|命中率|准确率|召回率)(?:是指|定义为|计算为)", re.I
)
_QUERY_RATIO = re.compile(r"(?:fraction|proportion|percentage) of (?:ques(?:-\s*)?tions|queries)\b", re.I)
_PASSAGE_RATIO = re.compile(
    r"(?:fraction|proportion|percentage) of (?:(?:top\s*[\d/]+\s+)?retrieved\s+passages|positive passages in the top)",
    re.I,
)
_LAYOUT = re.compile(r"(?<=[A-Za-z])-[ \t]*\r?\n[ \t]*(?=[A-Za-z0-9])|\s+|.", re.S)
# 片段里的候选标题行：行首一到两个词（可带编号），用来判断这个窗口是不是
# 正好落在某一章的开头。限制在 80 字以内，PDF 正文折行不会这么短。
_HEADING_LINES = re.compile(r"(?m)^[^\n]{1,80}$")
# 标题式大写：每个实词首字母大写（Title Case）。正文折行续句通常全小写
# 或以小写词开头，用它把「Training」和「training schemes and the ...」分开。
_HEAD_IS_FRAGMENT = re.compile(
    # 典型断头：小写词开头（「ollow Cao et al.」）、右半括号开头、
    # 行首就是连字符续词。以大写字母、数字、中文或列表符号开头的一律
    # 当成正常句首——章节标题「2 Background」「3 Model」正是这种形态，
    # 不能误判成残句跳掉。
    r"^\s*(?:[a-z]|\)|\]|,|;|\.|\w*-\n)"
)
_TITLE_LIKE_WORDS = re.compile(r"\b[A-Z][a-z]")
_LIGATURES = str.maketrans({"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl"})
_COMPARISON_CUES = (
    (r"\babstract\b", r"our (?:goal|contribution|aim)|we (?:present|propose|introduce)"),
    (r"\b(?:labeled dataset|manually annotated)\b",
     r"\b(?:data collection|we (?:collected|crawled))\b",
     r"\b(?:dataset|corpus|annotators|samples)\b"),
    (r"\b(?:hierarchy of classifiers|for each segment|selects? a (?:practice )?category)\b",
     r"\b(?:annotation tool|text spans|training procedure|system architecture)\b",
     r"\b(?:methodology|procedure|annotation scheme|pipeline|architecture|classifiers?)\b"),
    (r"\b(?:testing set|test set|held.out|for testing)\b", r"\bfor training\b",
     r"\b(?:agreement|precision|recall|accuracy|f1)\b"),
)



def _readable(text):
    """片段是否含有可供模型阅读的正文。

    PDF 抽取会把公式编号、页码、表格数字碎片单独切出来，形成「6771」
    「0.42 0.51 0.63」这种整段几乎全是数字的窗口。它们的词面命中率很高
    （问题里的数字能直接撞上），但没有任何语义，模型拿到只能复述数字。
    判据取「字母或汉字占非空白字符的比例」，低于一半就当噪声。
    """
    stripped = "".join(text.split())
    if not stripped:
        return False
    letters = sum(1 for ch in stripped if ch.isalpha())
    return letters * 2 >= len(stripped)


def _segment_windows(text, size, *, overlap=0):
    """按「段落 / 句子」边界切窗口，替代 text_windows 的固定步长切法。

    为什么不直接用 text_windows：它的起点是「上一次终点 - overlap」算出来的，
    与句子和段落无关。实测真实 PDF 上会切出「ollow Cao et al. (2017) to」
    「endent」这类断头半句，模型既不知道上下文，用户也会觉得系统没读通。

    做法：先收集所有可信的段落边界（空行、中英文句末标点、章节标题行），
    再沿边界把文本聚成接近 size 的块。每块落在一个边界上，因此天然是
    完整句子开头。

    边界稀疏时（整页公式、无标点的长表格）退回固定步长，保证一定切得出窗口。
    """
    if not text:
        return []
    bounds = {0, len(text)}
    for match in re.finditer(r"\n[ \t]*\n|[。！？；\n]|(?<=[.!?])[\"'”’]?\s", text):
        # 页码行（「102\n」）后面的换行不是句子边界：PDF 抽取会把页码顶到
        # 正文前面，把它当边界会切出一个只有「102」的窗口，既无内容又占名额。
        if match.group(0) == "\n" and re.fullmatch(r"\s*\d{1,5}", text[:match.start()].rsplit("\n", 1)[-1]):
            continue
        bounds.add(match.end())
    for match in _SKELETON.finditer(text):
        bounds.add(match.start())
    # 整段短于一个窗口时整段返回，不按句子切。
    # 试过按句切：短摘要能逐句精准命中，但会打破既有约定——只有一个
    # chunk 的短正文（整页方法说明、单页小节）历来整体作为一个片段提供，
    # 上层按「excerpts[0] == 原文」校验引用与证据归属，切开就对不上了。
    # 长文本（>1300 字）仍是句子级切窗，那里才是碎片伤的现场。
    if len(text) <= size:
        return [(0, len(text))] if text.strip() else []
    ordered = sorted(bounds)
    windows, start = [], 0
    # 断头半句只在「这一块的起点不是句子边界」时才会出现，而每一块的起点
    # 都是上面从 ordered 里挑出来的边界（第一块除外），所以后面对每个窗口
    # 再跳纯属自找麻烦——那会把「2 Background」这样的章节标题也当成残句
    # 跳掉，恰恰毁掉章节信号。这里只在最开头判断一次。
    if _HEAD_IS_FRAGMENT.match(text[:240]):
        head = next((b for b in ordered if 0 < b < len(text) and b <= 240), None)
        if head is not None and head < len(text) // 2:
            start = head
    while start < len(text):
        # 优先取「落在 size 上限内的最后一个边界」，这样窗口尽量装满；
        # 没有可用边界（间距超过 size）就按 size 硬切。
        end = max((b for b in ordered if start < b <= start + size), default=None)
        if end is None:
            end = min(start + size, len(text))
        # 太短的窗口（只剩一行标题）没有信息量，往后并一段再算。
        if end - start < size // 3 and end < len(text):
            end = max((b for b in ordered if start < b <= start + size), default=end)
        # 剩下的尾巴不足半个窗口时，直接并进这一块，不再单独切一片。
        #
        # 不并的后果比「少一段」严重：末尾 300 字的碎尾巴与主窗口相比，
        # 每命中一个词的分母小得多，_score 会把「表 1」「4.1」这类点名词
        # 加权成压倒性高分，于是碎片先被选中、主窗口因重叠被拒——用户问
        # 「表 1 说只看第一条和前二十条有什么区别」，拿到的恰好是表尾那
        # 几行数字，正文里解释区别的「percentage of …」反而丢了。
        # 尾巴拼上来最多让窗口超出 size 百分之五十，比丢证据划算。
        if len(text) - end < size // 2:
            end = len(text)
        if text[start:end].strip():
            # 去掉窗口末尾的空白（换行、空格）。带着它们，窗口终点会比
            # 句末标点晚一两个字符，后续「这段是否已被覆盖」的判断就会
            # 认为多出来的那个空白也算覆盖，从而放弃补全前一句。
            trimmed = end
            while trimmed > start and text[trimmed - 1].isspace():
                trimmed -= 1
            if trimmed > start:
                windows.append((start, trimmed))
        if end >= len(text):
            break
        # 下一块的起点：优先退到 overlap 内最近的边界，让被切断的句子
        # 在下一块里还有一次完整出现的机会；退不到就直接从 end 继续。
        # 短文本按句切，不重叠——重叠只会让同一句出现两次。
        start = max((b for b in ordered if end - overlap <= b < end), default=end)
    return windows


def reading_query(text, purpose="orientation"):
    lower = text.casefold()
    tables, sections = _TABLE.findall(text), _SECTION.findall(text)
    # 意图判定取「命中词数最多」的那一类，而不是字典顺序第一个命中的。
    # 旧写法只要 experiments 表里任一词撞上就定型：「段落用什么表示？
    # 有交代存储精度吗」里「精度」把意图定成实验，可用户问的分明是方法
    # （还有「重排」「表示」）。按命中数比分，method 会以 2:1 胜出。
    # 平票时仍按字典顺序（limitations → experiments → method → overview），
    # 这个顺序是既有测试依赖的。
    scores = {name: sum(1 for w in words if w in lower) for name, words in _INTENTS.items()}
    best = max(scores.values(), default=0)
    intent = next((name for name, words in _INTENTS.items() if scores[name] == best), None) if best else None
    if tables:
        intent = "experiments"
    elif intent is None and _NATURAL_RESULT.search(text):
        intent = "experiments"
    elif intent is None and (_NATURAL_METHOD.search(text) or procedural(text)):
        intent = "method"
    elif (intent is None and _DEFINITION.search(text)
          and text.strip(" \t\r\n。？！?!") not in ("这是什么意思", "那是什么意思")):
        intent = "experiments" if re.search(r"命中|召回|准确率|\b(?:hit|recall|accuracy)\b", text, re.I) else "definition"
    elif intent is None:
        intent = {"method": "method", "comparison": "experiments"}.get(purpose, "terms")
    focus = tuple(dict.fromkeys(_normalized(w) for w in re.findall(r"[“\"「](.{2,100}?)[”\"」]", text)))
    cleaned = lower
    for word in _REMOVE_ZH:
        cleaned = cleaned.replace(word, " ")
    terms = re.findall(r"[a-z0-9][a-z0-9_-]{2,}|[\u3400-\u9fff]+", cleaned)
    tokens = []
    for term in terms:
        if term.isascii():
            if term not in _STOP | _CUE_WORDS:
                tokens.append(term)
        else:
            tokens.extend(term[i:i+2] for i in range(len(term)-1))
    # 章节提示不放进返回值：既有调用点按 5 元组解包，多一个元素会让
    # guide.py 全部报错。改由 _score 按 intent 查同一张表，效果等价。
    return intent, tuple(dict.fromkeys(tokens))[:80], focus, tables, sections


def _score(text, query):
    intent, tokens, focus, tables, sections = query
    folded = text.casefold()
    terms = _INTENTS.get(intent, ())
    # Heading evidence comes from the actual text. Storage order isn't a section label.
    first = folded.lstrip().split("\n", 1)[0]
    heading = first if len(first) <= 100 else ""
    words = set(re.findall(r"[a-z0-9_-]+", folded))
    heading_words = set(re.findall(r"[a-z0-9_-]+", heading))
    def contains(term, value, word_set):
        if not term.isascii() or " " in term:
            return term in value
        return term in word_set or term+"s" in word_set
    table_hits = set(_TABLE.findall(folded)) if tables else set()
    focus_text = _normalized(folded) if focus else ""
    definition = intent == "definition" and re.search(
        r"\b(?:defined as|refers to|denotes|we define)\b|定义为|指的是", folded)
    # 章节命中只认「标题位置」：片段开头那行，或任意一行以章节词开头。
    # 正文里随手提一句 method 不能算，否则整个方法章都会跟着加分，区分度归零。
    hints = _SECTION_HINTS.get(intent, ())
    section_hit = 0
    if hints:
        for raw_line in _HEADING_LINES.findall(text)[:6]:
            line = raw_line.casefold()
            label = re.sub(r"^[\d.\sivx、．]+", "", line.strip()).casefold()
            if not label or not any(
                label == h or label.startswith(h + " ") or label.startswith(h + ":")
                or label.startswith(h + "s ")
                for h in hints
            ):
                continue
            # 「Model Top 1 Top 20 Top 100」这类表格首行也会以章节词开头，
            # 但它后面跟着一串数字或指标名，不是标题。真正的标题后面接的是
            # 正常的说明性词（Model Architecture / Methods / Experimental Setup）。
            rest = label.split(" ", 1)[1] if " " in label else ""
            if sum(ch.isdigit() or ch in ".%" for ch in rest) >= 3:
                continue
            if len(rest.split()) >= 4 and sum(ch.isdigit() for ch in rest) >= 2:
                continue
            # 折行续句不是标题。判据：真正的标题行是「干净的短行」。
            # 先去掉开头的章节编号（3.2 里的点号不算句中标点），再看剩余部分
            # 有没有句中标点：标题「3.2 Model Architecture」干净，而 PDF
            # 折行的正文行几乎总带逗号或句号（「model performance. As a
            # result, accuracy consis-」）。
            body = re.sub(r"^[\d.]+\s*", "", line).strip()
            if any(mark in body for mark in (".", ",", ";", "。", "，", "；")):
                continue
            if len(body.split()) > 5:
                continue
            if not _TITLE_LIKE_WORDS.search(raw_line):
                continue
            section_hit = 1
            break
    return (6 * bool(definition)
            + SECTION_HIT_SCORE * section_hit
            + sum(14 for term in focus if term in focus_text)
            + sum(16 for number in set(tables) & table_hits)
            + sum(18 for number in set(sections) if re.search(
                rf"(?m)^\s*{re.escape(number)}\s+[a-z\u3400-\u9fff]", folded))
            + sum(4 for term in tokens if contains(term, folded, words))
            + sum(2 + 3 * bool(heading and contains(term, heading, heading_words))
                  for term in terms if contains(term, folded, words)))


class PaperReadingTargetError(WorkspaceError):
    """A single-paper request was not accepted because its target is unresolved."""


def _title_key(text):
    return " ".join(text.casefold().split())


def _named_papers(papers, text):
    normalized = _title_key(text)
    matches = {}
    for paper in papers:
        title = _title_key(paper.title)
        if len(title) >= 2 and re.search(r"(?<![a-z0-9])" + re.escape(title) + r"(?![a-z0-9])", normalized):
            matches.setdefault(title, set()).add(paper.paper_id)
    return matches.values()


def _doi_key(text):
    doi = text.casefold().rstrip(".;:")
    while doi.endswith(")") and doi.count(")") > doi.count("("):
        doi = doi[:-1]
    return doi


def single_paper_target(papers, selected, text, *, pending_attachment=False):
    reference = _FOCUS.search(text)
    switch = _SWITCH_PAPER.search(text)
    focus = reference or _DIRECT_FOCUS.search(text) or switch
    demonstrative = text.strip(" \t\r\n。？！?!") in ("这篇", "这篇论文", "就这篇")
    if not focus and not demonstrative:
        return None
    tail = text[focus.end():].lstrip(" ，,：:") if focus else ""
    titles = _TITLE.findall(tail)
    if not titles and not reference and (quoted := _QUOTED_TARGET.match(tail)):
        titles = [quoted[1]]
    doi_keys = {_doi_key(match[0]) for match in _DOI.finditer(tail)}
    targets = [
        {p.paper_id for p in papers if _title_key(p.title) == _title_key(title)}
        for title in titles
    ]
    if not titles:
        targets.extend(_named_papers(papers, tail))
    targets.extend(
        {p.paper_id for p in papers if (stored := _DOI.search(p.doi or "")) and _doi_key(stored[0]) == doi}
        for doi in doi_keys
    )
    if targets:
        if any(not matches for matches in targets):
            raise PaperReadingTargetError("本轮指定的题名或 DOI 未匹配当前项目可用论文。请核对完整题名或 DOI，或改用已勾选的一篇。")
        candidates = set.intersection(*targets)
        if not candidates:
            raise PaperReadingTargetError("本轮指定的题名与 DOI 或多个来源不一致。请保留一个明确目标再发送。")
        if len(candidates) != 1:
            by_id = {p.paper_id: p for p in papers}
            originals = {by_id[pid].metadata.get("discovery_pdf_id") if
                         by_id[pid].metadata.get("bibliographic_only") else pid for pid in candidates}
            if len(originals) != 1 or not originals <= by_id.keys() or any(
                by_id[pid].metadata.get("bibliographic_only") for pid in originals
            ):
                raise PaperReadingTargetError("本轮指定的题名或 DOI 匹配多篇论文。请用唯一 DOI 区分，或只勾选一篇并改为「只看这篇」。")
            return next(pid for pid in candidates if by_id[pid].metadata.get("bibliographic_only"))
        return candidates.pop()
    if _TITLE_LIKE.match(tail) or re.match(r"doi\b|https?://doi\.org/|《", tail, re.I):
        raise PaperReadingTargetError("本轮指定的论文未匹配当前项目可用资料。请核对完整题名或 DOI。")
    if not reference and not demonstrative:
        # A direct read instruction or explicit DOI marker needs a resolvable
        # target. Generic requests such as “只看实验结果” are not paper selectors.
        if switch:
            if re.fullmatch(r"(?:这|此|该)(?:一)?篇(?:论文|文章|文献)?[。？！?!]?", tail.strip()) and len(set(selected)) == 1:
                return selected[0]
            raise PaperReadingTargetError("请指定要切换的论文题名或 DOI，或只勾选一篇。")
        if re.search(r"\bread\b|阅读|读$", focus[0], re.I):
            raise PaperReadingTargetError("本轮指定的论文未匹配当前项目可用资料。请核对完整题名或 DOI。")
        return None
    ids = set(selected)
    if pending_attachment:
        if ids:
            raise PaperReadingTargetError("「这篇」同时可能指已勾选的论文或待上传附件。请写明已入库论文的题名或 DOI，或只保留一个来源。")
        return None  # The message route checks the single uploaded ID after upload.
    if len(ids) != 1 or not ids <= {p.paper_id for p in papers}:
        raise PaperReadingTargetError("「这篇」无法唯一对应当前项目的一篇可用论文。请只勾选一篇，或写明完整题名或 DOI。")
    return ids.pop()


def paper_selection(papers, selected, topic, text, purpose):
    by_id = {paper.paper_id: paper for paper in papers}
    if target := single_paper_target(papers, selected, text):
        return [target], True, True
    folded = text.casefold()
    named = [p.paper_id for p in papers if len(p.title.strip()) >= 5 and p.title.strip().casefold() in folded]
    named = named or [p.paper_id for p in papers if p.doi and p.doi.casefold() in folded]
    if len(named) == 1 and (not selected or len(selected) == 1):
        return named, True, True
    query = reading_query(text, purpose)
    is_reading = bool(selected or named or purpose in ("method","comparison")
                      or re.search(r"论文|原文|这篇|文献.{0,8}(?:方法|实验|局限)|\b(?:paper|article)\b", text, re.I))
    if selected or named:
        return list(dict.fromkeys(selected or named))[:MAX_PAPERS], False, is_reading
    topic_query = reading_query(topic)
    ranked = sorted(by_id, key=lambda pid: (
        -3*_score(by_id[pid].title, query)-_score(by_id[pid].abstract or "", query),
        -3*_score(by_id[pid].title, topic_query)-_score(by_id[pid].abstract or "", topic_query),
        pid,
    ))
    return ranked[:MAX_PAPERS], False, is_reading



def resolve_reading_materials(papers, selected, topic, text, purpose, chunks_for, project_root):
    """Resolve bibliographic references before allocating the actual-text budget.

    Identity/relationship metadata is not original text. Citations keep the PDF ID.
    """
    from pathlib import Path
    by_id = {p.paper_id: p for p in papers}
    ids, single, reading = paper_selection(papers, selected, topic, text, purpose)
    if not reading:
        return ids, single, reading, [], []
    explicit = bool(selected or single or _named_papers(papers, text))
    skipped, resolved = [], []
    cache = {}
    def readable(p):
        if p.paper_id not in cache:
            preview = _normalized((p.abstract or '').strip())
            cache[p.paper_id] = any(c.text.strip() and
                (p.metadata.get('chunk_origin') == 'body' or not preview or _normalized(c.text) not in preview)
                for c in chunks_for(p.paper_id))
        return cache[p.paper_id]
    def actual(p):
        if not p.metadata.get('bibliographic_only'):
            return p
        target = by_id.get(p.metadata.get('discovery_pdf_id'))
        if (target and not target.metadata.get('bibliographic_only') and target.pdf_path
                and Path(target.pdf_path).is_file()
                and Path(target.pdf_path).resolve().is_relative_to(Path(project_root).resolve())
                and readable(target)):
            resolved.append({'clue_id': p.paper_id, 'clue_title': p.title,
                             'paper_id': target.paper_id, 'title': target.title})
            return target
        skipped.append({'paper_id':p.paper_id,'title':p.title,
                        'reason':'仅书目线索，未关联本项目可读的原文PDF'})
        return None
    candidates = []
    for pid in ids if explicit else by_id:
        p = actual(by_id[pid])
        if p is None:
            continue
        if not explicit and not readable(p):
            skipped.append({'paper_id':pid,'title':by_id[pid].title,
                            'reason':'没有可供本轮阅读的已保存正文；题名和摘要不作为全文'})
            continue
        if p.paper_id not in {x.paper_id for x in candidates}:
            candidates.append(p)
    if not candidates:
        reason = '；'.join(x['title']+'：'+x['reason'] for x in skipped[:8])
        raise PaperReadingTargetError('本次没有可读原文。请先补全文或更正原文关联。'+reason)
    if explicit:
        effective = [p.paper_id for p in candidates]
    else:
        effective, _, _ = paper_selection(candidates, [], topic, text, purpose)
    return effective, single or bool(resolved and len(effective)==1), reading, skipped, resolved


def _normalized(text):
    return re.sub(r"\s+", " ", text).strip().casefold()


def _scope(paper):
    preview = paper["abstract"]
    excerpts = paper["excerpts"]
    kinds = []
    if preview:
        kinds.append(TEXT_LABELS[paper["preview_origin"]] + "节选")
    if excerpts:
        kinds.append(f"{len(excerpts)} 段已保存片段")
    paper["content_available"] = "excerpts" if excerpts else "abstract" if preview else "metadata"
    paper["scope"] = "、".join(kinds) + "，未提供全文" if kinds else "仅题名和元信息，未提供摘要或正文"
    return paper


_PAGE_CONTINUATION = re.compile(r"^\s*\d{1,5}\s*\n[ \t]*[a-z]")
_FOOTNOTE = re.compile(r"(?m)^\d{1,2}(?=[A-Z])")
_PURPOSE_VERB = re.compile(r"\b(?:reduce|save|shrink|minimize|limit|lower|compress)\w*\b", re.I)


def _motivation_boundary(chunks, excerpts, motivation_refs):
    """Supply the other half of a split sentence as its own source window."""
    by_index = {chunk.chunk_index: chunk for chunk in chunks}
    for entry in excerpts:
        if entry["excerpt_id"] not in motivation_refs or entry["start"] != 0 or not _PAGE_CONTINUATION.match(entry["text"]):
            continue
        prior = by_index.get(entry["chunk_index"] - 1)
        if not prior or not prior.page or entry["page"] != prior.page + 1:
            continue
        end = len(_FOOTNOTE.split(prior.text, maxsplit=1)[0].rstrip())
        tail = prior.text[max(0, end - 360):end]
        boundaries = list(re.finditer(r"(?<=[.!?])\s+(?=[A-Z])", tail))
        if not boundaries or tail.endswith((".", "!", "?")):
            continue
        start = end - len(tail) + boundaries[-1].end()
        prefix = prior.text[start:end]
        if not _PURPOSE_VERB.search(prefix) or any(
            # 已经有一段的窗口完整盖住 prefix 时不必再补。两个例外必须排除：
            # 1) 那个窗口就是 prefix 自己（起点终点都相同）——把它当覆盖
            #    会把待补的这半句认成「已经有了」，永远补不上；
            # 2) 窗口从 prior 的 0 开始并且一直盖到 prefix 之后——这是整段
            #    正文被当作一个片段的情况（短 chunk、单页小节），它虽然覆盖
            #    prefix，但 prefix 恰恰是被页码/换行切断的那半句，需要单独
            #    投递给模型才能让它看到「上一页那句话说完了」。
            e["chunk_id"] == prior.chunk_id and e["start"] <= start and e["end"] >= end
            and not (e["start"] == start and e["end"] == end)
            and e["start"] != 0
            for e in excerpts
        ):
            continue
        if sum(len(e["text"]) for e in excerpts) + len(prefix) > PAPER_TEXT_CHARS:
            return None
        return {
            "excerpt_id": f"{prior.chunk_id}:{start}:{end}", "chunk_id": prior.chunk_id,
            "chunk_index": prior.chunk_index, "start": start, "end": end, "text": prefix,
            "page": prior.page, "origin": entry["origin"],
        }, entry
    return None


def provided_paper(paper, chunks=(), *, text="", purpose="orientation", choose_excerpts=True, candidate=False,
                   complete_motivation=False, comparison=False):
    query = reading_query(text, purpose)
    intent, _, _, tables, sections = query
    origin = preview_origin(paper)
    saved_preview = (paper.abstract or "").strip()
    preview = "" if origin == "generated_summary" else saved_preview
    start, end = max(text_windows(preview, PREVIEW_CHARS, 160),
                     key=lambda span: _score(preview[slice(*span)], query), default=(0,0))
    pieces = []
    normalized_preview = _normalized(saved_preview)
    ordered_chunks = sorted(chunks, key=lambda c: (c.chunk_index, c.chunk_id)) if choose_excerpts else []
    if choose_excerpts:
        for chunk in ordered_chunks:
            if paper.metadata.get("chunk_origin") != "body" and normalized_preview and _normalized(chunk.text) in normalized_preview:
                continue
            spans = list(_segment_windows(chunk.text, EXCERPT_CHARS, overlap=180))
            whole_table = False
            if intent == "experiments" and _TABLE_CAPTION.search(chunk.text) and _TABLE_ROWS.search(chunk.text):
                # The caption can follow the values in extracted PDF text.
                # Preserve the imported chunk as a single source when it fits.
                if len(chunk.text) <= TABLE_EXCERPT_CHARS:
                    spans.insert(0, (0, len(chunk.text)))
                    whole_table = True
            for first, last in dict.fromkeys(spans):
                if whole_table and (first, last) != (0, len(chunk.text)):
                    # 表格已经以整段形式进来了，同一片里的碎片窗口必须丢掉。
                    # 留着它们的后果不是「多一个候选」，而是「少一段证据」：
                    # take() 有一条同片防重叠规则（重叠 > 220 就拒绝），碎片
                    # 的分数常常更高（「4 Experiments」标题字面命中），于是它
                    # 先占位，随后整段窗口因重叠被永久拒绝——表 1、表 2 的
                    # 题注连同数据一起丢失，用户问「表 1 说什么」得到的是
                    # 「没定位到」。整段和碎片是互斥的两个版本，只该留整段。
                    continue
                part = chunk.text[first:last]
                pieces.append((_score(part, query), chunk, first, last))
        # 泛问时额外为每个章节标题生成一个「以标题开头」的窗口。
        # 不能只把已有的定长窗口指向标题位置——text_windows 的边界是固定
        # 步长切的，和标题位置对不上，最后一个不晚于标题的窗口往往从标题
        # 前好几百字开始，模型拿到的是无头无尾的半句话。这里直接按标题
        # 位置起窗，片段自带「4 Experiments」这样的章节线索。
        #
        # 意图明确（方法/实验/局限）但词面零命中时也要铺骨架：「这篇论文有
        # 哪些局限」这类问法里，意图词本身被当停用词去掉了，剩下的词在
        # 正文里一个都不出现，如果只靠词面打分就会一段正文都选不出来——
        # 用户看到的是「系统没读到论文」。这时至少把章节首段铺出来，
        # 让模型有机会指出它实际写在哪一节。
        # 骨架的触发条件：目标章节首段必须真的被这个意图铺满。
        # 只看分数是错的——问「实验结果如何」时，正文里随便一句含「结果」
        # 的零散话都能拿到 12 分而触发「已命中」，骨架被跳过，用户拿到
        # 三段与实验章无关的话。这里直接比对骨架窗口是否全在候选集里。
        wanted = {(chunk.chunk_id, first)
                  for _, chunk, first, _ in skeleton_spans(ordered_chunks, 3, intent)}
        have = {(chunk.chunk_id, first) for _, chunk, first, _ in pieces}
        target_hit = bool(wanted) and wanted <= have
        # 实验/局限这类意图，答案几乎必然在「目标章节」里，而词面命中的
        # 零散段落即使分更高也不该挤掉章节首段——所以这里把骨架无条件
        # 并入（分数见下），由 selection_limit 与去重逻辑决定最终取舍。
        # 骨架并入的触发条件。
        # - 泛问（terms / overview）：一定要铺，否则「这篇讲了什么」只能给摘要；
        # - method：方法章是按小节递进的，词面命中能挑出「3 Model」却挑不出
        #   「3.1 Overview」（这节正文里几乎没有「方法」二字），必须靠骨架补；
        # - experiments / limitations / definition：只在目标章节没被词面铺满时补。
        broad = intent in ("terms", "overview", "method") or not target_hit
        if broad:
            for label, chunk, first, last in skeleton_spans(ordered_chunks, EXCERPTS_PER_PAPER_BROAD, intent):
                # 这一片已经有「整段窗口」时，章节骨架是多余的。
                # 整段窗口从 0 起、覆盖全文，标题和表格数据都在里面；
                # 再补一个从标题处起窗的骨架，内容上是子集，效果上却是
                # 互相排斥——take() 拒绝重叠超过 220 的窗口，两者只能活一个，
                # 而骨架带着 SECTION_HIT_SCORE 抢先占位，被挤掉的恰恰是
                # 装着表 1 / 表 2 数据的整段窗口。
                if any(other is chunk and lo == 0 and hi >= len(chunk.text)
                       for _, other, lo, hi in pieces):
                    continue
                # 意图明确时，只并入「本意图该看」的章节。
                # skeleton_spans 按 intent 排序，但排序不等于过滤：问实验时
                # 它照样会带回「3 Model」「2 Related Work」。这些窗口挂着
                # SECTION_HIT_SCORE，会以 10 分挤进 selection 的末位，把真正
                # 该给的正文顶掉——实测 BPR「表 1 里第一条和前二十条的区别」
                # 三个名额里坐着一段 3 Model，而打分最高、写着
                # 「BPR performs worse than」的那片反而落选。
                # 用同一张 _SECTION_HINTS 判定即可：它正是「哪些章节词属于
                # 这个意图」的定义处。泛问不设限，那时要的就是全局骨架。
                if intent in _SECTION_HINTS and intent not in ("terms", "overview"):
                    hints = _SECTION_HINTS[intent]
                    if not any(h in label for h in hints):
                        continue
                # 骨架窗口的权重分两档：
                # - 泛问：给 SKELETON_SCORE，只填空位，让真实命中优先；
                # - 具体意图（方法/实验/局限）：给章节分。此时用户问的就是
                #   「哪一节讲什么」，章节首段本身就是正确答案，让它排到
                #   零散词面命中前面才对。不这么做的话，「工作」「结果」
                #   这类泛词会一直压过真正的方法章节。
                pieces.append((SECTION_HIT_SCORE if intent in _SECTION_HINTS
                               and intent not in ("terms", "overview") else SKELETON_SCORE,
                               chunk, first, last))
    # 语义微调只算一次：下面有三处按分数重排，每处都调一遍模型既慢又白花钱。
    # 候选不足 3 条时 _rerank_adjust 直接返回空字典，不触网。
    bonus = _rerank_adjust(text, pieces) if choose_excerpts else {}
    if bonus:
        pieces = [
            (score + bonus.get(index, 0.0), chunk, first, last)
            for index, (score, chunk, first, last) in enumerate(pieces)
        ]
    ranked = sorted(enumerate(pieces), key=lambda pair: (-pair[1][0],pair[0]))
    selected = {}
    seen = set()
    if comparison or candidate and intent == "method":
        selection_limit = 5
    elif intent in ("terms", "overview"):
        # 泛问没有明确落点，按章节骨架铺开。给 3 段的话用户看到的永远是
        # 摘要加两句零散正文，「这篇讲了什么」根本答不完整。
        selection_limit = EXCERPTS_PER_PAPER_BROAD
    elif intent == "method":
        # 方法问法要同时给「结构」和「细节」：章节首段（3 Model、
        # 3.1 Overview）交代这一步在整篇的哪个位置，具体片段（Hamming、
        # rerank、点积）交代它到底怎么算。3 段里塞不下两样，实测只能在
        # 「全是结构、没有细节」和「全是零散半句」之间二选一。
        #
        # 只在真能切出章节骨架时才多给一个名额：短文本测试用例（每片
        # 一句话、没有章节号）不需要结构，多给只会多塞一段相邻正文，
        # 反而把「只该有这三段」的预期打破。
        has_skeleton = bool(choose_excerpts and skeleton_spans(ordered_chunks, 1, "method"))
        selection_limit = EXCERPTS_PER_PAPER + 1 if has_skeleton else EXCERPTS_PER_PAPER
    else:
        # experiments / limitations / definition：问得具体，
        # 精准投放三段比铺开六段更有用，多给只会稀释答案。
        selection_limit = EXCERPTS_PER_PAPER
    # 骨架只对泛问生成，精准问法里有明确检索目标（方法步骤、表格、章节号），
    # 铺骨架会把名额浪费在对答案无贡献的 Introduction 上。
    # 骨架窗口已在上面的 pieces 里拿到 SKELETON_SCORE，主循环的
    # 「零分即停」不会误伤它们（1 > 0），所以这里无需额外处理。
    facets = {label: source for label, question, source in _FACET_RULES if question.search(text)}
    if intent != "method":
        facets = {}
    regime = next((source for query_term, source in _READING_REGIMES if query_term.search(text)), None)
    coverage = {}
    if facets:
        for index, (_, chunk, lo, hi) in ranked:
            part = _layout_index(chunk.text[lo:hi])[0]
            hits = {label for label, source in facets.items() if source.search(part)}
            coverage[index] = (hits, bool(regime and regime.search(part)))

    def relevance(index):
        hits, matching_regime = coverage.get(index, ((), False))
        return bool(hits and matching_regime), len(hits)

    def take(index):
        _, chunk, first, last = pieces[index]
        part = chunk.text[first:last]
        key = _normalized(part)
        if not key or key in seen or len(selected) >= selection_limit:
            return
        if any(entry["chunk_id"] == chunk.chunk_id
               and min(last,entry["end"])-max(first,entry["start"]) > 220
               for entry in selected.values()):
            return
        # 与已选片段几乎重合的窗口不再占名额。
        # 章节骨架是从标题处起窗的短窗口，很容易落在某个已选的长窗口
        # 里面（「4.1 Results」起窗 105 字，而上一段已经从 40 字处开始、
        # 覆盖到片尾）。这类窗口内容上是子集，却挂着章节分，一旦先进入
        # selection 就白占一个名额——问「表 1 里第一条和前二十条有什么
        # 区别」时，名额被它吃掉，含表格数字的那一段就进不来了。
        # 前一条防重叠规则管不到这种情况：短窗口整段都在长窗口里，
        # 重叠量等于它自己的长度，可能远小于 220。
        # 容差 8 个字：切窗时末尾空白被裁掉，两个窗口的终点常差一两个字，
        # 严格比较会让这条规则整体失效。
        if any(entry["chunk_id"] == chunk.chunk_id
               and entry["start"] <= first + 8 and entry["end"] >= last - 8
               and last - first < (entry["end"] - entry["start"]) * 0.8
               for entry in selected.values()):
            return
        seen.add(key)
        selected[index] = {"excerpt_id":f"{chunk.chunk_id}:{first}:{last}", "chunk_id":chunk.chunk_id,
                           "chunk_index":chunk.chunk_index,"start":first,"end":last,"text":part,
                           "page":chunk.page if type(chunk.page) is int and chunk.page > 0 else None,
                           "origin":"body_excerpt" if paper.metadata.get("chunk_origin")=="body" else "stored_excerpt"}

    if comparison:
        normalized = {i: _layout_index(chunk.text[lo:hi], join_hyphenation=True)[0]
                      for i, (_, chunk, lo, hi) in ranked}
        for cues in _COMPARISON_CUES:
            matches = [(tuple(bool(re.search(cue, normalized[i], re.I)) for cue in cues), score, -i)
                       for i, (score, _, _, _) in ranked]
            for strength, _, negative_index in sorted(matches, reverse=True):
                if not any(strength):
                    break
                index = -negative_index
                if index in selected:
                    break
                before = len(selected)
                take(index)
                if len(selected) > before:
                    break
    if candidate and intent == "method" and not tables and not sections and pieces:
        # 把章节骨架窗口作为一个独立候选追加进来。不能指望 pieces 里已经有
        # 它：_segment_windows 的起点是句子边界，骨架起点是标题行，两者
        # 实测从不重合（DPR 的「3.1 Overview」在 c5 的 1385 偏移处，而
        # 切出来的窗口从 1242 起）。不追加就等于骨架对这个分支不存在，
        # 用户问「方法怎样工作」只能拿到三个零散半句。
        # 分数给 SECTION_HIT_SCORE：mor~章节首段本身就是「方法那一节讲了
        # 什么」的答案，不该被零散词面命中挤掉。
        seen_spans = {(chunk.chunk_id, first)
                      for _, chunk, first, _ in pieces}
        for _, chunk, first, last in skeleton_spans(ordered_chunks, 3, intent):
            if (chunk.chunk_id, first) in seen_spans:
                continue
            seen_spans.add((chunk.chunk_id, first))
            pieces.append((SECTION_HIT_SCORE, chunk, first, last))
        ranked = sorted(enumerate(pieces), key=lambda pair: (-pair[1][0], pair[0]))
        points = asked_points(text)
        names = named_targets(points, text)
        search = {}
        for index, (score, chunk, lo, hi) in ranked:
            part = chunk.text[lo:hi]
            signals, section_score = coverage_signals(points, part, _layout_index(part)[0], text, names=names)
            search[index] = (signals, section_score, score)
        confirmed = {key for signals, _, _ in search.values() for key in names if signals.get(key) == 6}
        for signals, _, _ in search.values():
            for key in names.keys() - confirmed:
                signals.pop(key, None)
        names = {key: names[key] for key in names if key in confirmed}
        pending = {*(p.key for p in points), *names}
        strengths = dict.fromkeys({*pending, *(k for signals, _, _ in search.values() for k in signals)}, 0)

        def choose(options, *, rescue=False):
            def priority(index):
                signals, section_score, lexical = search[index]
                pages = {e["page"] for e in selected.values()}
                page = pieces[index][1].page
                gain = sum(max(0, signals.get(key, 0) - weight) for key, weight in strengths.items())
                return (-gain - section_score,
                        -int(section_score > 1), -sum(signals.values()),
                        -int(page not in pages), -section_score, -lexical, index)

            for index in sorted(options, key=priority):
                signals, section_score, lexical = search[index]
                if (rescue and not any(signals.get(k, 0) >= 3 for k in pending)) or (
                    not signals and section_score <= 0 and not lexical
                ):
                    continue
                take(index)
                if index in selected:
                    pending.difference_update(k for k, weight in signals.items() if weight >= 3)
                    for key, weight in signals.items():
                        strengths[key] = max(strengths.get(key, 0), weight)
                    return True
            return False

        # 先占一个章节首段，再按要点补。顺序反了就补不进来：asked_points
        # 的第一轮就会把三个名额用满，挑出的是「含某个要点词」的零散句子
        # ——问「方法怎样工作」时可能是「Note that M can be very large」
        # 「6771」这种半句，用户读完完全拼不出方法结构。骨架窗口自带
        # 「3 Dense Passage Retriever」「3.1 Overview」这样的标题，是唯一
        # 能让模型说出「第几节讲什么」的来源，必须优先保住一个位。
        head_index = {(chunk.chunk_id, first): index
                      for index, (_, chunk, first, _) in enumerate(pieces)}
        # 只有论文里真有多个方法小节时才调整优先级。单小节说明这是一段
        # 顺序描述，没有「章节结构」可交代，硬塞只会挤掉其它要点。
        #
        # 注意这里只「加分」，不「抢先占位」。抢先占位实测会把
        # 「6 Ablation」这类干扰段落带进来：占了一段之后，循环少跑一轮，
        # 原本被 overlap 挡住的相邻窗口反而空出位置被选中，最终段数比
        # 预期多一段。加分则只在原有候选里改变先后，不改变「哪些片段
        # 够格」这个判断。
        method_sections = [(label, chunk, first)
                           for label, chunk, first, _ in skeleton_spans(ordered_chunks, 6, "method")
                           if any(h in label for h in _SECTION_HINTS["method"])]
        if len(method_sections) >= 2:
            bonus = {(chunk.chunk_id, first) for _, chunk, first in method_sections}
            pieces = [(score + (SECTION_HIT_SCORE if (chunk.chunk_id, first) in bonus else 0),
                       chunk, first, last) for score, chunk, first, last in pieces]
            ranked = sorted(enumerate(pieces), key=lambda pair: (-pair[1][0], pair[0]))
            search = {}
            for index, (score, chunk, lo, hi) in ranked:
                part = chunk.text[lo:hi]
                signals, section_score = coverage_signals(points, part, _layout_index(part)[0], text, names=names)
                search[index] = (signals, section_score, score)
            confirmed = {key for signals, _, _ in search.values() for key in names if signals.get(key) == 6}
            for signals, _, _ in search.values():
                for key in names.keys() - confirmed:
                    signals.pop(key, None)
            names = {key: names[key] for key in names if key in confirmed}
            pending = {*(p.key for p in points), *names}
            strengths = dict.fromkeys({*pending, *(k for signals, _, _ in search.values() for k in signals)}, 0)
        for _ in range(EXCERPTS_PER_PAPER):
            if ((names or any(p.key == "prediction_target" for p in points)) and not pending
                    or not choose(set(search) - selected.keys())):
                break
        initial = list(selected.values())
        missing_before = sorted(pending)
        # A single supplemental pass with at most two more windows; it only
        # runs when a requested point still has no strong retrieval signal.
        for _ in range(selection_limit - EXCERPTS_PER_PAPER):
            if not pending or not choose(set(search) - selected.keys(), rescue=True):
                break
        # 骨架若还有别的章节（如 3.1 Overview、3.2 Training）和空位，一并补上。
        # 只补「方法章」的骨架：skeleton_spans 按 intent 排过序，但也会把
        # 「8 Results」这类其它章节跟在后面。把它补进方法问法里，用户会
        # 拿到一段跟他问的完全无关的结果表格。
        if len(method_sections) >= 2:
            for label, chunk, first in method_sections:
                if len(selected) >= selection_limit:
                    break
                index = head_index.get((chunk.chunk_id, first))
                if index is not None and index not in selected:
                    take(index)
        excerpts = [selected[i] for i in sorted(selected)]
        mapping = covered_points(points, [(entry, search[i][0]) for i, entry in selected.items()])
        locators = lambda entries: [{k: e[k] for k in ("excerpt_id", "page", "start", "end")} for e in entries]
        boundary = None
        if complete_motivation and len(excerpts) < selection_limit:
            boundary = _motivation_boundary(ordered_chunks, excerpts, mapping.get("motivation", []))
        if boundary:
            prefix, suffix = boundary
            excerpts.insert(excerpts.index(suffix), prefix)
            mapping["motivation"].insert(mapping["motivation"].index(suffix["excerpt_id"]), prefix["excerpt_id"])
        return _scope({
            "paper_id": paper.paper_id, "title": paper.title, "abstract": "" if excerpts else preview[start:end],
            "preview_origin": origin, "preview_start": None if excerpts or not preview else start,
            "excerpts": excerpts,
            "question_coverage": [{"id": p.key, "question": p.question, "excerpt_ids": mapping[p.key]} for p in points],
            "selection_trace": {"initial": locators(initial), "missing_before": missing_before,
                                "supplement": locators(list(selected.values())[len(initial):]),
                                "replaced": [], "missing_after": sorted(pending),
                                **({"motivation_boundary": locators(boundary)} if boundary else {})},
            "selection_note": ("检索未定位到与这些要点直接对应的片段：" + "、".join(
                [p.question for p in points if p.key in pending] +
                [name for key, name in names.items() if key in pending]) if pending else ""),
        })
    if intent == "method" and not tables and not sections:
        # 把章节骨架窗口追加成独立候选，理由同 candidate 分支：skel 起点是
        # 标题行、_segment_windows 起点是句子边界，两者从不重合，不追加
        # 就等于方法章节对这个分支不存在。这里先占位，再由下面的角色分配
        # 逻辑在剩余名额里挑处理步骤。
        seen_spans = {(chunk.chunk_id, first) for _, chunk, first, _ in pieces}
        for _, chunk, first, last in skeleton_spans(ordered_chunks, 3, "method"):
            if (chunk.chunk_id, first) in seen_spans:
                continue
            seen_spans.add((chunk.chunk_id, first))
            pieces.append((SECTION_HIT_SCORE, chunk, first, last))
        ranked = sorted(enumerate(pieces), key=lambda pair: (-pair[1][0], pair[0]))
        windows = {i: chunk.text[lo:hi] for i, (_, chunk, lo, hi) in ranked}
        roles = {i: {j for j, rx in enumerate(_METHOD_ROLES) if rx.search(part)}
                 for i, part in windows.items()}
        # Reserve space for distinct steps, prioritizing later processing and
        # explicit stages over repeated abstract/background matches.
        uncovered = set(range(len(_METHOD_ROLES)))
        # 章节首段占位放在最后：这里的候选筛选要求 roles[i] 非空（必须命中
        # 输入/计算/处理/输出四个角色之一），「3.1 Overview」这种总览节一个
        # 角色词都不含，直接被排除。可它确实是回答「方法怎么工作」该先读
        # 的一节。但也不能提前占位——名额只有 3 个，抢在前面会把
        # 「Hamming」「rerank」「dot product」这类用户点名要的具体步骤挤掉，
        # 那才是这类问法的必答证据。所以等角色分配把具体步骤选完，若还有
        # 空位再补章节首段。
        for group in ({1, 2}, {0, 3}, set(range(len(_METHOD_ROLES)))):
            def method_rank(entry):
                i, (score, _, _, _) = entry
                part = windows[i]
                process = 2 in group
                computes_score = bool(process and _METHOD_SCORE.search(part))
                heading = bool(_METHOD_HEADING.search(part))
                matching_regime, supported_facets = relevance(i)
                return (
                    -int(matching_regime),
                    -int(bool(facets and heading and supported_facets)),
                    -int(bool(process and _METHOD_SEQUENCE.search(part))),
                    -int(bool(computes_score and _METHOD_EXECUTION.search(part))),
                    -int(computes_score),
                    -len(roles[i] & uncovered & group),
                    -int(heading),
                    -supported_facets,
                    -score,
                    i,
                )

            candidates = [(i, piece) for i, piece in ranked if i not in selected and roles[i] & uncovered & group
                          and not _TABLE_CAPTION.search(windows[i])
                          and not (facets and _TABLE_ROWS.search(windows[i]))
                          and _readable(windows[i])]
            for index, _ in sorted(candidates, key=method_rank):
                take(index)
                if index in selected:
                    uncovered -= roles[index]
                    break
        # 章节首段要在角色分配之前占第一个名额。理由：同一个 chunk 里
        # 「3 Dense Passage Retriever\nWe focus our research...」（章节入口）
        # 和「Note that M can be very large...」（后面正文）重叠 700 多字，
        # take() 的重叠保护只允许留一个。让角色分配先跑，赢的总是后者——
        # 它含编码器/内积这些角色词，而章节入口只交代这一节讲什么。
        # 结果模型永远看不到「3 Dense Passage Retriever」这个标题，也就
        # 说不出方法分成几节。章节入口必须优先。
        head_index = {(chunk.chunk_id, first): index
                      for index, (_, chunk, first, _) in enumerate(pieces)}
        for _, chunk, first, _ in skeleton_spans(ordered_chunks, 3, "method"):
            index = head_index.get((chunk.chunk_id, first))
            if index is None or index in selected:
                continue
            # 同一 chunk 里如果已经有窗口被选中，且与这个章节窗口重叠超过
            # take() 的 220 字上限，take() 会直接拒绝——章节入口于是永远
            # 进不来。这里先把冲突的那个挤出去：章节标题是段落边界，它
            # 本身就是更该保留的那一段。
            last = pieces[index][3]
            for other in [i for i in selected
                          if selected[i]["chunk_id"] == chunk.chunk_id
                          and min(last, selected[i]["end"]) - max(first, selected[i]["start"]) > 220]:
                seen.discard(_normalized(selected[other]["text"]))
                selected.pop(other)
            take(index)
            if index in selected:
                break
        # 角色分配跑完还有空位，就补章节首段。此时具体步骤已经占好，
        # 骨架只填空，不会顶掉「Hamming」「rerank」这类必答证据。
        head_index = {(chunk.chunk_id, first): index
                      for index, (_, chunk, first, _) in enumerate(pieces)}
        # 骨架若还有别的章节和空位，一并补上。
        for _, chunk, first, _ in skeleton_spans(ordered_chunks, 3, "method"):
            if len(selected) >= selection_limit:
                break
            index = head_index.get((chunk.chunk_id, first))
            if index is not None and index not in selected:
                take(index)
    if intent == "experiments":
        # 用户点名了章节号（「看 §5.1」）或表号（「表 2」）时，先把那一处
        # 的正文兑现掉，再谈通用的实验章骨架。
        #
        # 顺序不能反。骨架取的是「实验章全局前两段」，在 DPR 上就是
        # 4 Experimental Setup + 5 Experiments: Passage Retrieval；用户
        # 问的却是 §5.1 的对比结论和表 2 里的例外。骨架先占位，等轮到
        # 章节号时名额只剩一个，而表号候选和 §5.1 正文又互相重叠，
        # 最终三个名额里坐着两段用户没问的 setup。
        #
        # 定位方式用 ranked 里的原始窗口，不再按骨架反查：用户点名的是
        # 正文里某一行（「5.1 Main Results」），它可能落在窗口中间而不是
        # 窗口起点，按 (chunk_id, start) 反查会整体落空。
        if sections or tables:
            # 同一个章节号常常横跨两片 chunk：上一片末尾是「4.1 Results」标题
            # 加两行正文，下一片开头接着讲主结果表。两片都算「命中 §4.1」，
            # 但按分数取第一条会拿到标题那一片——它挂着章节分，正文却只有
            # 半句，表格数字全在另一片里。用户问「表 1 里第一条和前二十条
            # 差多少」，需要的是后者。
            #
            # 所以先收集所有命中点名称号的候选，再按「含表号 > 含表格数字行
            # > 长度」挑一个：点名表号时优先兑现表，否则选内容最长的那片。
            hits = []
            for index, (score, chunk, lo, hi) in ranked:
                part = chunk.text[lo:hi]
                folded = part.casefold()
                named_section = any(
                    re.search(rf"(?m)^\s*{re.escape(number)}\s+[a-z\u3400-\u9fff]", folded)
                    for number in sections
                )
                named_table = any(
                    f"table {number}:" in folded or f"表{number}" in folded
                    for number in tables
                )
                if named_section or named_table:
                    hits.append((bool(named_table), len(_TABLE_ROWS.findall(part)),
                                 hi - lo, -score, index))
            # 章节正文和表格是两样东西，都要兑现：用户说「看 §4.1 和表 1」
            # 时，问的既是那一节的结论，也是表里的数字。只取最高分那一片
            # 等于只兑现一半——BPR 上拿到「4.1 Results」标题片就没有表 1
            # 的数字，拿到表 1 又缺「BPR performs worse than ...」的解释。
            # 这里按「表号命中 / 章节正文」各取一个，最多两个名额。
            taken = 0
            for _, _, _, _, index in sorted(hits, reverse=True):
                before = len(selected)
                take(index)
                if len(selected) > before:
                    taken += 1
                    if taken >= 2:
                        break
        # 先把实验/结果章节的首段占一个位。实验章的内容几乎全在表里，
        # 词面打分会被「We compare our BPR with ...」这类句子抢走名额，
        # 结果用户问「实验结果如何」却拿到三段不含任何数字的叙述。
        # 章节首段通常就是 setup 或第一张表，是这类问题的必答证据。
        #
        # 用骨架给出的确切窗口来定位，而不是在 ranked 里靠 startswith 猜：
        # ranked 的片段起点是句子边界，实测几乎不会正好落在「4 Experiments」
        # 上；而且标题行本身带编号（「5 Experiments: Passage Retrieval」），
        # 按单词前缀匹配也过不了。这里按 (chunk_id, start) 反查索引。
        head_index = {(chunk.chunk_id, first): index
                      for index, (_, chunk, first, _) in enumerate(pieces)}
        # 整片只产出一个窗口时（正文短于片段长度），按 (chunk_id, 标题位置)
        # 反查会落空：那一窗从 0 起，而骨架从标题处起。这时应当认「这一片
        # 的全部内容」就是该章节的正文——BPR 的「4.1 Results」整节连同主结果
        # 表都在一片 1065 字的 chunk 里，正是最该给模型看的内容，反查失败
        # 会让它被三页附录挤掉。
        whole_index = {chunk.chunk_id: index
                       for index, (_, chunk, first, last) in enumerate(pieces)
                       if first == 0 and last >= len(chunk.text)}
        # 已经按用户点名的章节号/表号兑现过，就不再用通用实验骨架补位。
        # 骨架取的是「实验章前两段」，通常是 4 Experimental Setup——它交代
        # 数据集和超参，对「§5.1 里 DPR 和 BM25 比得怎样、有没有例外」这种
        # 问题没有答案。用户已经指明要看哪一节，剩下一个名额该留给打分高
        # 的正文（DPR 上就是含对比结论的 5.1 那一节），而不是回退到 setup。
        if not (sections or tables):
            for _, chunk, first, _ in skeleton_spans(ordered_chunks, 2, "experiments"):
                index = head_index.get((chunk.chunk_id, first))
                if index is None:
                    index = whole_index.get(chunk.chunk_id)
                if index is not None and index not in selected:
                    take(index)
                    if index in selected:
                        break
        section_pages = {
            chunk.page for _, (_, chunk, lo, hi) in ranked if chunk.page is not None
            and any(re.search(rf"(?im)^\s*{re.escape(number)}\s+[a-z\u3400-\u9fff]", chunk.text[lo:hi])
                    for number in sections)
        }
        table_page = None
        table_rank = sorted(ranked, key=lambda entry: (
            -len(_TABLE_ROWS.findall(entry[1][1].text[entry[1][2]:entry[1][3]])),
            -entry[1][0], entry[0],
        ))
        for index, (_, chunk, lo, hi) in table_rank:
            part = chunk.text[lo:hi]
            captions = _TABLE.findall("\n".join(m[0] for m in _TABLE_CAPTION.finditer(part)))
            if (captions and (not tables or set(tables) & set(captions))
                    and (tables or not section_pages or chunk.page in section_pages)):
                take(index)
                if index in selected:
                    table_page = chunk.page
                    break
        for index, (_, chunk, lo, hi) in ranked:
            part = _normalized(chunk.text[lo:hi])
            if index not in selected and (_METRIC_DEFINITION.search(part) or _QUERY_RATIO.search(part)):
                take(index)
                if index in selected:
                    break
        if table_page is not None:
            for index, (_, chunk, lo, hi) in ranked:
                part = chunk.text[lo:hi]
                if (index not in selected and chunk.page == table_page and not _TABLE_CAPTION.search(part)
                        and _RESULT_QUALIFIER.search(_normalized(part))):
                    take(index)
                    if index in selected:
                        break
    remaining_rank = ranked
    if facets and regime:
        remaining_rank = sorted(ranked, key=lambda item: (*(-n for n in relevance(item[0])), -item[1][0], item[0]))
    for index, (score, chunk, first, last) in remaining_rank:
        if not score and text and not relevance(index)[1] and (not comparison or selected):
            break
        take(index)
        if index in selected and len(selected) == 1 and text:
            if intent == "experiments" and sections and not tables and chunk.page is not None:
                # A section-qualified comparison often needs its same-page table
                # as well as the narrative. Keep the numbered caption and rows.
                for candidate, (_, other, lo, hi) in ranked:
                    if candidate != index and other.page == chunk.page and _TABLE_CAPTION.search(other.text[lo:hi]):
                        take(candidate)
                        if candidate in selected:
                            break
            # Reserve one slot for an immediately adjacent qualification of the best hit.
            for adjacent in (index+1,index-1):
                if not 0 <= adjacent < len(pieces):
                    continue
                _, neighbor, lo, hi = pieces[adjacent]
                if (neighbor.chunk_index in (chunk.chunk_index,chunk.chunk_index+1,chunk.chunk_index-1)
                        and _QUALIFIER.search(neighbor.text[lo:hi])):
                    take(adjacent)
                    break
        if len(selected) >= selection_limit:
            break
    def brief(entry):
        return {key: entry[key] for key in ("excerpt_id", "page", "start", "end")}

    def facet_hits(part):
        normalized, _ = _layout_index(part)
        return {label for label, source in facets.items() if source.search(normalized)}

    initial = [brief(entry) for entry in selected.values()]
    missing = set(facets) - set().union(*(facet_hits(entry["text"]) for entry in selected.values()))
    supplement = []
    replaced = []
    reason = sorted(missing)
    if missing:
        # One local rescue pass, using the same project chunks and the same
        # three-window cap. A supplemental window must cover a missing facet.
        candidates = []
        for index, (score, chunk, lo, hi) in ranked:
            part = chunk.text[lo:hi]
            gain = facet_hits(part) & missing
            if gain and index not in selected:
                candidates.append((-int(relevance(index)[0]), -len(gain), -score, index))
        for _, _, _, index in sorted(candidates):
            old = selected.copy()
            if len(selected) == EXCERPTS_PER_PAPER:
                # Replace only a window whose removal preserves the facets
                # already located in the first selection.
                for victim in sorted(selected, key=lambda i: (pieces[i][0], -i)):
                    other_hits = set().union(*(facet_hits(e["text"]) for i, e in selected.items() if i != victim))
                    if facet_hits(selected[victim]["text"]) <= other_hits:
                        selected.pop(victim)
                        break
            seen.clear()
            seen.update(_normalized(e["text"]) for e in selected.values())
            take(index)
            if index in selected:
                supplement = [brief(selected[index])]
                replaced = [brief(entry) for i, entry in old.items() if i not in selected]
                missing -= facet_hits(selected[index]["text"])
                break
            selected = old
    # 输出顺序按意图分两档，因为两种顺序各自在一种场景下才对。
    #
    # method：按文档顺序。方法章是按「3 Model → 3.2 Model Architecture →
    #   3.3 Two-stage Approach」递进写的，打乱顺序模型就得自己重新拼流程，
    #   「先讲架构再讲模型」读起来是断的。
    # 其余（experiments / limitations / overview）：按选择顺序。这时用户要的
    #   是某一节的结论，占位函数最先取的章节首段就是最该先读的证据；
    #   按文档顺序反而会把 Abstract、Introduction 顶到最前面，用户先读到
    #   一堆与问题无关的背景。
    # 两种顺序都不能用 pieces 下标：章节骨架窗口是后追加到 pieces 末尾的，
    # 用下标排会把「4 Experiments」压到最后一行，等于告诉模型它最不重要。
    if intent == "method":
        excerpts = [selected[i] for i in sorted(
            selected, key=lambda i: (selected[i]["chunk_index"], selected[i]["start"]))]
    else:
        excerpts = list(selected.values())
    # A body preview identical to a selected excerpt adds no evidence.
    sample = preview[start:end]
    if sample and any(_normalized(sample) in _normalized(c["text"]) for c in excerpts):
        sample = ""
    note = (
        "本轮没有选到与问题匹配的已保存正文片段；这不能判断论文是否讨论过。" if pieces and not excerpts
        else "没有可供本轮选取的正文片段。" if choose_excerpts and not pieces
        else ""
    )
    if (tables or sections) and intent == "experiments" and not any(_METRIC_DEFINITION.search(e["text"]) for e in excerpts):
        note = (note + " 本轮片段没有定位到明确指标定义；仅报告能核对的原表口径，不推断分母。").strip()
    if missing:
        note += " 本轮选入的正文还未定位到" + "、".join(sorted(missing)) + "的说明，无法仅据这些片段确认。"
    if origin == "generated_summary":
        note = "库中有模型生成摘要，未作为论文原文提供。 " + note
    if paper.metadata.get("parse_error"):
        note = "解析未取得可用正文。 " + note
    return _scope({"paper_id":paper.paper_id,"title":paper.title,"abstract":sample,
                   "preview_origin":origin,"preview_start":start if sample else None,
                   "excerpts":excerpts,"selection_note":note.strip(),
                   **({"selection_trace": {"initial": initial, "missing_before": reason,
                                             "supplement": supplement, "replaced": replaced, "missing_after": sorted(missing)}}
                      if facets else {})})


def bound_papers(papers):
    """Allocate whole windows equally before redistributing unused space."""
    if not papers:
        return []
    result = [{**paper, "abstract":"", "excerpts":[]} for paper in papers]
    share = PAPER_TEXT_CHARS // len(result)
    remaining = PAPER_TEXT_CHARS
    # Prefer the top matching excerpt to the preview when both cannot fit.
    queues = [[("excerpt", c) for c in p["excerpts"]] + ([("abstract", p["abstract"])] if p["abstract"] else []) for p in papers]
    # provided_paper returns reading order. Fair passes prevent the first paper
    # from consuming the pool even when many plan sources are requested.
    used = Counter()
    for i, queue in enumerate(queues):
        for kind, value in queue[:]:
            n = len(value["text"] if kind=="excerpt" else value)
            if n + used[i] <= share:
                _add(result[i],kind,value)
                used[i] += n
                remaining -= n
                queue.remove((kind,value))
    while any(queues):
        for i, queue in enumerate(queues):
            if queue:
                kind,value=queue.pop(0)
                n=len(value["text"] if kind=="excerpt" else value)
                if n <= remaining:
                    _add(result[i],kind,value)
                    remaining -= n
    for original, reduced in zip(papers,result):
        reduced["excerpts"].sort(key=lambda c:(c["chunk_index"],c["start"]))
        if len(reduced["excerpts"]) != len(original["excerpts"]) or reduced["abstract"] != original["abstract"]:
            reduced["selection_note"] = (reduced["selection_note"]+" 部分原文因本轮证据预算未提供。").strip()
        _scope(reduced)
    return result


def _add(paper, kind, value):
    if kind == "excerpt":
        paper["excerpts"].append(value)
    else:
        paper["abstract"] = value


def numbered_papers(papers, scope):
    """Number whole delivered windows and bounded contiguous short selections."""
    def numbered(body, identity):
        return ref_id("ev-", scope, [identity, body])

    def block(text, identity):
        parts = []
        # Offer a few contiguous lines at fixed positions. The full window
        # remains available as a reference, including any conditions omitted
        # by a shorter quotation.
        if len(text) > 320:
            for lo, hi in list(text_windows(text, 300))[:5]:
                parts.append([numbered(text[lo:hi], [identity, lo, hi]), lo, hi])
        return numbered(text, identity), parts

    result = []
    for paper in papers:
        pid = paper["paper_id"]
        projected = dict(paper)
        projected.pop("denominator_contrast", None)
        projected.pop("selection_trace", None)
        projected.pop("question_coverage", None)
        if paper.get("abstract"):
            identity = [pid, "preview", paper.get("preview_origin"), paper.get("preview_start")]
            projected["preview_evidence_id"], projected["preview_evidence_parts"] = block(paper["abstract"], identity)
        projected["excerpts"] = []
        for excerpt in paper.get("excerpts", []):
            ref, parts = block(excerpt["text"], [pid, excerpt["excerpt_id"], excerpt.get("page")])
            projected["excerpts"].append({**excerpt, "evidence_id": ref, "evidence_parts": parts})
        contrast = denominator_contrast(projected)
        if contrast:
            projected["denominator_contrast"] = contrast
        result.append(projected)
    return result


def denominator_contrast(paper):
    windows = [(paper.get("preview_evidence_id"), paper.get("abstract", ""))]
    windows += [(e["evidence_id"], e["text"]) for e in paper.get("excerpts", [])]
    query = next((ref for ref, text in windows if ref and _QUERY_RATIO.search(text)), None)
    passage = next((ref for ref, text in windows if ref and _PASSAGE_RATIO.search(text)), None)
    if query is None or passage is None:
        return None
    return {
        "query_denominator_evidence_id": query,
        "passage_denominator_evidence_id": passage,
        "note": "两个原文表达的分母不同，优先按正文方法的明确定义解释正文所述指标。"
                "没有额外信息时，表注的措辞不能用于推断另一套实际统计。",
        "mathematical_example": denominator_example(),
    }


def denominator_example():
    questions, k, hits = 10, 5, 4
    return {
        "questions": questions, "passages_per_question": k, "hit_questions": hits,
        "positive_passages_if_each_hit_has_one": hits,
        "hit_question_percent": 100 * hits / questions,
        "positive_passage_percent": 100 * hits / (questions * k),
    }


def denominator_explanation(example):
    questions, k, hits = (example[key] for key in ("questions", "passages_per_question", "hit_questions"))
    return (
        f"指标口径核对例（示意）：{questions} 个问题，每题取 {k} 段。{hits} 个问题各命中一段。"
        f"按问题计是 {hits}/{questions}={example['hit_question_percent']:g}%，"
        f"按候选段落计是 {hits}/{questions*k}={example['positive_passage_percent']:g}%。"
    )


def verify_denominator_explanation(reply, papers):
    """Reject a known false equivalence, only with both supplied definitions."""
    if not any(p.get("denominator_contrast") for p in papers):
        return
    one_hit = re.compile(r"一问一段命中|一问只中一段|(?:每问|每个.{0,8}(?:问题|查询))[^。]{0,22}(?:一个|一条|一段|\b1\b)[^。]{0,12}(?:命中|相关|答案)|(?:命中|相关)[^。]{0,10}(?:一条|一段|一个)")
    equality = re.compile(r"相等|相同|一致|对得上|一样|等价")
    for sentence in re.split(r"[。！？；;\n]", reply):
        if not (one_hit.search(sentence) and re.search(r"口径|分母|比例|两者|二者|两种定义|两个指标", sentence)):
            continue
        match = equality.search(sentence)
        if (match and not re.search(r"不|没|无|非", sentence[max(0, match.start()-5):match.start()])
                and not re.search(r"\bk\s*=\s*1\b|每问只(?:取|返回)一(?:条|段)", sentence, re.I)):
            raise WorkspaceError("每个命中问题只含一个命中段落，也不能让两个指标相等。请分开核对按问题和按段落的比例，原消息已保留。")


def fit_prompt(context, system, prefix, suffix, *, fact_source=None, method_scope=None):
    """Budget the complete serialized input. Never truncate evidence after selection."""
    from core.workspace.service import WorkspaceError

    payload = dict(context)
    payload.pop("_delivered_context", None)
    if method_scope is not None:
        from core.workspace.method_evidence import method_objects

        # Paper windows are kept whole throughout budgeting. The catalog is
        # bound to the numbered projection and included in the budget.
        objects = method_objects(payload["papers"], method_scope)
        payload["method_objects"] = objects
        symbols = [(o["paper_id"], o["symbol"]) for o in objects if o["symbol"]]
        payload["method_object_notes"] = {
            "definition_coverage": ("bounded_explicit_declarations" if symbols else "no_supported_declaration_found"),
            "unresolved_identity": any(symbols.count(s) > 1 for s in symbols),
        }
    def encode():
        if fact_source:
            from core.workspace.evidence_refs import fact_catalog
            payload["user_facts"] = fact_catalog(payload, *fact_source)
        if isinstance(payload.get("context_scope"),dict) and "history_messages" in payload["context_scope"]:
            payload["context_scope"] = {**payload["context_scope"],"history_messages":len(payload.get("history",[]))}
        return prefix + json.dumps(payload, ensure_ascii=False) + suffix
    prompt = encode()
    for key in ("existing_system","paper_inventory","saved_reading","allowed_suggestions","research_route","history","records"):
        if len(system)+len(prompt) <= INPUT_CHARS:
            break
        if key in ("history","records") and payload.get(key):
            payload[key] = payload[key][-3:]
        else:
            payload.pop(key,None)
        prompt = encode()
    while len(system)+len(prompt) > INPUT_CHARS and payload.get("history"):
        payload["history"] = payload["history"][1:]
        prompt = encode()
    if len(system)+len(prompt) > INPUT_CHARS:
        raise WorkspaceError("本次问题与必要材料超出可用输入范围。请缩小问题或减少选中的论文后重新发送。")
    return payload,prompt


def _layout_index(text, *, join_hyphenation=False):
    """Normalize PDF typography only and keep a mapping to raw code points."""
    chars, spans = [], []
    for token in _LAYOUT.finditer(text):
        value = token[0]
        normalized = (" " if value.isspace() else ("" if join_hyphenation else "-") if "\n" in value else
                      "" if value == "\u00ad" else value.translate(_LIGATURES))
        chars.append(normalized)
        spans.extend([token.span()] * len(normalized))
    return "".join(chars), spans


def _locate_quote(text, quote):
    start = text.find(quote)
    if start >= 0:
        if text.find(quote, start + 1) >= 0:
            return quote, None, None
        return quote, start, start + len(quote)
    key, _ = _layout_index(quote)
    if len(key) < 4:
        return None
    comparable, spans = _layout_index(text)
    start = comparable.find(key)
    if start < 0 or comparable.find(key, start + 1) >= 0:
        return None
    lo, hi = spans[start][0], spans[start + len(key) - 1][1]
    raw = text[lo:hi]
    # A match may not begin or end inside an expanded ligature.
    if len(raw) <= 320 and _layout_index(raw)[0] == key:
        return raw, lo, hi
    return None


def resolve_quote(source, papers):
    """Return only exact final slices, never current DB content or guessed pages."""
    from core.workspace.schema import GapSourceSnapshot
    from core.workspace.service import WorkspaceError

    if source.evidence_id:
        return resolve_evidence(source, papers)
    paper = papers.get(source.paper_id)
    quote = source.quote.strip()
    if not paper or len(quote) < 4:
        raise WorkspaceError("引文不属于本次实际提供的论文，或原文为空")
    if source.part == "abstract":
        match = None if source.excerpt_id else _locate_quote(paper.get("abstract", ""), quote)
        if match is None:
            raise WorkspaceError("引文不在本次实际提供的摘要或文本摘录中")
        raw, lo, hi = match
        return GapSourceSnapshot(paper_id=source.paper_id, part=source.part, quote=raw,
                                 quote_start=lo, quote_end=hi,
                                 title=paper["title"], origin=paper.get("preview_origin","unknown"))
    matches = [(c, found) for c in paper.get("excerpts", [])
               if (not source.excerpt_id or source.excerpt_id==c.get("excerpt_id"))
               and (found := _locate_quote(c["text"], quote)) is not None]
    if not matches:
        raise WorkspaceError("引文或片段编号不在本次实际提供的原文中")
    if len(matches) != 1:
        if any(found[0] != quote for _, found in matches):
            raise WorkspaceError("排版等价引文对应多处原文，请指定本轮片段编号")
        return GapSourceSnapshot(paper_id=source.paper_id,part=source.part,quote=quote,
                                 title=paper["title"],origin="stored_excerpt")
    match,(raw,lo,hi)=matches[0]
    return GapSourceSnapshot(paper_id=source.paper_id,part=source.part,quote=raw,title=paper["title"],
                             quote_start=lo,quote_end=hi,
                             origin=match.get("origin","stored_excerpt"),
                             page=match["page"] if type(match.get("page")) is int and match["page"] > 0 else None,
                             excerpt_id=match.get("excerpt_id"),chunk_id=match.get("chunk_id"),
                             start=match.get("start"),end=match.get("end"),chunk_index=match.get("chunk_index"))


def resolve_evidence(source, papers):
    from core.workspace.schema import GapSourceSnapshot

    for paper in papers.values():
        preview = {
            "text": paper.get("abstract", ""), "origin": paper.get("preview_origin"),
            "evidence_id": paper.get("preview_evidence_id"), "evidence_parts": paper.get("preview_evidence_parts", []),
            "start": paper.get("preview_start"),
        }
        for part, item in [("abstract", preview), *(("excerpt", e) for e in paper.get("excerpts", []))]:
            if not item["text"]:
                continue
            bounds = next(((lo, hi) for ref, lo, hi in item.get("evidence_parts", []) if ref == source.evidence_id), None)
            if item.get("evidence_id") == source.evidence_id:
                bounds = (0, len(item["text"]))
            if bounds is None:
                continue
            lo, hi = bounds
            raw = item["text"][lo:hi]
            if (source.paper_id and source.paper_id != paper["paper_id"] or source.part and source.part != part
                    or source.excerpt_id and source.excerpt_id != item.get("excerpt_id") or source.quote and source.quote != raw):
                raise WorkspaceError("引文编号与提交的来源或文字不一致。请使用本轮实际提供的编号。")
            return GapSourceSnapshot(evidence_id=source.evidence_id, paper_id=paper["paper_id"], part=part,
                                     quote=raw, title=paper["title"], origin=item.get("origin"), page=item.get("page"),
                                     excerpt_id=item.get("excerpt_id"), chunk_id=item.get("chunk_id"),
                                     chunk_index=item.get("chunk_index"), start=item.get("start"), end=item.get("end"),
                                     quote_start=lo, quote_end=hi)
    raise WorkspaceError("这个引文编号不属于本次阅读材料或已经失效。原消息已保留，请核对后再请求。")


def reading_citations(draft, context):
    from core.workspace.research_coach import _check_gap_claims
    from core.workspace.service import WorkspaceError

    papers = {p["paper_id"]:p for p in context["papers"]}
    if not context.get("plan_generation") and context.get("reading_selection",{}).get("active"):
        _check_gap_claims([draft.reply], any(p.get("abstract") or p.get("excerpts") for p in papers.values()))
        verify_denominator_explanation(draft.reply, papers.values())
        if context.get("reading_candidate") and any(p.get("denominator_contrast") for p in papers.values()):
            if re.search(r"百分数\s*[/／]\s*百分点|(?:准确率|召回率|指标)(?:本身)?的单位(?:为|是)\s*百分点", draft.reply):
                raise WorkspaceError("回答混用了百分数与百分点。已保留原问题和资料。")
        if any(p.get("denominator_contrast") for p in papers.values()):
            context.setdefault("delivery_warnings", []).append(denominator_explanation(denominator_example()))
    results,seen = [],set()
    for source in draft.reading_citations:
        if source.part=="excerpt" and not (source.excerpt_id or source.evidence_id):
            raise WorkspaceError("正文引文缺少本轮片段编号，无法定位")
        found=resolve_quote(source,papers)
        key=(found.paper_id,found.part,found.excerpt_id,found.quote)
        if key not in seen:
            seen.add(key)
            results.append(found)
    return results


def apply_delivered_evidence(context, model_context=None):
    """Keep authorizing context, but validate quotes against delivered evidence."""
    final=(model_context if model_context is not None else context).get("_delivered_context")
    if final is not None:
        traces = {p["paper_id"]: p["selection_trace"] for p in context.get("papers", []) if "selection_trace" in p}
        for key in ("papers","history","paper_inventory","allowed_suggestions","user_facts"):
            context[key]=final.get(key,{} if key=="user_facts" else [])
        context["papers"] = [
            {**p, "selection_trace": {**traces[p["paper_id"]], "delivered": [
                {k: e[k] for k in ("excerpt_id", "page", "start", "end")} for e in p["excerpts"]
            ]}} if p["paper_id"] in traces else p for p in context["papers"]
        ]
