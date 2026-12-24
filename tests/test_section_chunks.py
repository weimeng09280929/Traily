"""章节感知切块：标题进首行、表格整块、公式跟上下文。

这三条规则不是排版偏好，各自对应一个会真实发生的检索失败：
- 标题不进首行 → 问「方法怎样工作」时方法章首段拿不到章节 10 分；
- 表格被切断 → 「表 2 里 BPR 是多少」只能匹配到一串没有列名的数字；
- 公式独立成片 → 占掉一个名额，却是一屏 LaTeX，读不出任何解释。
"""
import re

import pytest

from core.knowledge.paper_text import (
    MAX_BLOCK_CHARS,
    SECTION_CHUNK_CHARS,
    _heading_line,
    section_chunks,
)
from core.tools.mineru_parse import MinerUDocument, MinerUSection, html_table_text


def blocks_fixture():
    return [
        {"kind": "heading", "text": "Abstract", "level": 1, "page": 1},
        {"kind": "text", "text": "We study dense retrieval for open-domain QA.", "page": 1},
        {"kind": "heading", "text": "3 Dense Passage Retriever", "level": 1, "page": 3},
        {"kind": "text", "text": "The encoder maps a question to a dense vector.", "page": 3},
        {"kind": "equation", "text": r"\min_{w \in R^d} f(w)", "page": 3},
        {"kind": "text", "text": "Training minimises the total loss over both encoders.", "page": 3},
        {"kind": "heading", "text": "4.1 Results", "level": 2, "page": 5},
        {
            "kind": "table",
            "text": "Table 2: Retrieval accuracy\nModel | Top 20\nBPR | 96.26\nDPR | 78.41",
            "page": 5,
            "caption": "Table 2: Retrieval accuracy",
        },
        {"kind": "text", "text": "BPR performs worse than BM25 on short questions.", "page": 5},
    ]


def test_every_chunk_starts_with_its_own_section_heading():
    """片段首行必须是所属章节名。

    ``paper_reading._score`` 的章节命中判断读的是 ``text.lstrip()
    .split("\\n", 1)[0]``。标题不在首行，方法章正文就和普通段落一样，
    问「方法怎样工作」时全都拿不到 SECTION_HIT_SCORE。
    """
    pieces = section_chunks(blocks_fixture())
    assert pieces, "切块结果不能为空"
    firsts = [text.lstrip().split("\n", 1)[0] for text, _, _ in pieces]
    assert firsts == ["Abstract", "3 Dense Passage Retriever", "4.1 Results", "4.1 Results"]
    # 返回的 heading 元信息与首行必须一致，否则调用方没法信任它。
    assert [heading for _, _, heading in pieces] == firsts


def test_heading_line_is_plain_text_so_existing_matchers_still_fire():
    """标题不能加 markdown 前缀。

    ``_SKELETON`` 要求行首可选编号后直接跟 abstract/method…，``_score``
    用 ``^[\\d.\\sivx、．]+`` 剥编号。开头加 ``#`` 会让两个正则同时失配，
    等于写进去却谁也认不出来。
    """
    assert _heading_line("  3.2   Model   Architecture ") == "3.2 Model Architecture"
    assert not _heading_line("Method").startswith("#")
    # 真的能被现有骨架正则认出来——这是「写进去」有意义的唯一证据。
    from core.workspace.paper_reading import _NUMBERED_HEADING
    assert _NUMBERED_HEADING.search("3.2 Model Architecture\nbody") is not None


def test_table_is_never_split_and_keeps_its_caption():
    """表格整块成片，题注在最前。切开就只剩没有列名的数字。"""
    pieces = section_chunks(blocks_fixture())
    tables = [text for text, _, _ in pieces if "BPR | 96.26" in text]
    assert len(tables) == 1
    table = tables[0]
    # 列名、两行数据、题注、所属章节，缺一项就回答不了「表 2 里 BPR 多少」。
    for needed in ("Model | Top 20", "BPR | 96.26", "DPR | 78.41",
                   "Table 2: Retrieval accuracy", "4.1 Results"):
        assert needed in table
    # 题注出现两次说明拼接逻辑重复了。
    assert table.count("Table 2: Retrieval accuracy") == 1


def test_equation_stays_with_the_prose_that_explains_it():
    """公式并入上下文，不单独成片。"""
    pieces = section_chunks(blocks_fixture())
    method = next(text for text, _, _ in pieces if "dense vector" in text)
    assert "Equation:" in method
    assert "minimises the total loss" in method
    # 不能有任何一片是纯公式——那种片段检索价值为零，只会占名额。
    assert not any(re.fullmatch(r"(?:Equation:.*\n?)+", t.strip()) for t, _, _ in pieces)


def test_oversized_blocks_are_split_without_losing_the_tail():
    """超长正文必须切开，且不能丢尾。"""
    body = "word " * (MAX_BLOCK_CHARS // 4) + "FINAL_SENTINEL"
    pieces = section_chunks([
        {"kind": "heading", "text": "2 Related Work", "level": 1, "page": 2},
        {"kind": "text", "text": body, "page": 2},
    ])
    assert len(pieces) > 1, "超长块必须被切开，否则单条 chunk 撑爆检索预算"
    joined = "".join(text for text, _, _ in pieces)
    assert "FINAL_SENTINEL" in joined
    # 每一片都带标题：只给第一片加的话，后面的片段又变回无头正文。
    assert all(t.lstrip().startswith("2 Related Work") for t, _, _ in pieces)
    assert all(len(t) <= SECTION_CHUNK_CHARS * 2 for t, _, _ in pieces)


def test_page_is_taken_from_the_block_that_owns_the_text():
    """页号必须来自正文块本身，不能取到「下一个触发的块」。

    flush 会在遇到下一个 heading/table 时才执行，那一刻循环变量已经指向
    新块；直接读它会整体偏一页，引用定位全错。
    """
    pieces = section_chunks([
        {"kind": "heading", "text": "5 Discussion", "level": 1, "page": 7},
        {"kind": "text", "text": "The discussion starts on page seven.", "page": 7},
        {"kind": "heading", "text": "6 Conclusion", "level": 1, "page": 9},
    ])
    discussion = next(text for text, _, _ in pieces if "page seven" in text)
    assert discussion is not None
    pages = {text: page for text, page, _ in pieces}
    assert pages[discussion] == 7


def test_blank_and_malformed_blocks_are_skipped_not_crashed():
    """解析器的输出不完全可信：空块、非 dict、缺 kind 都要能吞掉。"""
    pieces = section_chunks([
        {"kind": "heading", "text": "1 Introduction", "page": 1},
        {"kind": "text", "text": "   ", "page": 1},
        {"kind": "text", "text": "Real body text.", "page": 1},
        "not-a-dict",
        {},
    ])
    assert len(pieces) == 1
    assert "Real body text." in pieces[0][0]
    assert section_chunks([]) == []
    assert section_chunks(None) == []


def test_html_table_text_keeps_rows_and_drops_markup():
    """HTML 表格转纯文本：行列留着，标签不能变成噪声词。"""
    html = (
        "<table><tr><th>Model</th><th>Top 20</th></tr>"
        "<tr><td>BPR</td><td>96.26&plusmn;2.89</td></tr></table>"
    )
    text = html_table_text(html)
    assert "Model | Top 20" in text
    assert "BPR | 96.26" in text
    assert "<" not in text and "td" not in text.split()
    # 畸形 HTML 不能抛，退回剥标签的兜底路径。
    assert "broken" in html_table_text("<table><tr><td>broken")


def test_markdown_table_rows_are_collected_into_one_block():
    """Markdown 管道表按状态机攒成一张表，不能一行一个块。"""
    from pathlib import Path
    from core.tools.mineru_parse import MinerUClient

    md = """
# 4 Experiments

## 4.1 Results

Table 2: Retrieval accuracy

| Model | Top 20 |
|---|---|
| BPR | 96.26 |
| DPR | 78.41 |

BPR performs worse than BM25.
"""
    doc = MinerUClient(api_key="")._parse_markdown_to_doc(md, Path("x.pdf"), "local")
    tables = [b for b in doc.blocks if b["kind"] == "table"]
    assert len(tables) == 1, f"连续表行应攒成一张表，实际 {len(tables)} 个 table 块"
    assert "BPR | 96.26" in tables[0]["text"]
    assert "DPR | 78.41" in tables[0]["text"]
    # 分隔行（|---|---|）是 markdown 语法，不是数据。
    assert "---" not in tables[0]["text"]
    assert tables[0]["caption"] == "Table 2: Retrieval accuracy"


def test_caption_is_inherited_by_the_sibling_half_of_a_split_table():
    """宽表被拆成两半时，无题注的那半要继承题注。

    实测 BPR 论文的表 1 就是这样：含 ``Index size``（2.0GB）的那半没有
    题注，题注单独在相邻块里。不补的话，问「表 1 里索引多大」命中的是
    带题注却缺这几列的那半——数据在库里，检索不到。
    """
    from core.tools.mineru_parse import propagate_table_captions

    blocks = [
        {"kind": "table", "page": 4, "caption": "",
         "text": "Model | Top 20 | Index size\nBPR | 77.9 | 2.0GB"},
        {"kind": "table", "page": 4, "caption": "Table 1: Retrieval accuracy",
         "text": "Table 1: Retrieval accuracy\nModel | Top 20\nBPR | 77.9"},
    ]
    propagate_table_captions(blocks)
    assert blocks[0]["caption"].startswith("Table 1:")
    # 题注必须同时写进正文，否则切块时组不出检索锚点。
    assert "Table 1:" in blocks[0]["text"]


def test_caption_is_not_inherited_across_pages_or_different_tables():
    """补错题注比不补更糟：跨页、非表格邻居都不许继承。"""
    from core.tools.mineru_parse import propagate_table_captions

    # 跨页：两半不在同一页时可能是两张不同的表。
    cross_page = [
        {"kind": "table", "page": 4, "caption": "", "text": "x | y\n1 | 2"},
        {"kind": "table", "page": 9, "caption": "Table 1: elsewhere", "text": "a | b"},
    ]
    propagate_table_captions(cross_page)
    assert cross_page[0]["caption"] == ""

    # 中间夹着正文：不是紧邻的同页表格。
    with_prose = [
        {"kind": "table", "page": 4, "caption": "", "text": "x | y\n1 | 2"},
        {"kind": "text", "page": 4, "text": "Some prose in between."},
        {"kind": "table", "page": 4, "caption": "Table 1: elsewhere", "text": "a | b"},
    ]
    propagate_table_captions(with_prose)
    assert with_prose[0]["caption"] == ""

    # 题注不像 “Table N” 时不当题注用（比如图注）。
    not_a_caption = [
        {"kind": "table", "page": 4, "caption": "", "text": "x | y\n1 | 2"},
        {"kind": "table", "page": 4, "caption": "Figure 2: something", "text": "a | b"},
    ]
    propagate_table_captions(not_a_caption)
    assert not_a_caption[0]["caption"] == ""


def test_caption_propagation_handles_junk_input():
    """解析器输出不可信：非 list / 非 dict / 缺 kind 都不能炸。"""
    from core.tools.mineru_parse import propagate_table_captions

    assert propagate_table_captions(None) is None
    assert propagate_table_captions([]) == []
    junk = ["x", {"kind": "text"}]
    assert propagate_table_captions(junk) == junk

