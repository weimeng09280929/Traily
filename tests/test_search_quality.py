"""检索质量判据的日常回归（零网络、零配额、秒级）。

## 这个文件解决什么问题

``tools/verify_search_quality.py`` 是检索质量的正式门禁，但它需要 **Sciverse
token + 真实网络 + 约 112 秒**。这意味着：

- 改动检索链路时，没有人会在本地先跑一遍；
- 接不进 CI，提交前也跑不动；
- 于是它只能是「出问题后回查」的工具，而不是「防止出问题」的防线。

这里把它的**判定核心**搬进 pytest：同一份实现、同一套阈值，只是喂固定样本
而不是真网络。文件本身不复制任何判据逻辑——直接 import 门禁脚本的
``judge`` / ``find_duplicates`` / ``term_hit_rate``，**故意不复制**。

> 两份判据会漂移，而漂移的方向永远是对自己有利的那边：改生产时顺手把判据
> 调松，两条就都绿了。上一轮就因为审计器和生产各有一份 DOI 正则，导致
> 审计器比生产聪明、把真缺陷放过（``/pdf`` 被归成 ``supplement``，缺口归零）。
> 所以这里只允许 import，不允许抄。

## 覆盖范围

| 检测项 | 锁的是什么 |
| --- | --- |
| sort 退化 | 上游传 ``sort`` 会让 query 退化成宽松过滤，返回高被引无关论文 |
| 内容偏题 | 命中率低于阈值必须判出来，且不能对小样本误报 |
| 被引截断 | 命中率满分但被引中位数异常，说明是「经典论文」而非「相关论文」 |
| 去重缺口 | 同题但缺 DOI / DOI 只差渲染后缀，必须合并 |
| 版本对 | 同题异 DOI 必须**不**合并（否则丢失版本信息） |
| 跨源合并 | 同 DOI 不同大小写要归并成一条、记两个 sources |
| 中文归一 | 汉字不能被当噪声抹掉（否则中文重复永远检测不到） |
| sort 静态不变量 | 生产代码里不能出现 ``sort=`` 实参（AST 级检查） |

## 边界

真实质量（召回率、上游数据变差）仍然只能靠 ``verify_search_quality.py``
联网跑。这里锁的是**判据本身的行为**：同样的输入永远得到同样的判定。
两者职责不同，缺一不可。
"""
from __future__ import annotations

# 直接 import 门禁脚本的实现。它模块级无副作用（不联网、不读 .env），
# import 约 0.2s，见文件顶部的说明。
from tools.verify_search_quality import (
    THRESHOLDS,
    build_group_record,
    check_no_sort_in_production,
    doi_base,
    doi_key,
    find_duplicates,
    judge,
    normalize_title_key,
    query_family,
    term_hit_rate,
)


# ---------------------------------------------------------------------------
# 样本构造：用生产真实的证据类型，不要用 dict 图省事
# ---------------------------------------------------------------------------

def _evidence(title: str, doi: str = "", citations: int = 0, unique_id: str = ""):
    """构造一条 SciverseEvidence。

    刻意用生产类型而不是 ``dict``：``find_duplicates`` 同时支持两者（``dict``
    是为了跨源候选），但用真类型才能顺带验证「属性名没被改掉」。
    """
    from core.tools.sciverse_search import SciverseEvidence

    return SciverseEvidence(
        doc_id="",
        unique_id=unique_id or f"paper:{doi or title[:12]}",
        title=title,
        doi=doi or None,
        citation_count=citations,
    )


def _spec(domain: str = "security", wording: str = "standard", lang: str = "en") -> dict:
    """一组查询规格（字段与门禁脚本的 MATRIX 一致）。"""
    return {
        "domain": domain,
        "wording": wording,
        "query_en": "federated learning backdoor attack",
        "query_zh": "联邦学习后门攻击",
        "run_lang": lang,
    }


def _record(spec, papers, *, status="ok", raw_count=None, degraded="", error_class=""):
    """按真实流程建一条组记录（含覆盖率、被引统计、重复检测）。"""
    return build_group_record(
        spec,
        status=status,
        papers=papers,
        raw_count=len(papers) if raw_count is None else raw_count,
        error_class=error_class,
        degraded=degraded,
        elapsed_ms=1.0,
    )


def _verdict(spec, papers, **kwargs) -> str:
    return judge(_record(spec, papers, **kwargs), spec["run_lang"])["verdict"]


def _codes(spec, papers, **kwargs) -> list[str]:
    return [r["code"] for r in judge(_record(spec, papers, **kwargs), spec["run_lang"])["reasons"]]


# ===========================================================================
# 1. sort 退化：最贵的一个坑，必须能判出来
# ===========================================================================

def test_sort_degradation_is_failed_not_passed():
    """传 sort 后返回高被引无关经典论文，必须判 FAIL。

    实测形态：状态 ok、条数正确、摘要齐全，只有读标题才发现全错。
    这类「看起来正常的零结果/错误结果」是最难靠肉眼发现的，所以判据必须
    自己扛住——不能因为 status=ok 就放过。
    """
    degraded = [
        _evidence("Deep Residual Learning for Image Recognition",
                  "10.1109/cvpr.2016.90", 333630),
        _evidence("Random Forests", "10.1023/a:1010933404324", 112214),
        _evidence("PROTEIN MEASUREMENT WITH THE FOLIN PHENOL REAGENT",
                  "10.1016/s0021-9258(19)52451-6", 98432),
    ]
    rec = _record(_spec(), degraded)
    result = judge(rec, "en")
    assert result["verdict"] == "FAIL"
    assert "hit_fail" in [r["code"] for r in result["reasons"]]


def test_healthy_results_pass_without_citation_warning():
    """健康结果必须 PASS，且不报被引异常。

    这条是防「判据越来越激进」的闸门：只锁正向误判的话，检测器一路加严
    也会全绿，最后真实数据上全是假警报，人就开始无视报告。
    """
    healthy = [
        _evidence("BaFFLe: Backdoor Detection in Federated Learning via Image Encoding",
                  "10.1/baffle", 6),
        _evidence("Silent Poisoning Attacks against Federated Learning",
                  "10.1/silent", 8),
        _evidence("RBBD: Robust Backdoor Detection for Federated Learning",
                  "10.1/rbbd", 5),
    ]
    rec = _record(_spec(), healthy)
    result = judge(rec, "en")
    assert result["verdict"] == "PASS", result["reasons"]
    assert "citation_warn" not in [r["code"] for r in result["reasons"]]


# ===========================================================================
# 2. 被引截断：命中率会漏，中位数不会
# ===========================================================================

def test_high_hit_rate_with_classic_papers_is_warned_by_citation():
    """命中率满分但全是高被引经典论文，必须被判出来。

    实测踩过：``differential privacy budget composition`` 退化时命中率仍有
    88%，只看命中率会放过。被引中位数是那一次的救命判据——健康上限 9.0，
    退化下限 328.5，差 36 倍。
    """
    classic = [
        _evidence("Differential Privacy in Federated Learning", "10.1/c1", 1200),
        _evidence("Differential Privacy: A Survey of Privacy", "10.1/c2", 900),
        _evidence("Differential Privacy Budget Composition", "10.1/c3", 600),
        _evidence("Differential Privacy and Federated Learning", "10.1/c4", 300),
    ]
    codes = _codes(_spec(), classic)
    assert "citation_warn" in codes, codes


def test_citation_rule_needs_both_median_and_max():
    """被引判据必须「中位数高 **且** max 高」同时成立。

    只用一个会双向出错：单看中位数会误伤「一半经典一半新」的正常组；单看
    max 会被单条超高分拉偏（实测健康组 max 最高 728，单独用 max>500 会误伤）。
    """
    cfg = THRESHOLDS["citation"]
    assert cfg["median_gt"] < cfg["max_gt"], "中位数阈值应远低于 max 阈值"
    assert cfg["min_samples"] >= 3, "样本太少时中位数没有统计意义"


# ===========================================================================
# 3. 去重缺口：生产必须合并，这里锁回归
# ===========================================================================

def test_same_title_missing_doi_is_merged(monkeypatch):
    """同题、一条有 DOI 一条没有 → 必须合并成一条并写 degraded。

    这是修复前最普遍的缺口：在一份 20 组真实查询的报告里，12 处缺口有 7 处
    属此类。断言同时检查 ``degraded`` 有内容——用户需要知道「这里并过」，
    否则他会以为自己只搜到了 N 条。
    """
    from core.tools import sciverse_source as source

    title = "Taurus: Accelerating Out-of-Core Graph Neural Network Inference"
    rows = [
        _evidence(title, "10.48550/arxiv.2607.17374", 0, unique_id="paper:X1"),
        _evidence(title, "", 0, unique_id="paper:X2"),
    ]
    result = _run_source(monkeypatch, source, rows)
    assert len(result) == 1
    assert "已合并" in result.degraded


def test_same_title_without_any_doi_is_merged(monkeypatch):
    """两条都没 DOI、unique_id 不同 → 仍必须按标题合并。"""
    from core.tools import sciverse_source as source

    title = "Solid-state electrolytes in Lithium-Sulfur Batteries"
    rows = [
        _evidence(title, "", 0, unique_id="paper:A1"),
        _evidence(title, "", 0, unique_id="paper:A2"),
    ]
    result = _run_source(monkeypatch, source, rows)
    assert len(result) == 1


def test_pdf_render_suffix_is_stripped_before_merge(monkeypatch):
    """``/pdf`` 是落地页后缀，不是 DOI 的一部分，剥掉后必须合并。"""
    from core.tools import sciverse_source as source

    title = "Classification and solution of large language model hallucination"
    rows = [
        _evidence(title, "10.1051/itmconf/20258001035/pdf", 0, unique_id="paper:P1"),
        _evidence(title, "10.1051/itmconf/20258001035", 3, unique_id="paper:P2"),
    ]
    result = _run_source(monkeypatch, source, rows)
    assert len(result) == 1, "渲染后缀没有被剥掉，同一篇留了两条"


def test_doi_shape_guard_prevents_over_stripping():
    """剥后缀不能把合法 DOI 剥残。

    ``10.1000/pdf`` 是一个合法 DOI（pdf 是后缀名，不是落地页视图）。若不加
    「剥完仍匹配 DOI 形状」这道判断，它会被剥成 ``10.1000`` —— 于是所有
    ``10.1000/*`` 的论文都会被归一成同一篇。

    断言必须打到**生产**的 ``_strip_doi_render_suffix``，不能只测审计器的
    ``doi_base``：两者是两份实现，审计器有守卫不代表生产有。实测确认过——
    把生产的守卫删掉，只断言 ``doi_base`` 的测试一个都不会红。
    """
    from core.tools.sciverse_source import _strip_doi_render_suffix

    assert _strip_doi_render_suffix("10.1000/pdf") == "10.1000/pdf", (
        "形状守卫失效：合法 DOI 被剥成了残值"
    )
    assert _strip_doi_render_suffix("10.1051/itmconf/20258001035/pdf") == (
        "10.1051/itmconf/20258001035"
    )
    # 审计器那份也要对，两边共用同一套规则，不能各自漂移。
    assert doi_base("10.1000/pdf") == "10.1000/pdf"
    assert doi_base("10.1051/itmconf/20258001035/pdf") == "10.1051/itmconf/20258001035"


# ===========================================================================
# 4. 版本对：必须**不**合并，否则丢失版本信息
# ===========================================================================

def test_version_pair_is_not_merged(monkeypatch):
    """同题异 DOI 是版本对，生产有意保留两条。

    DistDGL 会议版与预印本标题逐字相同，但用户需要知道手里是哪一版。
    合并它们等于静默丢信息，比留重复更糟。
    """
    from core.tools import sciverse_source as source

    title = "DistDGL: Distributed Graph Neural Network Training for Billion-Scale Graphs"
    rows = [
        _evidence(title, "10.1109/ia351965.2020.00011", 200, unique_id="paper:D1"),
        _evidence(title, "10.48550/arxiv.2010.05337", 180, unique_id="paper:D2"),
    ]
    result = _run_source(monkeypatch, source, rows)
    assert len(result) == 2, "版本对被误合并，丢失了「会议版 / 预印本」这个信息"


def test_near_duplicate_titles_are_not_merged(monkeypatch):
    """标题相似但确实不同的两篇，绝不能合并。

    修「同题合并」最危险的副作用就是把近题论文并掉。这两篇共享前 8 个词、
    只差最后的名词（因果推理 vs 因果发现），是真实检索里的常见形态。
    """
    from core.tools import sciverse_source as source

    rows = [
        _evidence("Causal Inference in Observational Studies with Latent Confounders",
                  "", 12, unique_id="paper:N1"),
        _evidence("Causal Discovery in Observational Studies with Latent Confounders",
                  "", 7, unique_id="paper:N2"),
    ]
    result = _run_source(monkeypatch, source, rows)
    assert len(result) == 2


# ===========================================================================
# 5. 中文：汉字不能被当噪声抹掉
# ===========================================================================

def test_chinese_titles_keep_han_characters_when_normalized():
    """中文标题归一后必须保留汉字。

    踩过的坑：归一正则写成 ``[^a-z0-9]+`` 会把汉字全抹掉，于是
    「基于GPU的分子动力学…」与「基于GPU的深度学习…」都变成 ``"gpu"``，
    两篇无关论文被静默合并成一条；纯中文标题被抹成空串，中文重复永远
    检测不到。同一个坑在生产和审计器里各踩了一次。

    **必须分别测两份实现**：断言只打 ``normalize_title_key``（审计器的）时，
    把生产的 ``_TITLE_NOISE`` 改回 ASCII，测试依然全绿——实测确认过。
    两份实现各有各的用处：生产决定「结果里留几条」，审计器决定「报告里报
    几条」，任何一份退回去都要能被抓住。
    """
    from core.tools.sciverse_source import _normalized_title

    cases = [
        ("基于GPU的分子动力学势函数及结构特征量模拟系统", "分子动力学"),
        ("基于GPU的深度学习推荐系统优化算法研究", "深度学习"),
        ("锂硫固态电池循环稳定性研究", "锂硫固态电池"),
    ]
    for title, must_keep in cases:
        key = _normalized_title(_evidence(title))
        assert key, f"生产归一后变成空串（汉字被抹掉）：{title!r}"
        assert must_keep in key, f"生产归一后丢了汉字片段 {must_keep!r}：{key!r}"

    # 两份不同论文归一后必须不同——这是「不能被静默合并」的根。
    left = _normalized_title(_evidence("基于GPU的分子动力学势函数及结构特征量模拟系统"))
    right = _normalized_title(_evidence("基于GPU的深度学习推荐系统优化算法研究"))
    assert left != right, f"两篇不同中文论文归一出同一键：{left!r}"

    # 审计器那份同样要保留汉字，否则报告里的中文重复恒为 0。
    assert normalize_title_key("锂硫固态电池循环稳定性研究") != ""
    assert "分子动力学" in normalize_title_key("基于GPU的分子动力学势函数")


def test_chinese_duplicates_are_detected():
    """中文重复必须能被检测出来（审计器不能只对英文有效）。"""
    title = "习惯性遗忘:大语言模型幻觉的结构性根源"
    dups = find_duplicates([
        _evidence(title, "10.1/zh1", 3),
        _evidence(title, "", 9),
    ])
    assert dups["dedupe_gap_pairs"] == 1 or dups["duplicate_count"] == 1
    assert dups["duplicate_count"] >= 1


# ===========================================================================
# 6. 重复分类：责任方不同，不能混
# ===========================================================================

def test_render_suffix_is_gap_but_supplement_is_not():
    """``/pdf`` 算缺口，``.sNNN`` 算补充材料——两者责任方不同。

    这曾是本审计流程里最隐蔽的一处假阴性：为了让审计器「认得同一篇」而把
    ``doi_base`` 也剥 ``/pdf``，结果生产**没修**时两条会被归成 supplement、
    ``dedupe_gap_pairs=0``，缺陷从此检不出来。

    修法是拆成两个键：``doi_base``（判断算不算同一篇，剥全部后缀）与
    ``doi_key``（判断性质与责任方，只剥 ``.sNNN``）。
    """
    pdf_pair = [
        _evidence("Classification and solution of large language model hallucination",
                  "10.1051/itmconf/20258001035/pdf", 0),
        _evidence("Classification and solution of large language model hallucination",
                  "10.1051/itmconf/20258001035", 3),
    ]
    real_supplement = [
        _evidence("Stable Cycling Lithium-Sulfur Solid Batteries",
                  "10.1021/acsami.9b03726", 109),
        _evidence("Stable Cycling Lithium-Sulfur Solid Batteries",
                  "10.1021/acsami.9b03726.s001", 0),
    ]

    pdf_dups = find_duplicates(pdf_pair)
    assert pdf_dups["dedupe_gap_pairs"] == 1
    assert pdf_dups["supplement_pairs"] == 0

    supp_dups = find_duplicates(real_supplement)
    assert supp_dups["supplement_pairs"] == 1
    assert supp_dups["dedupe_gap_pairs"] == 0

    # 两个键的分工本身也要锁住，否则有人「简化」成一个就全塌了。
    assert doi_base("10.1051/itmconf/20258001035/pdf") == "10.1051/itmconf/20258001035"
    assert doi_key("10.1051/itmconf/20258001035/pdf") == "10.1051/itmconf/20258001035/pdf"


def test_supplement_pairs_are_not_counted_as_gap():
    """补充材料被判缺口会造成「永远修不掉」的假警报。

    生产按设计就合并 ``.sNNN``，所以它不该出现在输出里；万一出现，也属于
    已知的合并行为，不是「该合而未合」。
    """
    dups = find_duplicates([
        _evidence("Stable Cycling Lithium–Sulfur Solid Batteries",
                  "10.1021/acsami.9b03726", 109),
        _evidence("Stable Cycling Lithium-Sulfur Solid Batteries",
                  "10.1021/acsami.9b03726.s001", 0),
        _evidence("Stable Cycling Lithium-Sulfur Solid Batteries",
                  "10.1021/acsami.9b03726.s002", 0),
    ])
    assert dups["supplement_pairs"] == 2
    assert dups["dedupe_gap_pairs"] == 0


# ===========================================================================
# 7. 跨源合并与 sort 静态不变量
# ===========================================================================

def test_cross_source_merge_by_doi_ignores_case():
    """同 DOI 不同大小写必须归并成一条，并记下两个来源。

    跨源合并的键是归一化 DOI（小写）。若这里区分大小写，openalex 的
    ``10.1016/J.COSE...`` 与 sciverse 的 ``10.1016/j.cose...`` 会各留一条，
    用户看到同一篇论文出现两次。
    """
    from core.research_tasks.normalize import dedupe_candidates

    merged = dedupe_candidates([
        {"title": "Federated learning backdoor attack detection with persistence diagram",
         "doi": "10.1016/j.cose.2023.103557", "source": "openalex", "query": "q1"},
        {"title": "Federated learning backdoor attack detection with persistence diagram",
         "doi": "10.1016/J.COSE.2023.103557", "source": "sciverse", "query": "q1"},
    ])
    assert len(merged) == 1
    assert len(merged[0].get("sources") or []) == 2


def test_production_never_passes_sort():
    """AST 级检查：生产代码里不能出现 ``sort=`` 实参。

    为什么用静态检查而不是运行时断言：``sort`` 一旦传进去，返回的仍是
    HTTP 200、条数正确、摘要齐全，**运行时不报任何错**，只有读标题才能发现
    全错。静态检查能在提交前就拦住，而且不需要 token。

    这条测试的价值在于「防止有人觉得排序更好又加回去」。注释里的历史说明
    容易被删，测试不容易。
    """
    result = check_no_sort_in_production()
    assert result["ok"], f"生产代码出现 sort 实参：{result['findings']}"


# ===========================================================================
# 8. 判定边界：零结果与解析失败不能互相掩盖
# ===========================================================================

def test_zero_result_with_raw_count_is_failed():
    """服务端返回了原文却把结果丢光 → FAIL，不是「没搜到」。

    这两种情况必须区分：前者是代码 bug（解析/过滤写坏了），后者是库里
    确实没有。混在一起会让人以为「这个方向没文献」。
    """
    codes = _codes(_spec(), [], raw_count=10)
    assert "drained" in codes


def test_real_zero_result_is_warn_not_fail():
    """真的零结果只判 WARN。"""
    codes = _codes(_spec(), [], raw_count=0)
    assert "empty_result" in codes
    assert _verdict(_spec(), [], raw_count=0) == "WARN"


def test_chinese_zero_result_is_warn_not_fail():
    """中文零结果单独标 zh_zero，不判 FAIL。

    英文为主的库上中文召回天然偏低，属可接受的产品现实，需人工判断而非
    红灯。但 raw_count>0 而 count=0 仍判 FAIL（与语言无关）。
    """
    result = judge(_record(_spec(wording="chinese", lang="zh"), [], raw_count=0), "zh")
    assert result["verdict"] == "WARN"
    assert result["zh_zero_result"] is True


def test_query_family_detects_chinese():
    """阈值要按语言选：中文和英文不能共用一套命中率阈值。"""
    assert query_family("图神经网络可扩展性") == "cjk"
    assert query_family("graph neural network scalability") == "latin"


# ===========================================================================
# 9. 命中率指标本身：饱和平均覆盖率
# ===========================================================================

def test_term_hit_rate_ignores_long_query_length_bias():
    """长查询不该因为分母大而被系统性压低。

    这是指标本身踩过的坑：第一版用「朴素平均覆盖率」，长句里 nobody /
    notices 这类功能词占了分母，于是正常结果也只得低分，首轮 3 个 FAIL 里
    2 个是假警报。改用饱和平均覆盖率后，健康组 0.657~1.0 与退化组
    0.0~0.40 完全不重叠。
    """
    long_query = (
        "why does a graph neural network trained on a billion scale graph "
        "still fail to generalise to unseen nodes"
    )
    on_topic = [
        "Scaling Graph Neural Networks to Billion-Scale Graphs",
        "Generalisation of Graph Neural Networks to Unseen Nodes",
        "Training Graph Neural Networks on Large-Scale Graphs",
    ]
    hit = term_hit_rate(long_query, on_topic)
    assert hit > 0.5, f"长查询下正常结果被判低分：{hit}"


def test_term_hit_rate_flags_off_topic_titles():
    """离题标题必须拿低分。"""
    hit = term_hit_rate(
        "federated learning backdoor attack",
        ["Deep Residual Learning for Image Recognition", "Random Forests"],
    )
    assert hit < 0.3, f"离题标题拿到高分：{hit}"


# ---------------------------------------------------------------------------
# 辅助：把 rows 喂给 search_sciverse（零网络）
# ---------------------------------------------------------------------------

def _run_source(monkeypatch, source, rows):
    """在不出网的前提下调用 ``search_sciverse``。

    patch 两个点：``is_available``（没有 token 的环境会直接返回空）与
    ``search_meta_results``（真正出网的那层）。用 pytest 的 ``monkeypatch``
    而不是手写 try/finally：它在用例结束时无条件还原，某个断言失败也不会
    把 mock 泄漏给后面的用例（这类污染会表现为「单独跑绿、批跑红」，
    排查成本极高）。
    """
    from core.tools.search_result import SearchResults

    monkeypatch.setattr(source, "is_available", lambda: True)
    monkeypatch.setattr(
        source,
        "search_meta_results",
        lambda **kwargs: SearchResults(list(rows), raw_count=len(rows)),
    )
    return source.search_sciverse("test query", max_results=10)


# ===========================================================================
# 10. 输出的 DOI 与链接必须干净（去重键修了不等于输出修了）
# ===========================================================================

def test_meta_dict_outputs_clean_doi_and_url():
    """``to_meta_dict`` 必须剥掉落地页后缀，否则用户拿到 404 链接。

    这是一类特别容易漏的修法：去重键那边剥了 ``/pdf``，结果里不再重复，
    但 ``doi`` / ``url`` 字段仍取原文。用户点
    ``https://doi.org/10.1051/itmconf/20258001035/pdf`` **会 404** ——
    重复修好了，链接坏了。

    所以「修去重」和「修输出」是两件事，必须各有一条断言。
    """
    from core.tools.sciverse_search import SciverseEvidence

    evidence = SciverseEvidence(
        doc_id="", unique_id="u1", title="Classification and solution of LLM hallucination",
        doi="10.1051/itmconf/20258001035/pdf", citation_count=0,
    )
    meta = evidence.to_meta_dict()
    assert meta["doi"] == "10.1051/itmconf/20258001035"
    assert meta["url"] == "https://doi.org/10.1051/itmconf/20258001035"


def test_meta_dict_keeps_legit_pdf_suffix_doi():
    """``10.1000/pdf`` 是合法 DOI（pdf 是后缀名），不能被剥成 ``10.1000``。"""
    from core.tools.sciverse_search import SciverseEvidence

    evidence = SciverseEvidence(
        doc_id="", unique_id="u2", title="Some Paper",
        doi="10.1000/pdf", citation_count=0,
    )
    assert evidence.to_meta_dict()["doi"] == "10.1000/pdf"


def test_normalize_doi_strips_render_suffix_for_cross_source_merge():
    """跨源归一也要剥：两个来源对同一篇给出 ``/pdf`` 与无后缀时须并成一条。"""
    from core.research_tasks.normalize import normalize_doi
    from core.research_tasks.normalize import dedupe_candidates

    assert normalize_doi("10.1051/itmconf/20258001035/pdf") == "10.1051/itmconf/20258001035"
    assert normalize_doi("10.1000/pdf") == "10.1000/pdf"

    merged = dedupe_candidates([
        {"title": "Classification and solution of large language model hallucination",
         "doi": "10.1051/itmconf/20258001035/pdf", "source": "sciverse", "query": "q"},
        {"title": "Classification and solution of large language model hallucination",
         "doi": "10.1051/itmconf/20258001035", "source": "openalex", "query": "q"},
    ])
    assert len(merged) == 1
    assert merged[0]["doi"] == "10.1051/itmconf/20258001035"


def test_search_sciverse_cleans_doi_on_record_not_only_on_key(monkeypatch):
    """去重后保留下来的记录，``doi`` 字段本身也必须已剥后缀。

    只把后缀剥在**去重键**里是半修：条数对了，但输出的 ``doi`` 仍是
    ``.../pdf``，任何直接读 ``evidence.doi`` 的下游（拼链接、入库、跨源
    比对）都会拿到脏值。这里锁的是记录本身。
    """
    from core.tools import sciverse_source as source

    rows = [
        _evidence("Classification and solution of large language model hallucination",
                  "10.1051/itmconf/20258001035/pdf", 0, unique_id="paper:P1"),
    ]
    result = _run_source(monkeypatch, source, rows)
    assert len(result) == 1
    assert result[0].doi == "10.1051/itmconf/20258001035"


def test_search_sciverse_keeps_legit_pdf_doi_on_record(monkeypatch):
    """净化记录 DOI 时不能伤到合法 DOI（``10.1000/pdf``）。"""
    from core.tools import sciverse_source as source

    rows = [_evidence("Some Paper With A Puzzling DOI", "10.1000/pdf", 0, unique_id="paper:Q")]
    result = _run_source(monkeypatch, source, rows)
    assert result[0].doi == "10.1000/pdf"
