#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""检索质量验证（手动运行；**会真实联网并消耗 Sciverse 配额**）。

和 ``tests/test_search_quality.py`` 的分工
------------------------------------------
``tests/test_search_quality.py`` 是**日常防线**：它 import 本脚本的 ``judge``
/ ``find_duplicates`` / ``term_hit_rate``（故意不复制，避免两份判据漂移），
喂固定样本，零网络零 token，秒级跑完，进 pytest 就能进 CI。

本脚本是**深度体检**：真实联网、20 组 × 多种措辞、消耗约 28 次配额、约 112
秒。它能发现 pytest 发现不了的东西——上游改了排序、某个领域的召回整体变差、
中文召回突然掉到 0。这些需要真实数据，固定样本永远测不出来。

两者的边界要说清：

- 判据逻辑是否还正确 → pytest（快，每次改动都跑）；
- 真实检索质量是否变差 → 本脚本（慢，定期或怀疑有问题时跑）。

**不要把本脚本的逻辑复制进测试**。上一轮就因为审计器和生产各有一份 DOI
正则，导致审计器比生产聪明、把真缺陷放过（``/pdf`` 被归成 ``supplement``，
缺口归零）。同理，测试里也不要抄一份判据——直接 import。

为什么需要这个脚本
------------------
现有测试只证明「链路能跑通」：状态 ok、条数正确、摘要齐全。但真实存在的
退化恰好在这三个信号全部正常时就发生了——本脚本的存在理由就是抓这种
「看起来成功、内容其实是错的」的退化。已实测复现的两类：

1. **sort 退化**：``meta-search`` 一旦传 ``sort``，``query`` 就从「相关性
   检索」退化为「宽松命中过滤 + 按字段排序」。实测同一查询
   ``federated learning backdoor attack``：

   ============  ====================  ======================
   调用方式       返回内容               被引中位数 / 最大值
   ============  ====================  ======================
   不传 sort      BaFFLe、Silent        0.5 / 8
                  Poisoning 等高相关
   传 sort        某综述、ResNet、       328.5 / 1535（更极端
   (citation)     Random Forests        的查询到 112214 / 333630）
   ============  ====================  ======================

   两种调用都是 ``status=ok``、条数都正确。只有把标题读一遍才发现全错。
   所以判定不能只看状态与条数，必须用**内容相关度**这种机器可判信号。

2. **补充材料 / 同文异 DOI 重复**：同一篇论文会被服务端拆成多条。实测
   ``solid electrolyte interphase lithium metal anode`` 100 条里 4 条是
   ``.s001``/``.s002`` 补充材料，与正文 DOI 同时出现；另外
   ``10.1002/anie.201708746`` 与 ``10.1002/ange.201708746``（Angewandte
   英文版 / 德语版）标题完全相同却是两个 DOI——生产去重按 DOI 优先，
   这一对**没有被合并，且 ``degraded`` 为空**，属于静默重复。

判定思路
--------
每条结果按四类机器可判信号打分，取最严重的一档：

- 状态类：``status=error``（除 ``not_configured``）或 ``count=0`` 但
  ``raw_count>0``（有原始条目却全被丢弃 = 解析/过滤吃掉了结果）；
- 内容类：``term_hit_rate``（查询词在标题中的命中率），抓 sort 退化；
- 影响力分布类：``citation_median`` / ``citation_max``，抓「返回了一堆被引
  几十万的经典名文」这种排序泄漏；
- 重复类：``duplicate_count>0`` 且 ``degraded`` 为空，抓静默重复。

阈值来源（不是拍脑袋）
----------------------
下表是本机 2026-12 对 Sciverse 实测（n=10/组）的 ``term_hit_rate`` 分布：

============================  =========  ==================
查询（措辞）                   不传 sort   传 sort（退化）
============================  =========  ==================
federated learning backdoor
  attack（标准术语）              1.000      0.675
robust ... against sybil
  （加修饰词）                    0.771      0.029
how do graph neural network
  ...（长句/口语）                0.690      0.030
联邦学习后门攻击（中文）          0.829      0.357
锂硫固态电池循环稳定性（中文）    0.460      0.210
图神经网络过平滑问题（中文）      0.511      0.378
============================  =========  ==================

由此确定：

- **拉丁词查询**沿用方案默认 ``<0.50 FAIL`` / ``0.50–0.90 WARN``。实测相关
  结果最低 0.690、退化结果最高 0.675，0.50 这条线把「明显跑偏」判死，
  0.675 判 WARN（它确实已经偏了，但还不该直接判死），与方案一致。
- **中文查询阈值下调为 ``<0.35 FAIL`` / ``0.35–0.65 WARN``**。原因不是放宽
  标准，而是指标在中文上系统性偏低：中文按**汉字 bigram** 比对，而中文
  标题常带英文副标题、术语写法差异大（「锂硫固态电池」vs「固态锂硫电池」），
  实测相关结果只有 0.460。若照搬 0.50，会把「锂硫固态电池循环稳定性」
  这种真实有效的结果误判为 FAIL——那是假警报，比漏报更消耗信任。
  下调后相关结果（0.46/0.511/0.537/0.829）全部落在 PASS/WARN，退化结果
  （0.210）判 FAIL，(0.357/0.378) 判 WARN。
- **被引分布**沿用 ``median>100 且 max>50000`` 同时成立才 WARN。单个条件会被
  高被引领域的正常结果误伤（综述本来就上万引），两个同时成立基本只可能是
  「按被引排序」泄漏进来的经典名文。
- **重复**沿用 ``duplicate_count>0 且 degraded 为空`` WARN。去重已合并过就会
  写 ``degraded``，为空说明**漏合**——这才是要抓的。

中文零结果
----------
``中文查询 + count=0 + raw_count=0`` 只**单独标记** ``zh_zero_result`` 并判
WARN，不判 FAIL：中文检索在英文为主的库上召回天然更差，零结果是可接受的
产品现实，需要的是记录与人工判断，不是红灯。但 ``raw_count>0`` 而 ``count=0``
仍判 FAIL——那说明服务端返回了东西却被我们丢光了，与语言无关。

配额
----
Sciverse 官方 30 次/分钟。本脚本用「滚动窗口 + 最小间隔」双保险：

- 最小间隔 2.2s（约 27 次/分钟）；
- 滚动 60s 窗口内不超过 30 次（含）。

默认一轮配额预算 = 20（Phase A）+ 3（sort 探测）+ 5（Phase B）= **28 次**，
刻意留 2 次余量，避免与人工调试撞线。实跑会在报告里写实际消耗。

用法
----
::

    # 全量（默认，真实联网，约 28 次 Sciverse 配额）
    python tools/verify_search_quality.py

    # 只跑固定夹具回归（不联网、不耗配额，改检测逻辑后先跑这个）
    python tools/verify_search_quality.py --self-check

    # 英文报告
    python tools/verify_search_quality.py --lang en

    # 冒烟：只跑 4 组，确认链路
    python tools/verify_search_quality.py --max-groups 4

产物：``reports/search-quality-<YYYYMMDD>.json`` 与同名 ``.md``。
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import statistics
import sys
import time
import unicodedata
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

REPORTS_DIR = PROJECT_ROOT / "reports"

# ===========================================================================
# 阈值与依据（报告里会原样输出，便于复核）
# ===========================================================================

THRESHOLDS: dict[str, Any] = {
    "metric": {
        "name": "saturating_mean_coverage",
        "saturation": 0.5,
        "note": (
            "term_hit_rate = 每条标题覆盖查询词比例 ÷ 0.5 后封顶 1.0，再取平均。"
            "换过两版：朴素平均覆盖率（长句虚词偏差，误判 2 组 FAIL）→ 并集覆盖率"
            "（sort 退化时仍给 0.675，太乐观）→ 饱和平均覆盖率（当前）。"
        ),
    },
    "latin": {
        "hit_fail": 0.50,
        "hit_warn": 0.90,
        "basis": (
            "指标是饱和平均覆盖率（每条标题覆盖查询词一半即算切题，见 term_hit_rate）。"
            "首轮真实数据校准：标准术语 1.000、加修饰词 0.978-1.000、长句 0.657-0.964、"
            "sort 退化 0.000-0.400。正常结果与退化结果之间没有重叠（最低 0.657 vs "
            "最高 0.400），0.50 落在空隙里；0.50-0.90 判 WARN 是因为长句检索的相关性"
            "确实更松（0.657-0.964 全落在这一段），值得人工复核但不算失败。"
        ),
    },
    "cjk": {
        "hit_fail": 0.35,
        "hit_warn": 0.65,
        "limited": True,
        "basis": (
            "中文用汉字 bigram 匹配，实测相关结果 0.713-0.989、退化结果 0.400，"
            "阈值 0.35/0.65 落在两者之间。但**这是本脚本最弱的一环，已知局限**："
            "bigram 无法区分「共享泛词的离题结果」——查询「图神经网络可扩展性」时，"
            "返回「P2P网络带宽可扩展性」「IP网络QoS可扩展性」这类标题，"
            "共享 网络/可扩/扩展/展性 等 bigram，得分可达 1.0，而真正讨论图神经网络的"
            "只有 2 条。实测过 trigram 与混合方案：trigram 能把离题压到 0.657，"
            "但会把真实相关结果「锂硫固态电池循环稳定性」压到 0.25-0.33——中文无空格，"
            "n-gram 切分会破坏词语边界，两种误差无法同时消掉。"
            "结论：中文命中率只作**召回量级参考**，其 FAIL 需人工复核确认；"
            "英文查询的阈值判定可靠（正常 0.657-1.0 vs 退化 0.0-0.4，无重叠）。"
        ),
    },
    "citation": {
        "median_gt": 50,
        "max_gt": 500,
        "min_samples": 3,
        "basis": (
            "收紧了方案给的默认值（median>100 且 max>50000）。依据是两轮真实分布："
            "健康结果 20 组被引中位数最大 9.0（中位 0.5）、最大值最大 728；"
            "sort 退化结果中位数 328.5/131799、最大值 1535/262352。"
            "原阈值两个门限都过松，第一轮就漏了 security/standard——退化后命中率仍是"
            "1.0、中位数 328.5、max 1535，因 max 未到 50000 而完全没报警。"
            "**中位数是主判据**：健康上限 9.0 与退化下限 328.5 之间差 36 倍，"
            "50 这条线两边都很宽松。max>500 只作辅助——它的作用是排除"
            "「小样本被单条超高分拉偏」的情况；实测健康组 max 最高 728，若单独用 max "
            "判会误伤，所以必须与中位数同时成立。两轮实测中，健康组没有任何一组同时"
            "满足两个条件。min_samples=3：样本更少时中位数没有统计意义。"
        ),
    },
    "duplicate": {
        "basis": (
            "只看「该合而未合」的 dedupe_gap_pairs>0 且 degraded 为空。"
            "判据形态：同一标题下，只要有一条缺 DOI（或 DOI 只差渲染后缀），"
            "生产就必须合并；两条都有不同且非空的 DOI 则属版本对，"
            "生产有意保留、不计缺口。"
            "版本对的理由是：arXiv 预印本、Angewandte 德国版/国际版、会议版/期刊版"
            "都是同一工作的不同出版记录，无 crosswalk 就无从判断同篇，"
            "而用户需要知道手里这份是哪个版本（见 _merge_by_identical_title 的硬前提）。"
            "若不分类型一律 WARN，首轮 17/20 组全降级，监控会被人无视。"
            "三个可复现成因已修复并各有一条回归夹具锁定："
            "① 一条有 DOI、一条没有；"
            "② 两条都没有 DOI（unique_id 不同）；"
            "③ 10.1051/.../pdf 这类落地页后缀被当成 DOI 的一部分。"
            "分类规则也修过一次：早先只把「arXiv+期刊」认作版本对，"
            "把 anie/ange 这类同样不该合并的组合误记成缺口，"
            "而这些记录生产永不合并、永远算不掉，会稀释真缺口的信号。"
            "因此缺口数的跨版本对比须注意：分类修正本身也会让这个数下降。"
            "已知盲区：「两条都有不同 DOI」一律算版本对，但上游偶尔会把同一篇"
            "重复上传成两个独立记录（实测 Zenodo 相邻 record 号、标题逐字相同，"
            "如 10.5281/zenodo.21994086 与 ...985）。这种在去重层无法与"
            "「同一工作的两个独立出版记录」区分，保守起见仍算版本对、不计缺口。"
            "若这类样本变多，说明是上游数据质量问题，应在上游处理而不是放宽判据。"
        ),
    },
    "zh_zero": {
        "basis": (
            "中文零结果只单独标记 zh_zero_result 并判 WARN，不判 FAIL："
            "英文为主的库上中文召回天然偏低，属可接受的产品现实，需人工判断而非红灯。"
            "但 raw_count>0 而 count=0 仍判 FAIL（服务端返回了却被丢光，与语言无关）。"
        ),
    },
}

RATE_PER_MINUTE = 30
MIN_INTERVAL_SECONDS = 2.2
DEFAULT_PAGE_SIZE = 10

# ===========================================================================
# 测试矩阵：5 领域 × 4 措辞；每组同时带 en / zh 两版（分别记录）
# ===========================================================================

WORDINGS = ("standard", "modified", "chinese", "long")

MATRIX: list[dict[str, str]] = [
    # ---------------- computer_science ----------------
    {
        "domain": "computer_science", "wording": "standard",
        "query_en": "graph neural network scalability",
        "query_zh": "图神经网络可扩展性",
        "run_lang": "en",
    },
    {
        "domain": "computer_science", "wording": "modified",
        "query_en": "scalable training of graph neural networks on billion-edge graphs",
        "query_zh": "十亿边规模图神经网络的可扩展训练优化",
        "run_lang": "en",
    },
    {
        "domain": "computer_science", "wording": "chinese",
        "query_en": "scalability bottleneck of graph neural networks on large-scale graphs",
        "query_zh": "大规模图上图神经网络的可扩展性瓶颈",
        "run_lang": "zh",
    },
    {
        "domain": "computer_science", "wording": "long",
        "query_en": "why does training a graph neural network on a huge graph become slow and how can we make it faster",
        "query_zh": "训练超大规模图神经网络为什么会变得很慢，怎样才能让它快起来",
        "run_lang": "en",
    },
    # ---------------- ai ----------------
    {
        "domain": "ai", "wording": "standard",
        "query_en": "large language model hallucination",
        "query_zh": "大语言模型幻觉",
        "run_lang": "en",
    },
    {
        "domain": "ai", "wording": "modified",
        "query_en": "retrieval augmented generation reduces large language model hallucination",
        "query_zh": "检索增强生成缓解大语言模型幻觉",
        "run_lang": "en",
    },
    {
        "domain": "ai", "wording": "chinese",
        "query_en": "methods for suppressing hallucination in large language models",
        "query_zh": "大语言模型幻觉抑制方法",
        "run_lang": "zh",
    },
    {
        "domain": "ai", "wording": "long",
        "query_en": "how can we stop a large language model from making up facts that it never learned",
        "query_zh": "怎样才能让大语言模型不再编造它根本没学过的事实",
        "run_lang": "en",
    },
    # ---------------- security ----------------
    {
        "domain": "security", "wording": "standard",
        "query_en": "federated learning backdoor attack",
        "query_zh": "联邦学习后门攻击",
        "run_lang": "en",
    },
    {
        "domain": "security", "wording": "modified",
        "query_en": "stealthy backdoor attack against federated learning with adaptive aggregation",
        "query_zh": "自适应聚合下针对联邦学习的隐蔽后门攻击",
        "run_lang": "en",
    },
    {
        "domain": "security", "wording": "chinese",
        "query_en": "backdoor attack detection in federated learning",
        "query_zh": "联邦学习后门攻击检测",
        "run_lang": "zh",
    },
    {
        "domain": "security", "wording": "long",
        "query_en": "how do attackers hide a backdoor inside a federated learning model so that nobody notices",
        "query_zh": "攻击者如何把后门藏进联邦学习模型里让所有人都发现不了",
        "run_lang": "en",
    },
    # ---------------- materials ----------------
    {
        "domain": "materials", "wording": "standard",
        "query_en": "lithium sulfur solid state battery",
        "query_zh": "锂硫固态电池",
        "run_lang": "en",
    },
    {
        "domain": "materials", "wording": "modified",
        "query_en": "polysulfide shuttle suppression in lithium sulfur solid state battery cathode",
        "query_zh": "锂硫固态电池正极多硫化物穿梭效应抑制",
        "run_lang": "en",
    },
    {
        "domain": "materials", "wording": "chinese",
        "query_en": "cycling stability of lithium sulfur solid state batteries",
        "query_zh": "锂硫固态电池循环稳定性",
        "run_lang": "zh",
    },
    {
        "domain": "materials", "wording": "long",
        "query_en": "why do lithium sulfur solid state batteries lose capacity after repeated charging and how to fix it",
        "query_zh": "锂硫固态电池反复充放电后为什么会掉容量，该怎么解决",
        "run_lang": "en",
    },
    # ---------------- physics ----------------
    {
        "domain": "physics", "wording": "standard",
        "query_en": "graph neural network interatomic potential",
        "query_zh": "图神经网络原子间势",
        "run_lang": "en",
    },
    {
        "domain": "physics", "wording": "modified",
        "query_en": "machine learning interatomic potential for molecular dynamics of amorphous silica",
        "query_zh": "非晶二氧化硅分子动力学的机器学习原子间势",
        "run_lang": "en",
    },
    {
        "domain": "physics", "wording": "chinese",
        "query_en": "machine learning interatomic potential molecular dynamics simulation",
        "query_zh": "机器学习原子间势函数分子动力学模拟",
        "run_lang": "zh",
    },
    {
        "domain": "physics", "wording": "long",
        "query_en": "can a machine learning potential replace density functional theory for simulating liquid water",
        "query_zh": "机器学习势函数能不能替代密度泛函理论来模拟液态水",
        "run_lang": "en",
    },
]

# Phase B 抽 5 组走默认双源全链路：每领域 1 组，且刻意覆盖不同措辞（含中文）
PHASE_B_SELECTION = [
    ("computer_science", "long"),
    ("ai", "modified"),
    ("security", "standard"),
    ("materials", "chinese"),
    ("physics", "standard"),
]

# sort 探测：复用 Phase A 的「不传 sort」结果，只额外打 sorted 一次
SORT_PROBE_SELECTION = [
    ("security", "standard"),
    ("ai", "modified"),
    ("materials", "chinese"),
]

# ===========================================================================
# 判定原因：中英双语（报告可切换语言，JSON 两种都留）
# ===========================================================================

REASONS = {
    "error_status": (
        "调用失败（{error_class}）：属基础设施故障，与内容质量无关，应重跑该组",
        "call failed ({error_class}): infrastructure failure, unrelated to content "
        "quality; rerun this group",
    ),
    "error_no_reason": ("调用失败（未给出 error_class）", "call failed (no error_class)"),
    "drained": (
        "raw_count={raw_count} 但 count=0：服务端有返回却被全部丢弃",
        "raw_count={raw_count} but count=0: server returned items that were all dropped",
    ),
    "not_configured": (
        "未配置 token（not_configured），跳过质量判定",
        "token not configured (not_configured), quality not judged",
    ),
    "zh_zero": (
        "中文查询零结果（raw_count=0），单独标记，不判失败",
        "Chinese query returned zero results (raw_count=0); flagged separately, not a failure",
    ),
    "empty_result": (
        "零结果（raw_count=0），措辞为 {wording}，需人工确认是否查询本身过窄",
        "zero results (raw_count=0) for wording={wording}; verify the query is not too narrow",
    ),
    "hit_fail": (
        "term_hit_rate={hit:.3f} < {threshold}（{family}）：结果与查询词几乎无关，疑似 sort 退化",
        "term_hit_rate={hit:.3f} < {threshold} ({family}): results are off-topic, likely sort degradation",
    ),
    "hit_fail_zh_limited": (
        "term_hit_rate={hit:.3f} < {threshold}（{family}）：中文指标为已知弱项"
        "（bigram 无法区分共享泛词的离题结果，也会压低真实相关结果），"
        "降级为 WARN，需人工核对标题",
        "term_hit_rate={hit:.3f} < {threshold} ({family}): the Chinese metric is a "
        "known weak signal (bigrams cannot separate off-topic titles that share "
        "generic words, and also deflate genuinely relevant ones); downgraded to "
        "WARN, verify titles manually",
    ),
    "hit_warn": (
        "term_hit_rate={hit:.3f} 落在 {low}-{high}（{family}）：内容已偏，建议人工复核标题",
        "term_hit_rate={hit:.3f} within {low}-{high} ({family}): content drifted, review titles",
    ),
    "citation_warn": (
        "citation_median={median:.0f} > {med_gt} 且 citation_max={maxv} > {max_gt}："
        "疑似按被引排序泄漏",
        "citation_median={median:.0f} > {med_gt} and citation_max={maxv} > {max_gt}: "
        "suspected citation-sort leakage",
    ),
    "duplicate_warn": (
        "dedupe_gap_pairs={dups} 且 degraded 为空：同一标题未合并"
        "（一条有 DOI 一条没有，或 /pdf 之类后缀被当成 DOI），属该合而未合",
        "dedupe_gap_pairs={dups} with empty degraded: identical titles not merged "
        "(one lacks DOI, or a /pdf-style suffix was treated as DOI)",
    ),
    "parse_partial": (
        "status=partial：{degraded}",
        "status=partial: {degraded}",
    ),
}

SEVERITY_ORDER = {"PASS": 0, "WARN": 1, "FAIL": 2}


def render_reason(code: str, lang: str, **params) -> str:
    zh, en = REASONS[code]
    return (zh if lang == "zh" else en).format(**params)


# ===========================================================================
# 环境与限流
# ===========================================================================

def load_dotenv(path: Path = PROJECT_ROOT / ".env") -> list[str]:
    """手动解析 .env（仓库刻意不依赖 python-dotenv）。

    用 ``setdefault`` 而不是覆盖：命令行显式导出的变量优先。
    返回值只含键名，便于报告里说明「读到了哪些键」而不泄露值。
    """
    loaded: list[str] = []
    if not path.exists():
        return loaded
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if not key:
            continue
        loaded.append(key)
        os.environ.setdefault(key, value)
    return loaded


class RateLimiter:
    """滚动窗口 + 最小间隔双保险，对齐 Sciverse 30 次/分钟。

    只用最小间隔是不够的：网络快时 2.2s 间隔仍可能在某一分钟内挤出 31 次。
    所以再维护一个 60s 滚动窗口，逼近上限就主动睡到窗口滑出。两个条件取
    更严格的那个，宁可慢一点也不要吃 429——429 会让这一组变成
    ``rate_limited``，把质量结论和限流混在一起，反而更难判读。
    """

    def __init__(self, per_minute: int = RATE_PER_MINUTE,
                 min_interval: float = MIN_INTERVAL_SECONDS):
        self.per_minute = per_minute
        self.min_interval = min_interval
        self.window = 60.0
        self.stamps: list[float] = []
        self.total = 0

    def wait(self) -> None:
        now = time.monotonic()
        self.stamps = [s for s in self.stamps if now - s < self.window]
        if self.stamps:
            earliest_allowed = self.stamps[-1] + self.min_interval
            if len(self.stamps) >= self.per_minute:
                earliest_allowed = max(
                    earliest_allowed, self.stamps[0] + self.window + 0.1
                )
            sleep_for = earliest_allowed - now
            if sleep_for > 0:
                time.sleep(sleep_for)
        self.stamps.append(time.monotonic())
        self.total += 1


# ===========================================================================
# 内容相关度：拉丁词命中率 / 中文 bigram 命中率
# ===========================================================================

_LATIN_STOP = {
    "a", "an", "the", "of", "for", "in", "on", "and", "or", "with", "to", "by",
    "via", "using", "based", "towards", "toward", "is", "are", "be", "does",
    "do", "how", "why", "can", "we", "it", "that", "so", "what", "which",
    "from", "into", "at", "as", "its", "their", "not", "no", "never",
}
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_TOKEN = re.compile(r"[a-z0-9]+")
# NFKC 已能把 ﬁ/ﬂ 折成 fi/fl，这里再显式兜一层：不同 Python/平台实现可能有差异，
# 而这个词正是实测漏网的那条（"Organosul ﬁ de-..."）。
_LIGATURES = {
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl",
    "\ufb03": "ffi", "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st",
}


def latin_terms(query: str) -> list[str]:
    return [
        t for t in _LATIN_TOKEN.findall((query or "").lower())
        if len(t) > 2 and t not in _LATIN_STOP
    ]


def cjk_bigrams(query: str, n: int = 2) -> list[str]:
    """中文没有空格分词，用字符 n-gram 代替：不依赖第三方分词库。"""
    chars = "".join(_CJK_RE.findall(query or ""))
    return [chars[i:i + n] for i in range(len(chars) - n + 1)] if len(chars) >= n else []


def mean_title_coverage(query: str, titles: Iterable[str]) -> float:
    """平均覆盖率：每条标题各自覆盖了多少查询词，再取平均（不做饱和处理）。"""
    titles = [t or "" for t in titles]
    if not titles:
        return 0.0
    grams = latin_terms(query)
    if grams:
        rates = [sum(1 for g in grams if g in t.lower()) / len(grams) for t in titles]
        return round(sum(rates) / len(rates), 4)
    grams = cjk_bigrams(query)
    if grams:
        rates = []
        for title in titles:
            cjk_only = "".join(_CJK_RE.findall(title))
            if cjk_only:
                rates.append(sum(1 for g in grams if g in cjk_only) / len(grams))
        return round(sum(rates) / len(rates), 4) if rates else 0.0
    return 0.0


def union_coverage(query: str, titles: Iterable[str]) -> float:
    """并集覆盖率：多少比例的查询词至少出现在任意一条标题里。"""
    titles = [t or "" for t in titles]
    if not titles:
        return 0.0
    grams = latin_terms(query)
    if grams:
        joined = " ".join(t.lower() for t in titles)
        return round(sum(1 for g in grams if g in joined) / len(grams), 4)
    grams = cjk_bigrams(query)
    if grams:
        joined = "".join(_CJK_RE.findall(" ".join(titles)))
        return round(sum(1 for g in grams if g in joined) / len(grams), 4) if joined else 0.0
    return 0.0


SATURATION = 0.5


def term_hit_rate(query: str, titles: Iterable[str]) -> float:
    """**主判据**：饱和平均覆盖率 —— 结果集整体是否切题（0-1）。

    一句话：每条标题覆盖到查询词的一半就算「完全切题」，其余按比例，再取平均。

    为什么不用朴素平均覆盖率
    ------------------------
    朴素平均覆盖率对**查询长度**有系统性偏差：分母是查询词数，问句里
    ``how / why / nobody / notices / hide / so`` 这类虚词永远不会出现在
    学术标题里，却照样占分母。实测同一份真实返回（10 条标题**全部**与
    联邦学习后门攻击相关）：

        查询 how do attackers hide a backdoor inside a federated learning
        model so that nobody notices
        朴素平均覆盖 = 0.411  ->  被误判 FAIL
        饱和平均覆盖 = 0.822  ->  正确判 PASS/WARN

    这不是个例：首轮 3 个 FAIL 里有 2 个（computer_science/long、
    security/long）都是这么来的假警报——标题全部切题，只是问句太长。
    假警报会消耗信任，比漏报更糟。

    为什么不干脆用并集覆盖率
    ------------------------
    并集覆盖率（多少查询词出现在**任一**标题里）对长度不敏感，但太乐观：
    只要有一条标题覆盖全部词，分数就满，其余 9 条离题也看不出来。
    实测反例：``security/standard`` 在 sort 退化后并集覆盖率仍是 0.675，
    因为它返回的「某综述」标题里恰好含 federated 与 learning。饱和平均
    覆盖率则要求**每条**标题都沾边，退化时整片归零。

    为什么饱和点是 0.5
    ------------------
    一条标题要算「切题」，不需要复述问句里每个词；覆盖一半已是明确相关。
    饱和后，长度差异只影响「有多少条标题跨过这条线」，不再线性压低分数。
    用首轮真实返回做离线校准（20 组，564 条标题）得到的分布：

    ==================  ===========================  ==============
    措辞                 饱和平均覆盖率范围            判定
    ==================  ===========================  ==============
    标准术语             1.000                        PASS
    加修饰词             0.978 – 1.000                PASS
    长句 / 口语问句       0.657 – 0.964                WARN（见下）
    中文查询             0.713 – 0.989                PASS
    sort 退化结果        0.000 – 0.400                FAIL
    ==================  ===========================  ==============

    长句普遍落在 0.66-0.96（WARN 区间）：这不是误报，而是**真实结论**——
    用整句自然语言检索时，返回的相关性确实更松，值得标出来让人复核标题。
    而退化结果整片落在 0.40 以下，与正常结果没有任何重叠（间隔 0.657 vs
    0.400），这是阈值能站得住的直接证据。
    """
    titles = [t or "" for t in titles]
    if not titles:
        return 0.0
    grams = latin_terms(query)
    if grams:
        rates = [
            min(1.0, sum(1 for g in grams if g in t.lower()) / len(grams) / SATURATION)
            for t in titles
        ]
        return round(sum(rates) / len(rates), 4)
    grams = cjk_bigrams(query)
    if grams:
        rates = []
        for title in titles:
            cjk_only = "".join(_CJK_RE.findall(title))
            if cjk_only:
                rates.append(min(
                    1.0,
                    sum(1 for g in grams if g in cjk_only) / len(grams) / SATURATION,
                ))
        return round(sum(rates) / len(rates), 4) if rates else 0.0
    return 0.0


def query_family(query: str) -> str:
    """判断该用哪套阈值：查询里汉字占多数就算 cjk。"""
    if not query:
        return "latin"
    cjk = len(_CJK_RE.findall(query))
    latin = len(_LATIN_TOKEN.findall(query))
    return "cjk" if cjk > latin else "latin"


# ===========================================================================
# 重复检测（独立于 degraded 字段，专抓「静默重复」）
# ===========================================================================

_SUPPLEMENT_SUFFIX = re.compile(r"\.s\d{1,3}$", re.I)
# 与 ``core/tools/sciverse_source.py`` 的同名常量保持一致。
_RENDER_SUFFIX = re.compile(r"/(?:pdf|full|abstract|html|epdf|fulltext)$", re.I)
_DOI_SHAPE = re.compile(r"^10\.\d{4,9}/\S+$")


def normalize_title_key(title: str) -> str:
    """标题归一：折叠连字与全角，再把非字母数字压成单空格。

    正则必须用 ``[^\\w]+``（Unicode 感知），**不能**写成 ``[^a-z0-9]+``。
    踩过的坑（本脚本和生产代码同时踩了）：``[^a-z0-9]+`` 会把汉字全当噪声
    抹掉，于是

    - 纯中文标题归一成空串 → ``if title_key`` 为假 → 中文重复**永远检测不
      到**，报告里中文那几组的 ``duplicate_count`` 恒为 0，看起来「中文结果
      很干净」，实际是审计器自己瞎了；
    - 「基于GPU的分子动力学…」与「基于GPU的深度学习…」都归一成 ``"gpu"``
      → 两篇无关论文被并成一簇，**反向**制造假缺口。

    两个方向的错都会让报告数字失去意义，所以这里和
    ``core/research_tasks/normalize.py``、``core/tools/sciverse_source.py``
    保持一致，统一用 ``[^\\w]+``。
    """
    text = unicodedata.normalize("NFKC", (title or "")).lower()
    for lig, repl in _LIGATURES.items():
        text = text.replace(lig, repl)
    return re.sub(r"[^\w]+", " ", text).strip()


def doi_base(doi: str) -> str:
    """把 DOI 归一到「同一篇论文」的基址：剥补充材料后缀与落地页渲染后缀。

    两个后缀的实测样本：

    - ``10.1021/acsami.9b03726.s001`` —— 补充材料，同一篇的附件；
    - ``10.1051/itmconf/20258001035/pdf`` —— 落地页后缀，``/pdf`` 不是 DOI
      的一部分。

    这里要和生产 ``sciverse_source._strip_doi_render_suffix`` 对齐，它决定
    **「这算不算同一篇」**：审计器必须认得比生产宽或一样宽，否则生产把两条
    并成一条时它看不出问题；生产因为别的原因没合时，它也分不清「同 DOI
    异写法」与「真两个 DOI」。

    但注意：**「算同一篇」不等于「生产已合好」**。归类时用的是
    :func:`doi_key`（只剥 ``.sNNN``、不剥渲染后缀），两者必须分开——
    否则「生产漏剥 ``/pdf``」这个真缺陷会被归成 ``supplement`` 而漏判。
    """
    value = (doi or "").strip().lower()
    if not value:
        return ""
    value = _SUPPLEMENT_SUFFIX.sub("", value)
    stripped = _RENDER_SUFFIX.sub("", value)
    # 剥完还得像个 DOI，否则 ``10.1/pdf`` 这种会被剥成 ``10.1`` 这种残缺值。
    if stripped and stripped != value and _DOI_SHAPE.match(stripped):
        return stripped
    return value


def doi_key(doi: str) -> str:
    """归类的键：**只**剥补充材料后缀，保留渲染后缀原样。

    用途是区分两种「同题重复」的性质，它们的责任方不同：

    - ``.sNNN`` 差异：补充材料 vs 正文，生产已按设计合并（见
      ``_SUPPLEMENT_SUFFIX``），本不该出现在输出里。若出现了算
      ``supplement``——是已知的、有意的合并，不计缺口。
    - ``/pdf`` 差异：落地页后缀，生产**该剥而未剥**。若输出里仍是两条，
      那是真缺口，必须计入 ``dedupe_gap_pairs``。

    如果这里也剥渲染后缀（即直接复用 :func:`doi_base`），第二种情况会被
    当成 ``supplement`` 悄悄放过——审计器比生产聪明，缺陷就永远检不出来。
    踩过的坑：实测 ``10.1051/itmconf/.../pdf`` 那对就是这样被归成
    ``supplement``、``dedupe_gap_pairs=0``，报告显示「无缺口」。
    """
    value = (doi or "").strip().lower()
    return _SUPPLEMENT_SUFFIX.sub("", value) if value else ""


def _paper_view(paper: Any) -> dict[str, Any]:
    """统一 SciverseEvidence 与候选 dict 两种形状。"""
    if isinstance(paper, dict):
        return {
            "title": paper.get("title") or "",
            "doi": paper.get("doi") or "",
            "citation_count": int(paper.get("citation_count") or 0),
        }
    return {
        "title": getattr(paper, "title", "") or "",
        "doi": getattr(paper, "doi", "") or "",
        "citation_count": int(getattr(paper, "citation_count", 0) or 0),
    }


def find_duplicates(papers: Iterable[Any]) -> dict[str, Any]:
    """找出「同一篇论文出现多次」，用并查集聚簇并分类。

    三条判定边（任一成立即同簇）：

    1. 归一标题相同 —— 抓 anie/ange 这类「同题异 DOI」，也抓连字变体；
    2. 剥掉 ``.sNNN`` 后的 DOI 相同 —— 抓补充材料与正文；
    3. DOI 原值相同 —— 抓完全重复返回。

    为什么要独立实现而不复用生产的 ``_dedupe_key``：本脚本要**审计**生产
    去重的效果。若复用它的键，它漏了什么这里也会跟着漏，等于自己给自己
    判卷。这里的「归一标题」比生产更激进（折叠连字），所以能抓到生产漏的
    那几条——这正是它的价值。

    为什么必须分类而不只数总数（实测数据逼出来的）
    ----------------------------------------------
    首轮 20 组里有 17 组命中 ``duplicate_count>0``，如果一律判 WARN，报告会
    变成「几乎全部降级」，人就会开始无视 WARN——那是监控失效，比不监控更
    糟。拆开看，两类性质完全不同：

    - ``version_pairs``：同一标题挂着**两个不同且都非空的 DOI**。这是同一
      工作的两个出版记录（arXiv 预印本 vs 期刊版、Angewandte 德国版 vs 国际
      版、会议版 vs 期刊版）。生产去重**有意**不合并：没有 crosswalk 就无从
      判断是否同篇，而用户需要知道手里这份是哪个版本（见
      ``sciverse_source._merge_by_identical_title`` 的硬前提「两条都有 DOI
      且 DOI 不同 → 一律不合并」）。这是已知的设计边界，不是静默 bug。
    - ``dedupe_gap_pairs``：**同一标题**，却因为「一条有 DOI、一条没有」或
      ``10.1051/itmconf/.../pdf`` 这类垃圾后缀而没被合并——生产代码
      ``_dedupe_key`` 在有 DOI 时只按 DOI 建键、没 DOI 时退到 ``unique_id``，
      两条永远算不出同一个键。标题完全一样却留下两份，是**该合而未合**。

    分类不准的代价（实测踩到两次）
    ------------------------------
    早先 ``version_pairs`` 只认「arXiv DOI + 期刊 DOI」这一种组合，于是
    anie/ange 这类同样不该合并的组合被归成缺口。因为生产按设计永不合并，
    这些记录就成了**永远算不掉**的假缺口，把真实缺口的信号稀释——首轮报告
    27 个示例里 17 个是这种误分类。

    反方向的错同样致命：若把「有一条缺 DOI」也放进版本对，缺口会恒为 0，
    报告一片绿，而重复其实一直在。所以两个方向各有一条夹具锁着
    （``same_title_diff_doi_is_version_pair`` 与
    ``same_title_missing_doi_is_gap``）。

    所以判定只看 ``dedupe_gap_pairs``（可修的真缺口），``version_pairs``
    单独统计并在报告里明示「这是跨版本、非 bug」。原始 ``duplicate_count``
    仍然完整记录，不做隐藏。
    """
    views = [_paper_view(p) for p in papers]
    parent = list(range(len(views)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    by_title: dict[str, int] = {}
    by_doi: dict[str, int] = {}
    for idx, view in enumerate(views):
        title_key = normalize_title_key(view["title"])
        base = doi_base(view["doi"])
        if title_key:
            if title_key in by_title:
                union(by_title[title_key], idx)
            else:
                by_title[title_key] = idx
        if base:
            if base in by_doi:
                union(by_doi[base], idx)
            else:
                by_doi[base] = idx

    clusters: dict[int, list[int]] = {}
    for idx in range(len(views)):
        clusters.setdefault(find(idx), []).append(idx)

    dup_clusters = [idxs for idxs in clusters.values() if len(idxs) > 1]

    supplement_pairs = 0        # 同 DOI 基址（.sNNN 补充材料）
    version_pairs = 0           # 两个不同且都非空的 DOI（跨版本出版记录）
    dedupe_gap_pairs = 0        # 同题但缺 DOI / 渲染后缀未剥（该合而未合）
    examples: list[dict[str, Any]] = []

    for idxs in dup_clusters:
        titles = {normalize_title_key(views[i]["title"]) for i in idxs}
        dois = [views[i]["doi"] for i in idxs]
        # 归类用的键只剥 .sNNN，**不**剥 /pdf：两者责任方不同。详见 doi_key。
        keys = {doi_key(d) for d in dois if d}
        has_missing = any(not d for d in dois)
        # 是否只有「渲染后缀」这一层差异：剥全部后缀后同址，但只剥 .sNNN
        # 后仍然不同。第二条正是区分 /pdf 与 .s001 的关键——
        # ``10.1021/acsami.9b03726`` 与 ``...s001`` 剥完 .sNNN 就相同了，
        # 那是**补充材料**（生产已按设计合并）；而 ``/pdf`` 与无后缀那对
        # 剥完 .sNNN 仍不同，说明差异来自渲染后缀（生产该剥未剥）。
        render_only_diff = (
            len({doi_base(d) for d in dois if d}) == 1
            and len({doi_key(d) for d in dois if d}) > 1
        )
        extra = len(idxs) - 1

        if render_only_diff and not has_missing:
            # ``10.1051/itmconf/20258001035`` vs ``.../pdf``：剥掉后是同一篇，
            # 生产没剥 → 输出里留了两条。这是**该合而未合**。
            # 若这里错用 doi_base 建键，它会和 .sNNN 一样被算成 supplement，
            # dedupe_gap_pairs 归零，报告显示「无缺口」——缺陷从此检不出来。
            kind = "dedupe_gap"
            dedupe_gap_pairs += extra
        elif len(titles) == 1 and len(keys) == 1 and not has_missing:
            kind = "supplement"
            supplement_pairs += extra
        elif len(titles) == 1 and len(keys) >= 2:
            # 同题、至少两个**不同且非空**的 DOI => 版本对。
            #
            # 这里曾经只认「arXiv DOI + 期刊 DOI」这一种组合（要求
            # has_arxiv and has_publisher），结果把 anie/ange、以及同一工作
            # 的会议版/期刊版这类**同样不该合并**的组合一律归成了
            # ``dedupe_gap``——即「生产该合而未合」。可生产按设计就是不合并
            # 它们，于是这些记录永远算不掉的假缺口，把真实缺口的信号淹没。
            #
            # 判据的正确形态是：**两条都有 DOI 且 DOI 不同 → 一律不合并**，
            # 与生产 ``_merge_by_identical_title`` 的硬前提完全一致。既然
            # 生产有意保留，审计器就不该把它算成缺口。
            kind = "version_pair"
            version_pairs += extra
        elif len(titles) == 1:
            # 同题，但其中一条（或全部）缺 DOI => 生产该合而未合
            kind = "dedupe_gap"
            dedupe_gap_pairs += extra
        else:
            # 标题略有差异但 DOI 基址相同（连字、连字符差异）——同样是漏合
            kind = "dedupe_gap"
            dedupe_gap_pairs += extra

        if len(examples) < 8:
            examples.append({
                "titles": [views[i]["title"][:120] for i in idxs],
                "dois": dois,
                "kind": kind,
            })

    duplicate_count = sum(len(idxs) - 1 for idxs in dup_clusters)
    return {
        "duplicate_count": duplicate_count,
        "cluster_count": len(dup_clusters),
        "supplement_pairs": supplement_pairs,
        "version_pairs": version_pairs,
        "same_title_diff_doi_pairs": version_pairs,
        "dedupe_gap_pairs": dedupe_gap_pairs,
        "examples": examples,
    }


def citation_stats(papers: Iterable[Any]) -> tuple[int, float]:
    counts = sorted(_paper_view(p)["citation_count"] for p in papers)
    if not counts:
        return 0, 0.0
    return counts[-1], round(float(statistics.median(counts)), 2)


# ===========================================================================
# 判定
# ===========================================================================

def judge(record: dict[str, Any], lang: str) -> dict[str, Any]:
    """按四类信号判定，取最严重一档，并收集全部原因。

    刻意**不在 count=0 时再算 hit rate**：那必然得 0 并被判 FAIL，等于把
    「零结果」重复罚两次，掩盖真正原因（零结果本身）。
    """
    severity = "PASS"
    codes: list[tuple[str, dict[str, Any]]] = []
    zh_zero = False

    status = record.get("status") or ""
    error_class = record.get("error_class") or ""
    count = int(record.get("count") or 0)
    raw_count = record.get("raw_count")
    raw_count = int(raw_count) if isinstance(raw_count, int) else None
    degraded = record.get("degraded") or ""
    multiplicity = record.get("wording") == "chinese" or record.get("run_lang") == "zh"

    def bump(level: str, code: str, **params) -> None:
        nonlocal severity
        codes.append((code, params))
        if SEVERITY_ORDER[level] > SEVERITY_ORDER[severity]:
            severity = level

    # 1) 状态类
    if status == "error":
        if error_class == "not_configured":
            bump("WARN", "not_configured")
        elif error_class:
            bump("FAIL", "error_status", error_class=error_class)
        else:
            bump("FAIL", "error_no_reason")

    # 2) 有原文却零结果
    if count == 0 and raw_count:
        bump("FAIL", "drained", raw_count=raw_count)

    # 3) 真的零结果
    if count == 0 and not raw_count and status != "error":
        if multiplicity:
            zh_zero = True
            bump("WARN", "zh_zero")
        else:
            bump("WARN", "empty_result", wording=record.get("wording") or "")

    # 4) 内容相关度（仅在有结果时才有意义）
    if count > 0:
        family = query_family(record.get("query") or "")
        thresholds = THRESHOLDS[family]
        # 单一主判据：饱和平均覆盖率。两种覆盖率的取舍见 term_hit_rate
        # 的说明——并集覆盖率在 sort 退化时仍可能给 0.675，不能单独用。
        hit = float(record.get("term_hit_rate") or 0.0)
        if hit < thresholds["hit_fail"]:
            # 中文指标已知会把「共享泛词的离题结果」算成高分，也会把真实的
            # 中文相关结果压低（见 THRESHOLDS["cjk"]["basis"] 的实测）。
            # 因此中文的 hit_fail 降级为 WARN：它值得人工看，但不足以单凭
            # 一个不可靠的代理指标就断言检索失败。
            level = "WARN" if thresholds.get("limited") else "FAIL"
            bump(level, "hit_fail_zh_limited" if thresholds.get("limited")
                 else "hit_fail",
                 hit=hit, threshold=thresholds["hit_fail"], family=family)
        elif hit < thresholds["hit_warn"]:
            bump("WARN", "hit_warn", hit=hit, low=thresholds["hit_fail"],
                 high=thresholds["hit_warn"], family=family)

    # 5) 按被引上限截断（WARN）：citation_max 超阈值且中位数也偏高
    cfg = THRESHOLDS["citation"]
    median = float(record.get("citation_median") or 0.0)
    maxv = int(record.get("citation_max") or 0)
    if count >= cfg["min_samples"] and median > cfg["median_gt"] and maxv > cfg["max_gt"]:
        bump("WARN", "citation_warn", median=median, med_gt=cfg["median_gt"],
             maxv=maxv, max_gt=cfg["max_gt"])

    # 6) 静默重复：只看「该合而未合」的缺口。
    #    跨版本（arXiv 预印本 + 期刊版）是有意设计，不判 WARN——否则首轮
    #    17/20 组全 WARN，监控会被人无视，等于没有监控。
    gap = int(record.get("dedupe_gap_pairs") or 0)
    if gap > 0 and not degraded:
        bump("WARN", "duplicate_warn", dups=gap)

    # 7) 解析降级：仅当 status=partial 且确实有坏条目时记一条提示（不升级严重度）
    if status == "partial" and degraded and severity == "PASS":
        codes.append(("parse_partial", {"degraded": degraded}))

    return {
        "verdict": severity,
        "zh_zero_result": zh_zero,
        "reasons": [
            {"code": code, "params": params,
             "zh": render_reason(code, "zh", **params),
             "en": render_reason(code, "en", **params)}
            for code, params in codes
        ],
    }


# ===========================================================================
# 阶段执行
# ===========================================================================

def build_group_record(
    spec: dict[str, str],
    *,
    status: str,
    papers: list[Any],
    raw_count: Any,
    error_class: str,
    degraded: str,
    elapsed_ms: float,
) -> dict[str, Any]:
    query = spec["query_zh"] if spec["run_lang"] == "zh" else spec["query_en"]
    titles = [_paper_view(p)["title"] for p in papers]
    maxv, median = citation_stats(papers)
    dups = find_duplicates(papers)
    record: dict[str, Any] = {
        "domain": spec["domain"],
        "wording": spec["wording"],
        "run_lang": spec["run_lang"],
        "query": query,
        "query_en": spec["query_en"],
        "query_zh": spec["query_zh"],
        "status": status,
        "count": len(papers),
        "raw_count": raw_count,
        "error_class": error_class,
        "degraded": degraded,
        "term_hit_rate": term_hit_rate(query, titles),
        "mean_title_coverage": mean_title_coverage(query, titles),
        "union_coverage": union_coverage(query, titles),
        "saturation": SATURATION,
        "query_family": query_family(query),
        "citation_max": maxv,
        "citation_median": median,
        "titles": titles,
        "duplicate_count": dups["duplicate_count"],
        "dedupe_gap_pairs": dups["dedupe_gap_pairs"],
        "duplicate_detail": {
            "cluster_count": dups["cluster_count"],
            "supplement_pairs": dups["supplement_pairs"],
            "version_pairs": dups["version_pairs"],
            "same_title_diff_doi_pairs": dups["same_title_diff_doi_pairs"],
            "dedupe_gap_pairs": dups["dedupe_gap_pairs"],
            "examples": dups["examples"],
        },
        # 供 sort 探测算重合度用；报告里不展示原始键
        "_keys": _result_keys(titles),
        "merged_count": (
            max(0, int(raw_count) - len(papers))
            if isinstance(raw_count, int) else None
        ),
        "elapsed_ms": round(elapsed_ms, 1),
    }
    record.update(judge(record, "zh"))
    return record


def run_phase_a(limiter: RateLimiter, specs: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Phase A：全部走 Sciverse 的 ``search_sciverse``（生产适配器）。"""
    from core.tools.sciverse_source import search_sciverse

    groups: list[dict[str, Any]] = []
    for index, spec in enumerate(specs, start=1):
        query = spec["query_zh"] if spec["run_lang"] == "zh" else spec["query_en"]
        limiter.wait()
        started = time.monotonic()
        try:
            results = search_sciverse(query, max_results=DEFAULT_PAGE_SIZE)
            status = results.status
            raw_count = results.raw_count
            error_class = results.error_class
            degraded = results.degraded
            papers = list(results)
        except Exception as exc:  # 适配器理论上不抛，这里兜底不让一轮全废
            status, raw_count, error_class, degraded, papers = (
                "error", None, type(exc).__name__, "", []
            )
        elapsed_ms = (time.monotonic() - started) * 1000
        record = build_group_record(
            spec, status=status, papers=papers, raw_count=raw_count,
            error_class=error_class, degraded=degraded, elapsed_ms=elapsed_ms,
        )
        groups.append(record)
        print(
            f"  [A {index:02d}/{len(specs)}] {record['verdict']:<4} "
            f"{record['domain']:<16} {record['wording']:<9} "
            f"n={record['count']:>2} raw={record['raw_count']} "
            f"hit={record['term_hit_rate']:.3f} dup={record['duplicate_count']} "
            f"{record['elapsed_ms']:.0f}ms  {record['query'][:42]}"
        )
    return groups


def run_bilingual_probe(
    limiter: RateLimiter,
    groups_a: list[dict[str, Any]],
    count: int,
) -> list[dict[str, Any]]:
    """对前 N 组**同一条查询**额外执行中文版，得到真双语对照。

    与报告主表的「中英文对照」口径不同：主表是「英文组 vs 中文组」的
    分组统计（不额外耗配额），这里才是**同一主题的两种语言表述**对照——
    能回答「同一个问题用中文问，召回是不是明显更差」。

    默认关闭：每组多消耗 1 次 Sciverse 配额。
    """
    from core.tools.sciverse_source import search_sciverse

    probes: list[dict[str, Any]] = []
    for base in groups_a[:count]:
        spec = next(
            (m for m in MATRIX
             if m["domain"] == base["domain"] and m["wording"] == base["wording"]),
            None,
        )
        if spec is None:
            continue
        limiter.wait()
        started = time.monotonic()
        try:
            results = search_sciverse(spec["query_zh"], max_results=DEFAULT_PAGE_SIZE)
            papers = list(results)
            status, raw_count = results.status, results.raw_count
            error_class, degraded = results.error_class, results.degraded
        except Exception as exc:
            papers, status, raw_count = [], "error", None
            error_class, degraded = type(exc).__name__, ""
        elapsed_ms = (time.monotonic() - started) * 1000
        # 关键：必须用**中文查询**当作 spec 的 run_lang=zh 传进去，指标才会
        # 按中文查询计算。若先按英文 spec 算完再改 record["query"]，
        # term_hit_rate 仍是英文查询算出来的值，判定却按中文走——纯属数据错位
        # （首版就踩了这个坑：中文查询命中率显示 0.0，实际约 1.0）。
        zh_spec = dict(spec, run_lang="zh")
        record = build_group_record(
            zh_spec, status=status, papers=papers, raw_count=raw_count,
            error_class=error_class, degraded=degraded, elapsed_ms=elapsed_ms,
        )
        probes.append({
            "domain": spec["domain"],
            "wording": spec["wording"],
            "query_en": spec["query_en"],
            "query_zh": spec["query_zh"],
            "en": {
                "count": base["count"],
                "hit_rate": base["term_hit_rate"],
                "verdict": base["verdict"],
                "zero": base["count"] == 0,
            },
            "zh": {
                "count": record["count"],
                "hit_rate": record["term_hit_rate"],
                "verdict": record["verdict"],
                "zero": record["count"] == 0,
            },
            "count_delta": record["count"] - base["count"],
            "elapsed_ms": round(elapsed_ms, 1),
        })
        print(
            f"  [ZH] {spec['domain']}/{spec['wording']} en={base['count']} "
            f"zh={record['count']} | hit en={base['term_hit_rate']} "
            f"zh={record['term_hit_rate']}"
        )
    return probes


def _result_keys(titles: Iterable[str]) -> list[str]:
    """把标题列表归一成可比较的键，用于计算两次检索的重合度。"""
    return [normalize_title_key(t) for t in titles if normalize_title_key(t)]


def run_sort_probe(limiter: RateLimiter, groups_a: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """sort 探测：同一查询再打一次「刻意传 sort」，与 Phase A 对照。

    这不是在生产路径上试错，而是**量化退化本身**：如果 sorted 的命中率显著
    低于 unsorted、被引中位数暴涨，就证明「生产代码绝不能传 sort」这条注释
    到今天仍然成立；若哪天这个差异消失，说明服务端行为变了，可以重新评估。
    结论写进报告，附带证据数字，而不是只留一句「不要传 sort」的口头约定。
    """
    from core.tools.sciverse_search import search_meta_results

    probes: list[dict[str, Any]] = []
    for domain, wording in SORT_PROBE_SELECTION:
        base = next(
            (g for g in groups_a if g["domain"] == domain and g["wording"] == wording),
            None,
        )
        if base is None:
            continue
        spec = next(
            (m for m in MATRIX if m["domain"] == domain and m["wording"] == wording), None
        )
        if spec is None:
            continue
        query = base["query"]
        limiter.wait()
        started = time.monotonic()
        try:
            sorted_results = search_meta_results(
                query=query,
                sort=[{"field": "citation_count", "order": "SORT_ORDER_DESC"}],
                max_results=DEFAULT_PAGE_SIZE,
            )
            sorted_titles = [_paper_view(p)["title"] for p in sorted_results]
            sorted_hit = term_hit_rate(query, sorted_titles)
            sorted_mean = mean_title_coverage(query, sorted_titles)
            sorted_union = union_coverage(query, sorted_titles)
            sorted_max, sorted_median = citation_stats(sorted_results)
            status = sorted_results.status
        except Exception as exc:
            sorted_titles, sorted_hit, sorted_mean, sorted_union = [], None, None, None
            sorted_max, sorted_median = None, None
            status = f"error:{type(exc).__name__}"
        elapsed_ms = (time.monotonic() - started) * 1000
        # 重合条数：两种排序返回的结果集交叠了多少条（按 DOI 基址/归一标题）。
        # 这是判断「sort 是否只是换个顺序」最直接的证据——命中率可能看不出，
        # 但两个结果集几乎不重合，说明拿到的是完全不同的论文。
        overlap = len(set(base.get("_keys") or []) & set(_result_keys(sorted_titles)))
        probes.append({
            "domain": domain,
            "wording": wording,
            "query": query,
            "status": status,
            "unsorted_hit_rate": base["term_hit_rate"],
            "sorted_hit_rate": sorted_hit,
            "unsorted_mean_coverage": base.get("mean_title_coverage"),
            "sorted_mean_coverage": sorted_mean,
            "unsorted_union_coverage": base.get("union_coverage"),
            "sorted_union_coverage": sorted_union,
            "overlap_count": overlap,
            "hit_rate_delta": (
                round(sorted_hit - base["term_hit_rate"], 4)
                if sorted_hit is not None else None
            ),
            "unsorted_citation_median": base["citation_median"],
            "sorted_citation_median": sorted_median,
            "unsorted_citation_max": base["citation_max"],
            "sorted_citation_max": sorted_max,
            "unsorted_titles": base["titles"][:5],
            "sorted_titles": [t for t in sorted_titles[:5]],
            "elapsed_ms": round(elapsed_ms, 1),
        })
        print(
            f"  [S {domain}/{wording}] hit {base['term_hit_rate']:.3f} -> "
            f"{sorted_hit if sorted_hit is None else round(sorted_hit,3)} | "
            f"median {base['citation_median']} -> {sorted_median}"
        )
    return probes


def run_phase_b(
    limiter: RateLimiter,
    groups_a: list[dict[str, Any]],
    *,
    max_backoff: float,
) -> dict[str, Any]:
    """Phase B：抽 5 组走 ``DEFAULT_SOURCES`` 双源全链路（真实配额分配 + 跨源合并）。"""
    from core.research_tasks.limits import DEFAULT_SOURCES, SearchLimits
    from core.research_tasks.normalize import dedupe_candidates
    from core.research_tasks.sources import (
        call_source, resolve_sources, source_usable,
    )

    limits = SearchLimits()
    resolved = resolve_sources(DEFAULT_SOURCES, limits.sources_per_query)
    allocation = {
        "declared_sources": list(DEFAULT_SOURCES),
        "sources_per_query": limits.sources_per_query,
        "resolved_sources": list(resolved),
        "resolved_count": len(resolved),
        "per_source_usable": {name: source_usable(name) for name in DEFAULT_SOURCES},
        # 配额位必须被真正可用的来源占满；否则「检索结果变少」会没有解释。
        "occupancy_ok": len(resolved) == min(limits.sources_per_query,
                                            sum(1 for n in DEFAULT_SOURCES if source_usable(n))),
    }

    circuit_open: dict[str, bool] = {}  # 某个源已确认持久限流后不再重试，避免拖时间
    groups: list[dict[str, Any]] = []
    for domain, wording in PHASE_B_SELECTION:
        spec = next(
            (m for m in MATRIX if m["domain"] == domain and m["wording"] == wording), None
        )
        if spec is None:
            continue
        base = next(
            (g for g in groups_a if g["domain"] == domain and g["wording"] == wording),
            None,
        )
        query = spec["query_zh"] if spec["run_lang"] == "zh" else spec["query_en"]
        per_source: list[dict[str, Any]] = []
        merged_papers: list[dict[str, Any]] = []
        started = time.monotonic()
        for source in resolved:
            if circuit_open.get(source):
                per_source.append({
                    "source": source, "status": "skipped",
                    "count": 0, "error_class": "circuit_open",
                    "degraded": "", "note": "前一调用已确认持久限流，本轮跳过重试",
                })
                continue
            if source == "sciverse":
                limiter.wait()
            # 非 Sciverse 来源没有 30/min 约束，但仍加一点间隔，避免对公共接口
            # 形成突发流量（openalex 匿名接口本身就很容易 429）。
            time.sleep(0.6)
            outcome = call_source(
                source, query,
                max_results=limits.max_results_per_call,
                timeout=limits.call_timeout,
            )
            if outcome.status == "error" and outcome.error_class == "rate_limited" \
                    and outcome.retry_after_seconds is not None \
                    and outcome.retry_after_seconds <= max_backoff:
                # 只对「Retry-After 明确且不长」的情况等一次；否则开断路器。
                wait_for = min(outcome.retry_after_seconds + 1.0, max_backoff)
                print(f"    {source} 限流，等待 {wait_for:.0f}s 后重试一次")
                time.sleep(wait_for)
                if source == "sciverse":
                    limiter.wait()
                outcome = call_source(
                    source, query,
                    max_results=limits.max_results_per_call,
                    timeout=limits.call_timeout,
                )
            if outcome.status == "error" and outcome.error_class == "rate_limited":
                circuit_open[source] = True
            per_source.append({
                "source": source,
                "status": outcome.status,
                "count": outcome.count,
                "raw_count": outcome.raw_count,
                "error_class": outcome.error_class,
                "degraded": outcome.degraded,
                "retry_after_seconds": outcome.retry_after_seconds,
            })
            merged_papers.extend(outcome.papers)

        merged = dedupe_candidates(merged_papers)
        elapsed_ms = (time.monotonic() - started) * 1000

        ok_sources = [s for s in per_source if s["status"] == "ok" and s["count"]]
        cross_source_merged = sum(
            1 for paper in merged if len(paper.get("sources") or []) > 1
        )
        record = build_group_record(
            spec,
            status="ok" if merged else ("error" if any(
                s["status"] == "error" for s in per_source) else "zero"),
            papers=merged,
            raw_count=len(merged_papers),
            error_class="",
            degraded="；".join(
                f"{s['source']}: {s['degraded']}" for s in per_source if s.get("degraded")
            ),
            elapsed_ms=elapsed_ms,
        )
        record["per_source"] = per_source
        record["effective_source_count"] = len(ok_sources)
        record["merged_before"] = len(merged_papers)
        record["merged_after"] = len(merged)
        record["cross_source_merged"] = cross_source_merged
        record["phase_a_count"] = base["count"] if base else None
        record["phase_a_hit_rate"] = base["term_hit_rate"] if base else None
        groups.append(record)
        print(
            f"  [B] {domain:<16} {wording:<9} sources="
            f"{','.join(s['source'] + ':' + s['status'] for s in per_source)} "
            f"merged {len(merged_papers)}->{len(merged)} "
            f"cross={cross_source_merged}"
        )
    return {"quota_allocation": allocation, "groups": groups}


# ===========================================================================
# 汇总
# ===========================================================================

def summarize(groups: list[dict[str, Any]]) -> dict[str, Any]:
    by_verdict = {"PASS": 0, "WARN": 0, "FAIL": 0}
    by_domain: dict[str, dict[str, int]] = {}
    by_wording: dict[str, dict[str, int]] = {}
    # 区分「基础设施故障」与「内容退化」：一次网络抖动不该被读成检索质量变差。
    # 这是两类完全不同的问题，处置方式也不同（重跑 vs 改代码）。
    infra_failures = [
        g for g in groups if g.get("status") == "error"
        and (g.get("error_class") or "") not in ("", "not_configured")
    ]
    content_failures = [
        g for g in groups if g["verdict"] == "FAIL"
        and not (g.get("status") == "error"
                 and (g.get("error_class") or "") not in ("", "not_configured"))
    ]
    for group in groups:
        verdict = group["verdict"]
        by_verdict[verdict] = by_verdict.get(verdict, 0) + 1
        for bucket, key in ((by_domain, group["domain"]), (by_wording, group["wording"])):
            slot = bucket.setdefault(key, {"PASS": 0, "WARN": 0, "FAIL": 0})
            slot[verdict] += 1
    hits = [g["term_hit_rate"] for g in groups if g["count"]]
    return {
        "total": len(groups),
        "by_verdict": by_verdict,
        "by_domain": by_domain,
        "by_wording": by_wording,
        "infra_failure_count": len(infra_failures),
        "infra_failure_groups": [
            {"domain": g["domain"], "wording": g["wording"],
             "error_class": g.get("error_class")} for g in infra_failures
        ],
        "content_failure_count": len(content_failures),
        "content_failure_groups": [
            {"domain": g["domain"], "wording": g["wording"],
             "hit_rate": g["term_hit_rate"]} for g in content_failures
        ],
        "zh_zero_result_count": sum(1 for g in groups if g.get("zh_zero_result")),
        "hit_rate": {
            "min": round(min(hits), 4) if hits else None,
            "median": round(float(statistics.median(hits)), 4) if hits else None,
            "max": round(max(hits), 4) if hits else None,
        },
        "total_duplicates": sum(g["duplicate_count"] for g in groups),
        "total_version_pairs": sum(
            g["duplicate_detail"]["version_pairs"] for g in groups
        ),
        "total_supplement_pairs": sum(
            g["duplicate_detail"]["supplement_pairs"] for g in groups
        ),
        "total_dedupe_gaps": sum(g.get("dedupe_gap_pairs") or 0 for g in groups),
        "total_merged_by_dedupe": sum(
            g["merged_count"] or 0 for g in groups
        ),
        "error_classes": sorted({
            g["error_class"] for g in groups if g.get("error_class")
        }),
    }


def bilingual_view(groups: list[dict[str, Any]]) -> dict[str, Any]:
    """按领域对比「英文措辞」与「中文措辞」的表现。

    中文数据点来自矩阵里 ``wording=chinese`` 的那 5 组（执行语言为 zh），
    其余 15 组执行英文。这样能在**不额外消耗配额**的前提下得到每个领域的
    中英文对照——这是默认口径；需要同一查询的真双语对照时用
    ``--bilingual-probe`` 额外跑中文版。
    """
    rows: list[dict[str, Any]] = []
    for domain in OrderedDict.fromkeys(m["domain"] for m in MATRIX):
        en_groups = [
            g for g in groups
            if g["domain"] == domain and g["wording"] != "chinese" and g["run_lang"] == "en"
        ]
        zh_groups = [
            g for g in groups
            if g["domain"] == domain and g["run_lang"] == "zh"
        ]
        def agg(items: list[dict[str, Any]]) -> dict[str, Any] | None:
            if not items:
                return None
            hits = [g["term_hit_rate"] for g in items if g["count"]]
            return {
                "groups": len(items),
                "avg_count": round(sum(g["count"] for g in items) / len(items), 2),
                "avg_hit_rate": round(sum(hits) / len(hits), 4) if hits else None,
                "zero_results": sum(1 for g in items if not g["count"]),
                "worst_verdict": max(items, key=lambda g: SEVERITY_ORDER[g["verdict"]])["verdict"],
            }
        rows.append({"domain": domain, "en": agg(en_groups), "zh": agg(zh_groups)})
    return {"rows": rows}


def compare_phase_a_vs_b(phase_b: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for group in phase_b["groups"]:
        if group.get("phase_a_count") is None:
            continue
        rows.append({
            "domain": group["domain"],
            "wording": group["wording"],
            "query": group["query"],
            "phase_a_sciverse_only": {
                "count": group["phase_a_count"],
                "hit_rate": group["phase_a_hit_rate"],
            },
            "phase_b_dual_source": {
                "count": group["merged_after"],
                "hit_rate": group["term_hit_rate"],
                "effective_sources": group["effective_source_count"],
                "merged_before": group["merged_before"],
                "cross_source_merged": group["cross_source_merged"],
            },
            "count_delta": group["merged_after"] - group["phase_a_count"],
            "hit_rate_delta": (
                round(group["term_hit_rate"] - group["phase_a_hit_rate"], 4)
                if group.get("phase_a_hit_rate") is not None else None
            ),
        })
    return rows


def load_previous_report(current_path: Path) -> dict[str, Any] | None:
    """找最近一份历史报告做跑间对比。

    为什么要单独维护 ``reports/history/``：同一天重跑会写同一个日期文件名，
    如果只按 ``search-quality-<date>.json`` 找历史，就会「自己排除自己」，
    永远显示「无历史报告」——那样跑间对比等于没做。所以每次运行成功后
    都把当时的 JSON 快照存进 ``history/``（带时分），对比优先取那份。
    """
    search_dirs = [REPORTS_DIR / "history", REPORTS_DIR]
    candidates: list[Path] = []
    for directory in search_dirs:
        if not directory.exists():
            continue
        candidates.extend(
            p for p in directory.glob("search-quality-*.json") if p != current_path
        )
    candidates = sorted(
        candidates, key=lambda p: p.stat().st_mtime, reverse=True
    )
    for candidate in candidates:
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        groups = (data.get("phase_a") or {}).get("groups") or []
        if not groups:
            continue
        return {
            "file": candidate.name,
            "generated_at": data.get("generated_at"),
            "groups": {
                (g["domain"], g["wording"]): g for g in groups
            },
        }
    return None


def archive_snapshot(report: dict[str, Any]) -> Path | None:
    """把本次报告存一份历史快照（带时分），供下次运行对比。

    用 ``HHMMSS`` 而不是覆盖同名文件：同一天连跑两次也能留下两条轨迹，
    退化是「跑着跑着变差」的过程，只留最后一次会丢掉变化点。
    """
    history = REPORTS_DIR / "history"
    try:
        history.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = history / f"search-quality-{stamp}.json"
        path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return path
    except OSError as exc:
        print(f"警告：历史快照写入失败（不影响本次报告）：{exc}")
        return None


def compare_previous(previous: dict[str, Any] | None,
                     groups_a: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not previous:
        return []
    rows = []
    for group in groups_a:
        old = previous["groups"].get((group["domain"], group["wording"]))
        if not old:
            continue
        rows.append({
            "domain": group["domain"],
            "wording": group["wording"],
            "prev_count": old.get("count"),
            "curr_count": group["count"],
            "count_delta": group["count"] - (old.get("count") or 0),
            "prev_hit_rate": old.get("term_hit_rate"),
            "curr_hit_rate": group["term_hit_rate"],
            "hit_rate_delta": (
                round(group["term_hit_rate"] - (old.get("term_hit_rate") or 0), 4)
                if old.get("term_hit_rate") is not None else None
            ),
            "prev_verdict": old.get("verdict"),
            "curr_verdict": group["verdict"],
            "verdict_changed": old.get("verdict") != group["verdict"],
        })
    return rows


# ===========================================================================
# 静态不变量检查（零配额，且能提前挡住最贵的一类回归）
# ===========================================================================

def check_no_sort_in_production() -> dict[str, Any]:
    """用 AST 检查生产适配器没有给 meta-search 传 ``sort``。

    为什么值得单独做：sort 退化是**静默**的（status ok、条数对），只能靠
    「永不传 sort」这条约束来防。用 AST 而不是 grep，是因为注释里就写着
    「不要传 sort」，grep 会把注释和说明文字也算进去，天天假警报。
    """
    target = PROJECT_ROOT / "core" / "tools" / "sciverse_source.py"
    findings: list[str] = []
    try:
        tree = ast.parse(target.read_text(encoding="utf-8"))
    except (OSError, SyntaxError) as exc:
        return {"ok": False, "checked_file": str(target.relative_to(PROJECT_ROOT)),
                "error": str(exc), "findings": []}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = getattr(func, "id", None) or getattr(func, "attr", None)
        if name not in {"search_meta_results", "meta_search"}:
            continue
        for keyword in node.keywords:
            if keyword.arg == "sort":
                value = keyword.value
                is_none = isinstance(value, ast.Constant) and value.value is None
                if not is_none:
                    findings.append(f"第 {node.lineno} 行向 {name} 传了 sort")
    return {
        "ok": not findings,
        "checked_file": str(target.relative_to(PROJECT_ROOT)),
        "findings": findings,
        "note": (
            "传 sort 会让 query 退化为宽松命中过滤，返回按被引排序的经典名文，"
            "而 status 仍为 ok。实测证据见 sort_probe。"
        ),
    }


# ===========================================================================
# 固定夹具回归（不联网、不耗配额）
# ===========================================================================

def _evidence(title: str, doi: str, citations: int, unique_id: str = ""):
    from core.tools.sciverse_search import SciverseEvidence

    return SciverseEvidence(
        doc_id="", unique_id=unique_id or f"paper:{doi or title[:12]}",
        title=title, doi=doi or None, citation_count=citations,
    )


def _fixture_search_results(evidences, raw_count=None):
    from core.tools.search_result import SearchResults

    return SearchResults(
        list(evidences),
        raw_count=len(evidences) if raw_count is None else raw_count,
    )


def run_self_check(lang: str = "zh") -> dict[str, Any]:
    """固定夹具回归：覆盖 sort 退化判定、重复检测、跨源合并。

    刻意覆盖「应当抓出来」和「不应当误报」两侧——只测前者的话，检测器
    越来越激进也会一直绿灯，最后在真实数据上全是假警报。
    """
    import core.tools.sciverse_source as source_module

    cases: list[dict[str, Any]] = []

    def check(name: str, passed: bool, detail: str) -> None:
        cases.append({"case": name, "passed": passed, "detail": detail})

    spec = {
        "domain": "security", "wording": "standard",
        "query_en": "federated learning backdoor attack",
        "query_zh": "联邦学习后门攻击", "run_lang": "en",
    }

    # ---- 夹具 1：sort 退化的形态（高被引、离题、状态 ok、条数正确）----
    degraded = [
        _evidence("Deep Residual Learning for Image Recognition", "10.1109/cvpr.2016.90", 333630),
        _evidence("Random Forests", "10.1023/a:1010933404324", 112214),
        _evidence("PROTEIN MEASUREMENT WITH THE FOLIN PHENOL REAGENT",
                  "10.1016/s0021-9258(19)52451-6", 98432),
    ]
    rec = build_group_record(spec, status="ok", papers=degraded, raw_count=3,
                             error_class="", degraded="", elapsed_ms=1.0)
    check(
        "sort_degradation_fixture_flags",
        rec["verdict"] == "FAIL"
        and any(r["code"] == "hit_fail" for r in rec["reasons"])
        and any(r["code"] == "citation_warn" for r in rec["reasons"]),
        f"verdict={rec['verdict']} hit={rec['term_hit_rate']} "
        f"codes={[r['code'] for r in rec['reasons']]}",
    )

    # ---- 夹具 2：相关结果（应 PASS，防止检测器过激）----
    healthy = [
        _evidence("Federated learning backdoor attack detection with persistence diagram",
                  "10.1016/j.cose.2023.103557", 6),
        _evidence("Federated Learning Backdoor Attack Based on Frequency Domain Injection",
                  "10.3390/e26020164", 6),
        _evidence("E_IQR: A Federated Learning Backdoor Attack Defense Scheme",
                  "10.1109/icairc68035.2025.11385013", 0),
    ]
    rec = build_group_record(spec, status="ok", papers=healthy, raw_count=3,
                            error_class="", degraded="", elapsed_ms=1.0)
    check(
        "healthy_fixture_passes",
        rec["verdict"] == "PASS",
        f"verdict={rec['verdict']} hit={rec['term_hit_rate']}",
    )

    # ---- 夹具 2b：命中率正常但被引分布暴涨的退化（命中率抓不到的盲区）----
    # 真实数据：security/standard 传 sort 后命中率仍是 1.0，因为「按被引排序」
    # 返回的确实是该主题里被引最高的论文，标题依然切题。它唯一的异常是被引
    # 中位数从 0.5 跳到 328.5。用方案原阈值(median>100 且 max>50000)会漏掉。
    rec = build_group_record(
        spec,
        status="ok",
        papers=[
            _evidence("How To Backdoor Federated Learning",
                      "10.48550/arxiv.1807.00459", 775),
            _evidence("Can You Really Backdoor Federated Learning?",
                      "10.48550/arxiv.1911.07963", 361),
            _evidence("Mitigating Sybils in Federated Learning Poisoning",
                      "10.48550/arxiv.1808.04866", 353),
            _evidence("Defending against Backdoors in Federated Learning",
                      "10.1609/aaai.v35i10.17118", 273),
            _evidence("DeepSight: Mitigating Backdoor Attacks in Federated Learning",
                      "10.14722/ndss.2022.23156", 238),
        ],
        raw_count=5, error_class="", degraded="", elapsed_ms=1.0,
    )
    check(
        "citation_leak_caught_when_hit_rate_high",
        any(r["code"] == "citation_warn" for r in rec["reasons"]),
        f"verdict={rec['verdict']} hit={rec['term_hit_rate']} "
        f"median={rec['citation_median']} max={rec['citation_max']} "
        f"codes={[r['code'] for r in rec['reasons']]}",
    )

    # ---- 夹具 2c：健康结果的被引分布不得触发（首轮实测 median≤9、max≤728）----
    rec = build_group_record(
        spec,
        status="ok",
        papers=[
            _evidence("Federated learning backdoor attack detection with persistence diagram",
                      "10.1016/j.cose.2023.103557", 6),
            _evidence("Federated Learning Backdoor Attack Based on Frequency Domain Injection",
                      "10.3390/e26020164", 6),
            _evidence("Sample-independent federated learning backdoor attack",
                      "10.1007/s10586-024-04837-1", 3),
            _evidence("A highly efficient federated learning backdoor defense",
                      "10.1145/3529836.3529845", 8),
        ],
        raw_count=4, error_class="", degraded="", elapsed_ms=1.0,
    )
    check(
        "healthy_citation_not_flagged",
        not any(r["code"] == "citation_warn" for r in rec["reasons"]),
        f"verdict={rec['verdict']} median={rec['citation_median']} "
        f"max={rec['citation_max']}",
    )

    # ---- 夹具 3：补充材料 .s001 与正文同时出现（生产应已合并）----
    supp_doi = "10.1021/acsami.9b03726"
    supplement = [
        _evidence("Stable Cycling Lithium–Sulfur Solid Batteries", supp_doi, 109),
        _evidence("Stable Cycling Lithium-Sulfur Solid Batteries", supp_doi + ".s001", 0),
        _evidence("Stable Cycling Lithium-Sulfur Solid Batteries", supp_doi + ".s002", 0),
    ]
    dups = find_duplicates(supplement)
    check(
        "supplement_suffix_detected",
        dups["duplicate_count"] == 2 and dups["supplement_pairs"] == 2
        and dups["dedupe_gap_pairs"] == 0,
        f"dups={dups['duplicate_count']} supplement_pairs={dups['supplement_pairs']} "
        f"gap={dups['dedupe_gap_pairs']}",
    )

    # ---- 夹具 4：跨版本（arXiv 预印本 + 期刊 DOI），应识别但**不**算真缺口 ----
    version_pair = [
        _evidence("DistDGL: Distributed Graph Neural Network Training for Billion-Scale Graphs",
                  "10.1109/ia351965.2020.00011", 200),
        _evidence("DistDGL: Distributed Graph Neural Network Training for Billion-Scale Graphs",
                  "10.48550/arxiv.2010.05337", 180),
    ]
    dups = find_duplicates(version_pair)
    check(
        "version_pair_flagged_but_not_gap",
        dups["duplicate_count"] == 1 and dups["version_pairs"] == 1
        and dups["dedupe_gap_pairs"] == 0,
        f"dups={dups['duplicate_count']} version={dups['version_pairs']} "
        f"gap={dups['dedupe_gap_pairs']}",
    )

    # ---- 夹具 4b：同题异 DOI 且都不是 arXiv（anie/ange）也算版本对，不算缺口 ----
    # 这条夹具曾经断言「算真缺口」（same_title_diff_doi_is_gap）。那是按旧
    # 分类规则写的：只有「arXiv DOI + 期刊 DOI」才认版本对。但 anie 是德国版
    # Angewandte、ange 是国际版，同一工作的两个出版记录，生产的合并前提
    # 「两条都有 DOI 且不同 → 不合并」对它们同样成立。既然生产有意保留，
    # 审计器把它记成「该合而未合」就是把设计当 bug，且这类记录永远算不掉，
    # 会把真实缺口的信号稀释（首轮 27 个示例里 17 个是这种误分类）。
    collision = [
        _evidence("High Sulfur Content Material with Stable Cycling in Lithium-Sulfur Batteries",
                  "10.1002/anie.201708746", 82),
        _evidence("High Sulfur Content Material with Stable Cycling in Lithium-Sulfur Batteries",
                  "10.1002/ange.201708746", 24),
    ]
    dups = find_duplicates(collision)
    check(
        "same_title_diff_doi_is_version_pair",
        dups["duplicate_count"] == 1 and dups["version_pairs"] == 1
        and dups["dedupe_gap_pairs"] == 0,
        f"dups={dups['duplicate_count']} gap={dups['dedupe_gap_pairs']} "
        f"version={dups['version_pairs']}",
    )

    # ---- 夹具 4d：同题但**其中一条缺 DOI** 才算真缺口（与 4b 成对）----
    # 4b 锁「两条都有 DOI 且不同 → 版本对」，这条锁「有一条没 DOI → 缺口」。
    # 两条必须同时存在：只留 4b 会把分类做得越来越宽，最后缺口永远为 0，
    # 监控看起来完美却什么都没在监控。
    missing_doi_pair = [
        _evidence("High Sulfur Content Material with Stable Cycling in Lithium-Sulfur Batteries",
                  "10.1002/anie.201708746", 82),
        _evidence("High Sulfur Content Material with Stable Cycling in Lithium-Sulfur Batteries",
                  "", 24),
    ]
    dups = find_duplicates(missing_doi_pair)
    check(
        "same_title_missing_doi_is_gap",
        dups["duplicate_count"] == 1 and dups["dedupe_gap_pairs"] == 1
        and dups["version_pairs"] == 0,
        f"dups={dups['duplicate_count']} gap={dups['dedupe_gap_pairs']} "
        f"version={dups['version_pairs']}",
    )

    # ---- 夹具 4c：跨版本重复不得触发 WARN（防止监控噪音）----
    rec = build_group_record(
        dict(spec, query_en="distributed graph neural network training",
             domain="computer_science", wording="standard"),
        status="ok",
        papers=[
            _evidence("DistDGL: Distributed Graph Neural Network Training for Billion-Scale Graphs",
                      "10.1109/ia351965.2020.00011", 200),
            _evidence("DistDGL: Distributed Graph Neural Network Training for Billion-Scale Graphs",
                      "10.48550/arxiv.2010.05337", 180),
            _evidence("Fast Training of Sparse Graph Neural Networks on Dense Hardware",
                      "10.48550/arxiv.1906.11770", 40),
        ],
        raw_count=3, error_class="", degraded="", elapsed_ms=1.0,
    )
    check(
        "version_pair_does_not_warn",
        not any(r["code"] == "duplicate_warn" for r in rec["reasons"]),
        f"verdict={rec['verdict']} codes={[r['code'] for r in rec['reasons']]}",
    )

    # ---- 夹具 5：连字变体（ﬁ）应被视为同题 ----
    ligature = [
        _evidence("Organosulfide-plasticized solid-electrolyte interphase layer enables stable cycling",
                  "10.1038/s41467-017-00974-x", 317),
        _evidence("Organosul\ufb01de-plasticized solid-electrolyte interphase layer enables stable cycling",
                  "", 317),
    ]
    dups = find_duplicates(ligature)
    check(
        "ligature_variant_detected",
        dups["duplicate_count"] == 1 and dups["dedupe_gap_pairs"] == 1,
        f"dups={dups['duplicate_count']} gap={dups['dedupe_gap_pairs']} "
        f"examples={dups['examples'][:1]}",
    )

    # ---- 夹具 6：干净结果不得误报重复 ----
    clean = [
        _evidence("Federated learning backdoor attack detection with persistence diagram",
                  "10.1016/j.cose.2023.103557", 6),
        _evidence("Text Watermarking-Based Federated Learning Backdoor Attack Detection",
                  "10.1109/ngdn61651.2024.10744131", 0),
        _evidence("A Federated Learning Backdoor Attack Defense Method Based on Dual Attention",
                  "10.1109/bigdataservice55688.2022.00030", 0),
    ]
    dups = find_duplicates(clean)
    check(
        "clean_fixture_no_false_duplicate",
        dups["duplicate_count"] == 0,
        f"dups={dups['duplicate_count']} examples={dups['examples']}",
    )

    # ---- 夹具 7：中文零结果单独标记，不判 FAIL ----
    zh_spec = dict(spec, wording="chinese", run_lang="zh")
    rec = build_group_record(zh_spec, status="zero", papers=[], raw_count=0,
                             error_class="", degraded="", elapsed_ms=1.0)
    check(
        "zh_zero_result_warn_not_fail",
        rec["verdict"] == "WARN" and rec["zh_zero_result"] is True,
        f"verdict={rec['verdict']} zh_zero={rec['zh_zero_result']} "
        f"codes={[r['code'] for r in rec['reasons']]}",
    )

    # ---- 夹具 8：raw_count>0 但全被丢弃 => FAIL（与语言无关）----
    rec = build_group_record(zh_spec, status="zero", papers=[], raw_count=7,
                             error_class="", degraded="", elapsed_ms=1.0)
    check(
        "drained_raw_results_fail",
        rec["verdict"] == "FAIL" and any(r["code"] == "drained" for r in rec["reasons"]),
        f"verdict={rec['verdict']} codes={[r['code'] for r in rec['reasons']]}",
    )

    # ---- 夹具 8b：长问句 + 全部切题标题，不得误判 FAIL ----
    # 真实数据：这条查询的 10 条标题全部与联邦学习后门攻击相关，但 nobody/
    # notices/hide 等虚词不会出现在标题里，旧的平均覆盖率只有 0.411 → 误判 FAIL。
    long_spec = {
        "domain": "security", "wording": "long",
        "query_en": "how do attackers hide a backdoor inside a federated learning "
                    "model so that nobody notices",
        "query_zh": "攻击者如何把后门藏进联邦学习模型里让所有人都发现不了",
        "run_lang": "en",
    }
    on_topic_long = [
        _evidence("Shadow backdoor attack: Multi-intensity backdoor attack against federated learning",
                  "10.1/a", 12),
        _evidence("Backdoor Attack to Giant Model in Fragment-Sharing Federated Learning",
                  "10.1/b", 8),
        _evidence("Coordinated Backdoor Attacks against Federated Learning with Model-Dependent Triggers",
                  "10.1/c", 30),
        _evidence("Model Backdoor Attack on Federated Learning Based on Parameter Analysis",
                  "10.1/d", 5),
        _evidence("Unlearning Backdoor Attacks in Federated Learning", "10.1/e", 6),
        _evidence("Robust backdoor attack against federated learning", "10.1/f", 22),
        _evidence("DeepSight: Mitigating Backdoor Attacks in Federated Learning Through Deep Model Inspection",
                  "10.1/g", 240),
        _evidence("Defending Against Data and Model Backdoor Attacks in Federated Learning",
                  "10.1/h", 0),
        _evidence("CapsuleBD: A Backdoor Attack Method Against Federated Learning Under Heterogeneous Models",
                  "10.1/i", 3),
        _evidence("Backdoor Attack Against Automatic Speaker Verification Models in Federated Learning",
                  "10.1/j", 9),
    ]
    rec = build_group_record(long_spec, status="ok", papers=on_topic_long,
                             raw_count=10, error_class="", degraded="", elapsed_ms=1.0)
    check(
        "long_query_on_topic_not_fail",
        rec["verdict"] != "FAIL",
        f"verdict={rec['verdict']} union_hit={rec['term_hit_rate']} "
        f"mean_coverage={rec['mean_title_coverage']}",
    )

    # ---- 夹具 8c：长问句 + sort 退化（高被引离题）仍必须判 FAIL ----
    off_topic_long = [
        _evidence("KUDZU: Where Did It Come From? and How Can We Stop It?", "10.1/k1", 500),
        _evidence("We can never stop teaching", "10.1/k2", 210),
        _evidence("We can never stop learning", "10.1/k3", 190),
        _evidence("Academic Language in K-12: What Is It, How Is It Learned", "10.1/k4", 150),
        _evidence("Deep Residual Learning for Image Recognition", "10.1/k5", 333630),
    ]
    rec = build_group_record(long_spec, status="ok", papers=off_topic_long,
                            raw_count=5, error_class="", degraded="", elapsed_ms=1.0)
    check(
        "long_query_sort_degradation_still_fails",
        rec["verdict"] == "FAIL" and any(r["code"] == "hit_fail" for r in rec["reasons"]),
        f"verdict={rec['verdict']} union_hit={rec['term_hit_rate']} "
        f"mean_coverage={rec['mean_title_coverage']}",
    )

    # ---- 夹具 9：生产去重确实合并 .s001，并写 degraded ----
    original = source_module.search_meta_results
    original_available = source_module.is_available
    try:
        source_module.is_available = lambda: True  # type: ignore[assignment]
        source_module.search_meta_results = lambda **kwargs: _fixture_search_results(  # type: ignore[assignment]
            [
                _evidence("Stable Cycling Lithium–Sulfur Solid Batteries",
                          supp_doi, 109),
                _evidence("Stable Cycling Lithium-Sulfur Solid Batteries",
                          supp_doi + ".s001", 0),
            ]
        )
        results = source_module.search_sciverse("lithium sulfur battery", max_results=10)
        check(
            "production_dedupes_supplement_and_reports_degraded",
            len(results) == 1 and bool(results.degraded),
            f"count={len(results)} degraded={results.degraded!r}",
        )
    finally:
        source_module.search_meta_results = original  # type: ignore[assignment]
        source_module.is_available = original_available  # type: ignore[assignment]

    # ---- 夹具 10：同题异 DOI 必须**不**合并（版本对，锁死防止过度合并）----
    # 名字曾经叫 known_gap_same_title_diff_doi_leaks，具有误导性：它测的从来
    # 不是「生产漏了」，而是「生产**应当**保留两条」。anie（德国版 Angewandte）
    # 与 ange 是同一个工作的两个出版记录，用户需要知道自己手里是哪一个。
    # 代码修好「同题合并」之后这条依然要绿——它是防止修复变成过度合并的
    # 唯一闸门。
    try:
        source_module.is_available = lambda: True  # type: ignore[assignment]
        source_module.search_meta_results = lambda **kwargs: _fixture_search_results([  # type: ignore[assignment]
            _evidence("High Sulfur Content Material with Stable Cycling in Lithium-Sulfur Batteries",
                      "10.1002/anie.201708746", 82),
            _evidence("High Sulfur Content Material with Stable Cycling in Lithium-Sulfur Batteries",
                      "10.1002/ange.201708746", 24),
        ])
        results = source_module.search_sciverse("lithium sulfur battery", max_results=10)
        leak = find_duplicates(list(results))
        check(
            "version_pair_same_title_diff_doi_kept",
            len(results) == 2 and leak["version_pairs"] == 1
            and leak["dedupe_gap_pairs"] == 0 and not results.degraded,
            f"count={len(results)} version_pairs={leak['version_pairs']} "
            f"gap={leak['dedupe_gap_pairs']} degraded={results.degraded!r}",
        )
    finally:
        source_module.search_meta_results = original  # type: ignore[assignment]
        source_module.is_available = original_available  # type: ignore[assignment]

    # ---- 夹具 10b：一条有 DOI、一条没有，同题 => 必须合并（成因①已修）----
    # 这条夹具的历史：修复前它断言「生产确实漏了」（count==2 且 gap==1），
    # 用来**记录缺陷**。缺陷修好后它必然变红——红不是回归，是夹具的期望
    # 过期了。翻转成「现在应合并」，它才从「缺陷快照」变成「修复的回归锁」。
    try:
        source_module.is_available = lambda: True  # type: ignore[assignment]
        source_module.search_meta_results = lambda **kwargs: _fixture_search_results([  # type: ignore[assignment]
            _evidence("Taurus: Accelerating Out-of-Core Graph Neural Network Inference",
                      "10.48550/arxiv.2607.17374", 0, unique_id="paper:X1"),
            _evidence("Taurus: Accelerating Out-of-Core Graph Neural Network Inference",
                      "", 0, unique_id="paper:X2"),
        ])
        results = source_module.search_sciverse("graph neural network inference", max_results=10)
        leak = find_duplicates(list(results))
        check(
            "merged_missing_doi_same_title",
            len(results) == 1 and leak["dedupe_gap_pairs"] == 0
            and "已合并" in results.degraded,
            f"count={len(results)} gap={leak['dedupe_gap_pairs']} "
            f"degraded={results.degraded!r}",
        )
    finally:
        source_module.search_meta_results = original  # type: ignore[assignment]
        source_module.is_available = original_available  # type: ignore[assignment]

    # ---- 夹具 10c：两条都没 DOI，同题 => 必须合并（成因②已修）----
    try:
        source_module.is_available = lambda: True  # type: ignore[assignment]
        source_module.search_meta_results = lambda **kwargs: _fixture_search_results([  # type: ignore[assignment]
            _evidence("Solid-state electrolytes in Lithium-Sulfur Batteries", "",
                      0, unique_id="paper:A1"),
            _evidence("Solid-state electrolytes in Lithium-Sulfur Batteries", "",
                      0, unique_id="paper:A2"),
        ])
        results = source_module.search_sciverse("solid state electrolyte", max_results=10)
        leak = find_duplicates(list(results))
        check(
            "merged_both_missing_doi_same_title",
            len(results) == 1 and leak["dedupe_gap_pairs"] == 0
            and "已合并" in results.degraded,
            f"count={len(results)} gap={leak['dedupe_gap_pairs']} "
            f"degraded={results.degraded!r}",
        )
    finally:
        source_module.search_meta_results = original  # type: ignore[assignment]
        source_module.is_available = original_available  # type: ignore[assignment]

    # ---- 夹具 10d：/pdf 落地页后缀必须剥掉后才能合并（成因③已修）----
    try:
        source_module.is_available = lambda: True  # type: ignore[assignment]
        source_module.search_meta_results = lambda **kwargs: _fixture_search_results([  # type: ignore[assignment]
            _evidence("Classification and solution of large language model hallucination",
                      "10.1051/itmconf/20258001035/pdf", 0, unique_id="paper:P1"),
            _evidence("Classification and solution of large language model hallucination",
                      "10.1051/itmconf/20258001035", 3, unique_id="paper:P2"),
        ])
        results = source_module.search_sciverse("large language model hallucination", max_results=10)
        leak = find_duplicates(list(results))
        check(
            "merged_pdf_suffix_same_doi",
            len(results) == 1 and leak["dedupe_gap_pairs"] == 0
            and "已合并" in results.degraded,
            f"count={len(results)} gap={leak['dedupe_gap_pairs']} "
            f"degraded={results.degraded!r}",
        )
    finally:
        source_module.search_meta_results = original  # type: ignore[assignment]
        source_module.is_available = original_available  # type: ignore[assignment]

    # ---- 夹具 10e：标题相似但确实不同的两篇，绝不能合并（防过度合并）----
    # 修「同题合并」最危险的副作用就是把近题论文并掉。这两篇标题共享前 8 个
    # 词、只差最后的名词（因果推理 vs 因果发现），是真实检索结果里常见的
    # 形态。生产必须保留两条，且不写 degraded。
    try:
        source_module.is_available = lambda: True  # type: ignore[assignment]
        source_module.search_meta_results = lambda **kwargs: _fixture_search_results([  # type: ignore[assignment]
            _evidence("Causal Inference in Observational Studies with Latent Confounders",
                      "", 12, unique_id="paper:N1"),
            _evidence("Causal Discovery in Observational Studies with Latent Confounders",
                      "", 7, unique_id="paper:N2"),
        ])
        results = source_module.search_sciverse("causal inference confounder", max_results=10)
        leak = find_duplicates(list(results))
        check(
            "near_duplicate_titles_not_merged",
            len(results) == 2 and leak["duplicate_count"] == 0 and not results.degraded,
            f"count={len(results)} detected_dups={leak['duplicate_count']} "
            f"degraded={results.degraded!r}",
        )
    finally:
        source_module.search_meta_results = original  # type: ignore[assignment]
        source_module.is_available = original_available  # type: ignore[assignment]

    # ---- 夹具 10f：中文重复必须能合并，中文近题必须不被合并（审计器自检）----
    # 这条同时锁审计器自己：``normalize_title_key`` 若退回 ``[^a-z0-9]+``，
    # 纯中文标题被抹成空串 → 中文重复**永远检测不到**，报告里中文那几组的
    # duplicate_count 恒为 0，看起来「中文很干净」，实际是审计器瞎了。
    # 而含英文片段的中文标题会被抹成 ``"gpu"`` 这类残片 → 无关论文被并成
    # 一簇，反向制造假缺口。两个方向都要锁住。
    zh_title = "锂硫固态电池循环稳定性研究"
    zh_dup = [
        _evidence(zh_title, "10.1/lis", 3, unique_id="paper:c1"),
        _evidence(zh_title, "", 9, unique_id="paper:c2"),
    ]
    zh_near = [
        _evidence("基于GPU的分子动力学势函数及结构特征量模拟系统", "", 5, unique_id="paper:z1"),
        _evidence("基于GPU的深度学习推荐系统优化算法研究", "", 9, unique_id="paper:z2"),
    ]
    # 端到端锁审计器：不只断言归一函数本身，还要断言 find_duplicates 真的
    # 看见中文重复、且不把中文近题并成一簇。只锁纯函数的话，归一好了但
    # 判簇逻辑没接上，问题照样溜过去。
    zh_audit_dup = find_duplicates(zh_dup)
    zh_audit_near = find_duplicates(zh_near)
    check(
        "auditor_sees_chinese_titles",
        normalize_title_key(zh_title) != ""
        and normalize_title_key("基于GPU的分子动力学势函数") != normalize_title_key(
            "基于GPU的深度学习推荐系统")
        and zh_audit_dup["dedupe_gap_pairs"] == 1
        and zh_audit_near["duplicate_count"] == 0,
        f"zh_key={normalize_title_key(zh_title)!r} "
        f"zh_gap={zh_audit_dup['dedupe_gap_pairs']} "
        f"near_dups={zh_audit_near['duplicate_count']}",
    )
    try:
        source_module.is_available = lambda: True  # type: ignore[assignment]
        source_module.search_meta_results = lambda **kwargs: _fixture_search_results(zh_dup)  # type: ignore[assignment]
        merged_zh = source_module.search_sciverse("锂硫固态电池", max_results=10)
        zh_merged_ok = len(merged_zh) == 1 and "已合并" in merged_zh.degraded

        source_module.search_meta_results = lambda **kwargs: _fixture_search_results(zh_near)  # type: ignore[assignment]
        kept_zh = source_module.search_sciverse("GPU 图计算", max_results=10)
        zh_kept_ok = len(kept_zh) == 2
        check(
            "chinese_duplicate_merged_and_near_kept",
            zh_merged_ok and zh_kept_ok,
            f"dup_count={len(merged_zh)} degraded={merged_zh.degraded!r} "
            f"near_count={len(kept_zh)}",
        )
    finally:
        source_module.search_meta_results = original  # type: ignore[assignment]
        source_module.is_available = original_available  # type: ignore[assignment]

    # ---- 夹具 10g：DOI 归一函数与生产对齐（/pdf、.s001、残缺值）----
    # 审计器和生产各有一份剥后缀逻辑，两边漂移过一次。这里直接锁行为：
    # 剥完必须是同一个基址，且不能把 ``10.1/pdf`` 剥成 ``10.1`` 这种残值
    # （那样两个不同论文都会被归一成空基址，反而算「重复」）。
    pdf_base = doi_base("10.1051/itmconf/20258001035/pdf")
    check(
        "doi_base_matches_production",
        pdf_base == "10.1051/itmconf/20258001035"
        and doi_base("10.1021/acsami.9b03726.s001") == "10.1021/acsami.9b03726"
        and doi_base("10.1021/ACSAMI.9b03726") == "10.1021/acsami.9b03726"
        and doi_base("10.1/pdf") == "10.1/pdf"
        and doi_base("") == "",
        f"pdf={pdf_base!r} supp={doi_base('10.1021/acsami.9b03726.s001')!r} "
        f"shape_guard={doi_base('10.1/pdf')!r}",
    )

    # ---- 夹具 10h：审计器比生产聪明就会漏判 /pdf（假阴性闸门）----
    # 这是本轮最隐蔽的一处：为了让审计器「认得同一篇」，我把 doi_base 也
    # 剥了 /pdf。结果生产**没修**时，两条仍会被分成 supplement 而不是 gap，
    # dedupe_gap_pairs 归零——报告显示「无缺口」，缺陷从此检不出来。
    #
    # 修法是拆成两个键：doi_base（判断算不算同一篇，剥全部后缀）与
    # doi_key（判断性质/责任方，只剥 .sNNN）。这条夹具直接锁住
    # find_duplicates 在这两种输入下的分类结果，防止有人再把两者合并。
    pdf_vs_plain = [
        _evidence("Classification and solution of large language model hallucination",
                  "10.1051/itmconf/20258001035/pdf", 0),
        _evidence("Classification and solution of large language model hallucination",
                  "10.1051/itmconf/20258001035", 3),
    ]
    dups_pdf = find_duplicates(pdf_vs_plain)
    real_supp = [
        _evidence("Stable Cycling Lithium-Sulfur Solid Batteries",
                  "10.1021/acsami.9b03726", 109),
        _evidence("Stable Cycling Lithium-Sulfur Solid Batteries",
                  "10.1021/acsami.9b03726.s001", 0),
    ]
    dups_supp = find_duplicates(real_supp)
    check(
        "render_suffix_is_gap_not_supplement",
        dups_pdf["dedupe_gap_pairs"] == 1 and dups_pdf["supplement_pairs"] == 0
        and dups_supp["supplement_pairs"] == 1 and dups_supp["dedupe_gap_pairs"] == 0,
        f"/pdf -> gap={dups_pdf['dedupe_gap_pairs']} "
        f"supp={dups_pdf['supplement_pairs']} | "
        f".s001 -> gap={dups_supp['dedupe_gap_pairs']} "
        f"supp={dups_supp['supplement_pairs']}",
    )

    # ---- 夹具 11：跨源合并（openalex + sciverse 同 DOI）----
    from core.research_tasks.normalize import dedupe_candidates

    merged = dedupe_candidates([
        {"title": "Federated learning backdoor attack detection with persistence diagram",
         "doi": "10.1016/j.cose.2023.103557", "source": "openalex", "query": "q1"},
        {"title": "Federated learning backdoor attack detection with persistence diagram",
         "doi": "10.1016/J.COSE.2023.103557", "source": "sciverse", "query": "q1"},
    ])
    check(
        "cross_source_merge_by_doi",
        len(merged) == 1 and len(merged[0].get("sources") or []) == 2,
        f"count={len(merged)} sources={merged[0].get('sources') if merged else None}",
    )

    # ---- 夹具 12：sort 静态不变量 ----
    invariant = check_no_sort_in_production()
    check(
        "no_sort_in_production_ast",
        invariant["ok"],
        f"ok={invariant['ok']} findings={invariant['findings']}",
    )

    # ---- 夹具 13：中文查询必须按中文算指标（防止"英文指标配中文查询"错位）----
    # 首版 bug：先用英文 spec 建记录再改 query，term_hit_rate 仍是英文算的，
    # 中文查询显示命中率 0.0（实际约 1.0）、且被判 FAIL。这类错位在报告数字
    # 表面看不出来——只有专门用「中文字段全命中」的夹具才抓得到。
    zh_titles = [
        "基于图神经网络的图神经网络可扩展性研究",
        "图神经网络可扩展性优化方法综述",
        "大规模图神经网络可扩展性分析",
    ]
    zh_papers = [_evidence(t, f"10.9/z{i}", 1) for i, t in enumerate(zh_titles)]
    zh_query_spec = {
        "domain": "computer_science", "wording": "standard",
        "query_en": "graph neural network scalability",
        "query_zh": "图神经网络可扩展性",
        "run_lang": "zh",
    }
    rec = build_group_record(zh_query_spec, status="ok", papers=zh_papers,
                             raw_count=3, error_class="", degraded="", elapsed_ms=1.0)
    check(
        "zh_query_scored_with_zh_terms",
        rec["query"] == "图神经网络可扩展性"
        and rec["term_hit_rate"] > 0.5
        and rec["verdict"] != "FAIL",
        f"query={rec['query']!r} hit={rec['term_hit_rate']} verdict={rec['verdict']}",
    )

    # ---- 夹具 14：中文泛词命中只降级为 WARN，不直接判 FAIL ----
    # 已知局限：P2P网络/IP网络 与「图神经网络」共享 网络/可扩/展性 等 bigram，
    # 纯字符串指标分不开。此时只能降级提示人工复核，不能凭一个不可靠指标判死。
    off_topic_zh = [
        "P2P网络带宽可扩展性研究",
        "IP网络QoS及其可扩展性研究",
        "移动自组织网络的可扩展性研究",
        "软件定义网络的可扩展性研究",
        "交换网络可扩展性能研究分析",
    ]
    rec = build_group_record(
        zh_query_spec,
        status="ok",
        papers=[_evidence(t, f"10.8/o{i}", 1) for i, t in enumerate(off_topic_zh)],
        raw_count=5, error_class="", degraded="", elapsed_ms=1.0,
    )
    check(
        "zh_generic_words_downgraded_to_warn",
        rec["verdict"] != "FAIL",
        f"hit={rec['term_hit_rate']} verdict={rec['verdict']} "
        f"codes={[r['code'] for r in rec['reasons']]}",
    )

    # ---- 夹具 15：限流器保证任意 60s 窗口内不超 30 次 ----
    # 这是硬约束（Sciverse 官方 30 次/分钟）。用缩放后的窗口做快检：
    # 10 次/秒级窗口压到 1 秒，等价于验证「窗口内计数」这段逻辑本身。
    fast = RateLimiter(per_minute=30, min_interval=0.0)
    fast.window = 0.30  # 把 60s 窗口缩到 0.3s 以便快速测
    started = time.monotonic()
    for _ in range(40):
        fast.wait()
    spans = list(fast.stamps)
    max_in_window = 0
    for idx, stamp in enumerate(spans):
        count = sum(1 for other in spans if 0 <= other - stamp < fast.window)
        max_in_window = max(max_in_window, count)
    check(
        "rate_limiter_respects_window",
        max_in_window <= fast.per_minute,
        f"max_in_window={max_in_window} limit={fast.per_minute} "
        f"elapsed={round(time.monotonic() - started, 2)}s",
    )

    passed = sum(1 for c in cases if c["passed"])
    return {
        "total": len(cases),
        "passed": passed,
        "failed": len(cases) - passed,
        "ok": passed == len(cases),
        "cases": cases,
    }


# ===========================================================================
# 报告输出
# ===========================================================================

L = {
    "zh": {
        "title": "检索质量验证报告",
        "generated": "生成时间",
        "script": "脚本",
        "summary": "一、汇总",
        "total": "总组数",
        "pass": "PASS",
        "warn": "WARN",
        "fail": "FAIL",
        "by_domain": "按领域",
        "by_wording": "按措辞",
        "hit_stats": "term_hit_rate 分布",
        "quota": "配额消耗",
        "thresholds": "二、判定阈值与依据（可按经验调整，但须说明）",
        "details": "三、FAIL / WARN 明细",
        "no_fail": "无 FAIL",
        "no_warn": "无 WARN",
        "review": "四、人工复核标题",
        "bilingual": "五、中英文结果对照",
        "sort_probe": "六、sort 退化对照（同一查询，传 / 不传 sort）",
        "phase_b": "七、默认双源全链路（配额分配与跨源合并）",
        "comparison": "八、两次运行对比",
        "prev": "与上一份报告对比",
        "phase_ab": "Phase A（仅 Sciverse）vs Phase B（默认双源）",
        "self_check": "九、固定夹具回归",
        "invariant": "十、静态不变量",
        "self_check_first": "九、固定夹具回归",
        "verdict": "判定",
        "query": "查询",
        "count": "条数",
        "raw": "原始条数",
        "hit": "命中率",
        "dup": "重复",
        "cites": "被引 max/median",
        "reasons": "原因",
        "note": "说明",
        "none": "（无）",
        "all_pass_note": "全部通过：本轮未发现 status=ok 但内容错误的退化。",
        "no_prev": "（无历史报告，跳过跑间对比）",
    },
    "en": {
        "title": "Search Quality Verification Report",
        "generated": "Generated",
        "script": "Script",
        "summary": "1. Summary",
        "total": "Total groups",
        "pass": "PASS",
        "warn": "WARN",
        "fail": "FAIL",
        "by_domain": "By domain",
        "by_wording": "By wording",
        "hit_stats": "term_hit_rate distribution",
        "quota": "Quota used",
        "thresholds": "2. Thresholds and rationale (adjustable, but must be justified)",
        "details": "3. FAIL / WARN details",
        "no_fail": "No FAIL",
        "no_warn": "No WARN",
        "review": "4. Titles for manual review",
        "bilingual": "5. English vs Chinese results",
        "sort_probe": "6. Sort degradation probe (same query, with / without sort)",
        "phase_b": "7. Default dual-source chain (quota allocation and cross-source merge)",
        "comparison": "8. Run comparison",
        "prev": "Versus previous report",
        "phase_ab": "Phase A (Sciverse only) vs Phase B (default dual-source)",
        "self_check": "9. Fixed-fixture regression",
        "invariant": "10. Static invariant",
        "verdict": "Verdict",
        "query": "Query",
        "count": "Count",
        "raw": "Raw",
        "hit": "Hit rate",
        "dup": "Dup",
        "cites": "Citations max/median",
        "reasons": "Reasons",
        "note": "Note",
        "none": "(none)",
        "all_pass_note": "All passed: no status=ok-but-wrong-content degradation found this run.",
        "no_prev": "(no previous report; run-over-run comparison skipped)",
    },
}


def _reason_text(reason: dict[str, Any], lang: str) -> str:
    return reason[lang]


def write_markdown(report: dict[str, Any], path: Path, lang: str) -> None:
    t = L[lang]
    out: list[str] = []
    add = out.append

    add(f"# {t['title']}")
    add("")
    add(f"- {t['generated']}: {report['generated_at']}")
    add(f"- {t['script']}: `tools/verify_search_quality.py`")
    add(f"- 报告语言 / report language: `{lang}`")
    add(f"- Sciverse token: {'已配置' if report['environment']['token_configured'] else '未配置'}"
        f" / {'configured' if report['environment']['token_configured'] else 'not configured'}")
    add("")

    summary = report["summary"]
    add(f"## {t['summary']}")
    add("")
    add("| 项目 / item | 值 / value |")
    add("| --- | --- |")
    add(f"| {t['total']} | {summary['total']} |")
    add(f"| {t['pass']} | {summary['by_verdict'].get('PASS', 0)} |")
    add(f"| {t['warn']} | {summary['by_verdict'].get('WARN', 0)} |")
    add(f"| {t['fail']} | {summary['by_verdict'].get('FAIL', 0)} |")
    add(f"| —— 其中内容退化 / content degradation | "
        f"{summary['content_failure_count']} |")
    add(f"| —— 其中调用失败 / infra failure（应重跑，非质量退化） | "
        f"{summary['infra_failure_count']} |")
    add(f"| 中文零结果 / zh zero-result | {summary['zh_zero_result_count']} |")
    add(f"| 静默重复总数（含跨版本）/ total duplicate | {summary['total_duplicates']} |")
    add(f"| —— 其中跨版本 arXiv+期刊（非 bug）/ version pairs | "
        f"{summary['total_version_pairs']} |")
    add(f"| —— 其中补充材料 .sNNN / supplement pairs | "
        f"{summary['total_supplement_pairs']} |")
    add(f"| **其中真缺口 / dedupe gaps（判 WARN）** | "
        f"**{summary['total_dedupe_gaps']}** |")
    add(f"| 去重合并总数 / merged by dedupe | {summary['total_merged_by_dedupe']} |")
    if summary["hit_rate"]["median"] is not None:
        add(f"| {t['hit_stats']} | min {summary['hit_rate']['min']} / "
            f"median {summary['hit_rate']['median']} / max {summary['hit_rate']['max']} |")
    quota = report["quota"]
    add(f"| {t['quota']} | Sciverse 共 {quota['sciverse_calls']} 次"
        f"（预算 {quota['budget']}）；实测速率 "
        f"{quota.get('actual_calls_per_minute')}/min（上限 {quota['rate_per_minute']}/min）；"
        f"耗时 {quota.get('elapsed_seconds')}s |")
    add("")
    add("| domain | PASS | WARN | FAIL |")
    add("| --- | --- | --- | --- |")
    for domain, counts in summary["by_domain"].items():
        add(f"| {domain} | {counts.get('PASS', 0)} | {counts.get('WARN', 0)} | {counts.get('FAIL', 0)} |")
    add("")
    add("| wording | PASS | WARN | FAIL |")
    add("| --- | --- | --- | --- |")
    for wording, counts in summary["by_wording"].items():
        add(f"| {wording} | {counts.get('PASS', 0)} | {counts.get('WARN', 0)} | {counts.get('FAIL', 0)} |")
    add("")

    add(f"## {t['thresholds']}")
    add("")
    add("| signal | 阈值 / threshold | 依据 / basis |")
    add("| --- | --- | --- |")
    for family in ("latin", "cjk"):
        cfg = THRESHOLDS[family]
        add(f"| term_hit_rate ({family}) | FAIL <{cfg['hit_fail']}；"
            f"WARN <{cfg['hit_warn']} | {cfg['basis']} |")
    cfg = THRESHOLDS["citation"]
    add(f"| citation | median>{cfg['median_gt']} 且 max>{cfg['max_gt']}"
        f"（n≥{cfg['min_samples']}） | {cfg['basis']} |")
    add(f"| duplicate | dup>0 且 degraded 为空 | {THRESHOLDS['duplicate']['basis']} |")
    add(f"| zh zero | 单独标记 WARN | {THRESHOLDS['zh_zero']['basis']} |")
    add("")

    add(f"## {t['details']}")
    add("")
    for level in ("FAIL", "WARN"):
        rows = [g for g in report["phase_a"]["groups"] + report["phase_b"]["groups"]
                if g["verdict"] == level]
        add(f"### {level}（{len(rows)}）")
        add("")
        if not rows:
            add(t["no_fail"] if level == "FAIL" else t["no_warn"])
            add("")
            continue
        for group in rows:
            add(f"- **{group['domain']} / {group['wording']}** — `{group['query']}`")
            add(f"  - status=`{group['status']}` count={group['count']} "
                f"raw={group['raw_count']} {t['hit']}={group['term_hit_rate']} "
                f"{t['dup']}={group['duplicate_count']}")
            for reason in group["reasons"]:
                if reason["code"] == "parse_partial":
                    continue
                add(f"  - {_reason_text(reason, lang)}")
        add("")

    add(f"## {t['review']}")
    add("")
    add("> 建议逐条核对下列标题是否与查询主题一致；命中率只是代理指标，最终判断仍需人看。")
    add("> Titles below need a human eye: hit rate is a proxy, the final call is yours.")
    add("")
    for group in report["phase_a"]["groups"]:
        if group["verdict"] == "PASS":
            continue
        add(f"### {group['domain']} / {group['wording']} — {group['verdict']}")
        add(f"`{group['query']}`")
        add("")
        if not group["titles"]:
            add(t["none"])
            add("")
            continue
        for title in group["titles"][:8]:
            add(f"- {title}")
        add("")

    # ---- 重复分类明细 ----
    add(f"### {'重复记录分类 / duplicate taxonomy'}")
    add("")
    add("> 报告区分两类重复：**跨版本**（arXiv 预印本 DOI + 期刊 DOI 并存）是生产"
        "**有意不合并**的设计边界——`normalize._identity` 把 arXiv DOI 归到 arxiv_id 位、"
        "出版 DOI 留在 doi 位，没有 crosswalk 就无从判断是否同篇；"
        "**真缺口**（同题却因一条缺 DOI、或 `/pdf` 后缀被当成 DOI 而没合并）才是"
        "该合而未合，判 WARN。混在一起一律报警会让 17/20 组全降级、监控失去意义。")
    add("")
    add("| domain/wording | 重复总数 | 跨版本 | 补充材料 | **真缺口** | degraded |")
    add("| --- | --- | --- | --- | --- | --- |")
    for group in report["phase_a"]["groups"]:
        detail = group["duplicate_detail"]
        if not group["duplicate_count"]:
            continue
        add("| {d}/{w} | {tot} | {ver} | {sup} | **{gap}** | {deg} |".format(
            d=group["domain"], w=group["wording"], tot=group["duplicate_count"],
            ver=detail["version_pairs"], sup=detail["supplement_pairs"],
            gap=detail["dedupe_gap_pairs"], deg=group["degraded"] or "—",
        ))
    add("")
    gaps = [
        (g, ex) for g in report["phase_a"]["groups"]
        for ex in g["duplicate_detail"]["examples"] if ex["kind"] == "dedupe_gap"
    ]
    if gaps:
        add("**真缺口样本（应合并而未合并）/ dedupe gap samples**")
        add("")
        for group, example in gaps[:8]:
            add(f"- `{group['domain']}/{group['wording']}`")
            for title, doi in zip(example["titles"], example["dois"]):
                add(f"  - doi=`{doi or '(空)'}` — {title[:96]}")
        add("")

    add(f"## {t['bilingual']}")
    add("")
    add("> 口径：中文数据点来自矩阵中 `wording=chinese` 的 5 组（执行语言 zh），"
        "英文数据点来自其余 15 组（执行语言 en）。这样在不额外消耗配额的前提下"
        "得到每领域中英文对照；需要同一查询的真双语对照时用 `--bilingual-probe`。")
    add("")
    add("| domain | en groups | en avg count | en avg hit | zh groups | zh avg count | zh avg hit | zh zero |")
    add("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for row in report["bilingual"]["rows"]:
        en, zh = row["en"], row["zh"]
        add("| {d} | {eg} | {ec} | {eh} | {zg} | {zc} | {zh_h} | {zz} |".format(
            d=row["domain"],
            eg=en["groups"] if en else "-", ec=en["avg_count"] if en else "-",
            eh=en["avg_hit_rate"] if en else "-",
            zg=zh["groups"] if zh else "-", zc=zh["avg_count"] if zh else "-",
            zh_h=zh["avg_hit_rate"] if zh else "-",
            zz=zh["zero_results"] if zh else "-",
        ))
    add("")
    probe = report.get("bilingual_probe") or []
    if probe:
        add("### 同一主题的真双语对照 / same-topic EN vs ZH (--bilingual-probe)")
        add("")
        add("> 与上表口径不同：上表是「英文组 vs 中文组」的分组统计；这里是"
            "**同一个主题**的英文查询与中文查询对照，用来回答「同一个问题用中文问，"
            "召回是否明显更差」。")
        add("")
        add("| domain/wording | query_en | query_zh | en count | zh count | Δ | en hit | zh hit | zh 零结果 |")
        add("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for item in probe:
            add("| {d}/{w} | {qe} | {qz} | {ec} | {zc} | {dc} | {eh} | {zhh} | {zz} |".format(
                d=item["domain"], w=item["wording"],
                qe=item["query_en"][:38], qz=item["query_zh"][:26],
                ec=item["en"]["count"], zc=item["zh"]["count"],
                dc=item["count_delta"], eh=item["en"]["hit_rate"],
                zhh=item["zh"]["hit_rate"],
                zz="是" if item["zh"]["zero"] else "否",
            ))
        add("")

    add(f"## {t['sort_probe']}")
    add("")
    add("> 同一个查询，一次不传 sort、一次刻意传 `citation_count` 降序。"
        "用于量化退化本身，并确认「生产代码必须不传 sort」这条约束到今天是否仍成立。")
    add("")
    add("**判定口径**：`hit 无sort` 与 `hit 有sort` 都高**不能**说明 sort 无害。"
        "实测 `security/standard` 传 sort 后命中率仍是 1.0——因为「按被引排序」返回的"
        "是该主题里被引最高的论文，标题依然切题；它的退化表现为**被引中位数从 0.5 "
        "跳到 328.5**、以及**与相关性排序的结果集几乎不重合**。所以三个信号一起看："
        "命中率骤降 / 被引分布暴涨 / 结果集重合度低，任一成立即说明两种排序不是一回事。")
    add("")
    add("| domain/wording | query | hit 无sort | hit 有sort | Δ | 并集 无sort | 并集 有sort | median 无sort | median 有sort | max 有sort | 重合条数 |")
    add("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for probe in report["sort_probe"]["groups"]:
        add("| {d}/{w} | `{q}` | {a} | {b} | {c} | {au} | {bu} | {dm} | {sm} | {sx} | {ov} |".format(
            d=probe["domain"], w=probe["wording"], q=probe["query"][:44],
            a=probe["unsorted_hit_rate"], b=probe["sorted_hit_rate"],
            c=probe["hit_rate_delta"],
            au=probe.get("unsorted_union_coverage"), bu=probe.get("sorted_union_coverage"),
            dm=probe["unsorted_citation_median"],
            sm=probe["sorted_citation_median"], sx=probe["sorted_citation_max"],
            ov=probe.get("overlap_count"),
        ))
    add("")
    for probe in report["sort_probe"]["groups"]:
        add(f"**{probe['domain']} / {probe['wording']}**")
        add("")
        add("| | 无 sort | 有 sort |")
        add("| --- | --- | --- |")
        for i in range(5):
            left = probe["unsorted_titles"][i] if i < len(probe["unsorted_titles"]) else ""
            right = probe["sorted_titles"][i] if i < len(probe["sorted_titles"]) else ""
            add(f"| {i + 1} | {left[:78]} | {right[:78]} |")
        add("")

    add(f"## {t['phase_b']}")
    add("")
    alloc = report["phase_b"]["quota_allocation"]
    add(f"- declared: `{', '.join(alloc['declared_sources'])}`")
    add(f"- sources_per_query: {alloc['sources_per_query']}")
    add(f"- resolved: `{', '.join(alloc['resolved_sources'])}`")
    add(f"- occupancy_ok: {alloc['occupancy_ok']}")
    add("")
    add("| domain/wording | query | sources (status) | merged 前→后 | 跨源合并 | Phase A 条数 | verdict |")
    add("| --- | --- | --- | --- | --- | --- | --- |")
    for group in report["phase_b"]["groups"]:
        sources = ", ".join(f"{s['source']}:{s['status']}" for s in group["per_source"])
        add("| {d}/{w} | `{q}` | {s} | {b}→{a} | {c} | {pa} | {v} |".format(
            d=group["domain"], w=group["wording"], q=group["query"][:40],
            s=sources, b=group["merged_before"], a=group["merged_after"],
            c=group["cross_source_merged"], pa=group["phase_a_count"],
            v=group["verdict"],
        ))
    add("")

    add(f"## {t['comparison']}")
    add("")
    add(f"### {t['phase_ab']}")
    add("")
    rows = report["run_comparison"]["phase_a_vs_phase_b"]
    if rows:
        add("| domain/wording | A count | B count | Δcount | A hit | B hit | Δhit | 生效源数 |")
        add("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for row in rows:
            add("| {d}/{w} | {ac} | {bc} | {dc} | {ah} | {bh} | {dh} | {es} |".format(
                d=row["domain"], w=row["wording"],
                ac=row["phase_a_sciverse_only"]["count"],
                bc=row["phase_b_dual_source"]["count"],
                dc=row["count_delta"],
                ah=row["phase_a_sciverse_only"]["hit_rate"],
                bh=row["phase_b_dual_source"]["hit_rate"],
                dh=row["hit_rate_delta"],
                es=row["phase_b_dual_source"]["effective_sources"],
            ))
    else:
        add(t["none"])
    add("")
    add(f"### {t['prev']}")
    add("")
    prev_rows = report["run_comparison"]["previous_report"]["rows"]
    if prev_rows:
        add(f"对比文件 / compared with: `{report['run_comparison']['previous_report']['file']}`")
        add("")
        add("| domain/wording | prev count | curr count | Δ | prev hit | curr hit | verdict |")
        add("| --- | --- | --- | --- | --- | --- | --- |")
        for row in prev_rows:
            add("| {d}/{w} | {pc} | {cc} | {dc} | {ph} | {ch} | {pv}→{cv} |".format(
                d=row["domain"], w=row["wording"], pc=row["prev_count"],
                cc=row["curr_count"], dc=row["count_delta"],
                ph=row["prev_hit_rate"], ch=row["curr_hit_rate"],
                pv=row["prev_verdict"], cv=row["curr_verdict"],
            ))
    else:
        add(t["no_prev"])
    add("")

    self_check = report.get("self_check")
    if self_check:
        add(f"## {t['self_check']}")
        add("")
        add(f"- {self_check['passed']}/{self_check['total']} passed")
        add("")
        add("| case | passed | detail |")
        add("| --- | --- | --- |")
        for case in self_check["cases"]:
            add(f"| {case['case']} | {'✅' if case['passed'] else '❌'} | "
                f"{str(case['detail'])[:160]} |")
        add("")

    invariant = report["invariant"]
    add(f"## {t['invariant']}")
    add("")
    add(f"- checked: `{invariant['checked_file']}`")
    add(f"- ok: {invariant['ok']}")
    if invariant["findings"]:
        for finding in invariant["findings"]:
            add(f"  - {finding}")
    add(f"- note: {invariant['note']}")
    add("")

    self_check = report.get("self_check")

    path.write_text("\n".join(out) + "\n", encoding="utf-8")


# ===========================================================================
# main
# ===========================================================================

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="检索质量验证（真实联网、消耗 Sciverse 配额；不属于 pytest）",
    )
    parser.add_argument("--self-check", action="store_true",
                        help="只跑固定夹具回归，不联网、不耗配额")
    parser.add_argument("--lang", choices=("zh", "en"), default="zh",
                        help="报告语言（默认 zh）")
    parser.add_argument("--max-groups", type=int, default=None,
                        help="只跑前 N 组（冒烟用）")
    parser.add_argument("--max-backoff", type=float, default=45.0,
                        help="Phase B 单次限流等待上限（秒）")
    parser.add_argument("--bilingual-probe", type=int, default=0,
                        help="额外为前 N 组执行中文版查询（真双语对照，额外消耗配额）")
    parser.add_argument("--no-report", action="store_true",
                        help="只打印，不写报告文件")
    args = parser.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass

    if args.self_check:
        result = run_self_check(args.lang)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 1

    env_keys = load_dotenv()
    import core.tools.sciverse_search as sciverse_search

    token_configured = sciverse_search.is_available()
    specs = MATRIX[: args.max_groups] if args.max_groups else list(MATRIX)

    print(f"检索质量验证启动：{len(specs)} 组 × 1 次 Sciverse + 3 次 sort 探测 + 5 组双源")
    print(f"token={'已配置' if token_configured else '未配置'}  "
          f"限流={RATE_PER_MINUTE}/min 最小间隔={MIN_INTERVAL_SECONDS}s")
    if not token_configured:
        print("警告：未配置 SCIVERSE_API_TOKEN，本轮会全部成为 not_configured，质量判定无意义")
    print("")

    limiter = RateLimiter()
    invariant = check_no_sort_in_production()
    self_check = run_self_check(args.lang)
    print(f"固定夹具回归：{self_check['passed']}/{self_check['total']} 通过")
    for case in self_check["cases"]:
        if not case["passed"]:
            print(f"  FAILED {case['case']}: {case['detail']}")
    print(f"静态不变量 no_sort_in_production: ok={invariant['ok']}")
    print("")

    print("Phase A：Sciverse 20 组")
    started = time.monotonic()
    groups_a = run_phase_a(limiter, specs)

    print("\nsort 探测：同一查询刻意传 sort")
    probes = run_sort_probe(limiter, groups_a)

    print("\nPhase B：5 组走默认双源全链路")
    phase_b = run_phase_b(limiter, groups_a, max_backoff=args.max_backoff)

    bilingual_probe: list[dict[str, Any]] = []
    if args.bilingual_probe > 0:
        print(f"\n双语探测：前 {args.bilingual_probe} 组的同一主题中文版")
        bilingual_probe = run_bilingual_probe(
            limiter, groups_a, args.bilingual_probe
        )

    elapsed = time.monotonic() - started
    date_tag = datetime.now().strftime("%Y%m%d")
    output_json = REPORTS_DIR / f"search-quality-{date_tag}.json"
    previous = None if args.no_report else load_previous_report(output_json)

    report: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "date_tag": date_tag,
        "report_lang": args.lang,
        "script": "tools/verify_search_quality.py",
        "environment": {
            "token_configured": token_configured,
            "dotenv_keys_seen": [k for k in env_keys if "TOKEN" in k or "KEY" in k],
            "https_proxy_present": bool(
                os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
            ),
            "rate_per_minute": RATE_PER_MINUTE,
            "min_interval_seconds": MIN_INTERVAL_SECONDS,
            "elapsed_seconds": round(elapsed, 1),
        },
        "quota": {
            "sciverse_calls": limiter.total,
            "budget": len(specs) + len(SORT_PROBE_SELECTION) + len(PHASE_B_SELECTION)
            + max(0, args.bilingual_probe),
            "rate_per_minute": RATE_PER_MINUTE,
            # 「总次数」与「每分钟上限」是两个不同维度：33 次跑 90 秒并不违规。
            # 单列实测速率，避免读者把总次数直接和 30/min 对比而误判超限。
            "elapsed_seconds": round(elapsed, 1),
            "actual_calls_per_minute": round(
                limiter.total / (elapsed / 60), 2
            ) if elapsed > 1 else None,
        },
        "thresholds": THRESHOLDS,
        "matrix": {
            "domains": list(OrderedDict.fromkeys(m["domain"] for m in MATRIX)),
            "wordings": list(WORDINGS),
            "group_count": len(MATRIX),
        },
        "invariant": invariant,
        "self_check": self_check,
        "phase_a": {"label": "Sciverse only", "groups": groups_a},
        "sort_probe": {"label": "sort degradation probe", "groups": probes},
        "phase_b": phase_b,
        "bilingual_probe": bilingual_probe,
        "summary": summarize(groups_a),
        "bilingual": bilingual_view(groups_a),
        "run_comparison": {
            "phase_a_vs_phase_b": compare_phase_a_vs_b(phase_b),
            "previous_report": {
                "file": previous["file"] if previous else None,
                "generated_at": previous["generated_at"] if previous else None,
                "rows": compare_previous(previous, groups_a),
            },
        },
    }
    report["summary"]["phase_b_verdicts"] = {
        v: sum(1 for g in phase_b["groups"] if g["verdict"] == v)
        for v in ("PASS", "WARN", "FAIL")
    }

    summary = report["summary"]
    print("")
    print(f"汇总：{summary['total']} 组  PASS={summary['by_verdict'].get('PASS', 0)} "
          f"WARN={summary['by_verdict'].get('WARN', 0)} FAIL={summary['by_verdict'].get('FAIL', 0)}")
    for group in groups_a + phase_b["groups"]:
        if group["verdict"] == "PASS":
            continue
        print(f"  {group['verdict']:<4} {group['domain']}/{group['wording']}: "
              f"{[r['zh'] for r in group['reasons']][:2]}")
    print(f"配额：Sciverse {limiter.total} 次，耗时 {elapsed:.0f}s")

    if args.no_report:
        return 0 if summary["by_verdict"].get("FAIL", 0) == 0 else 1

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    output_json.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    output_md = output_json.with_suffix(".md")
    write_markdown(report, output_md, args.lang)
    snapshot = archive_snapshot(report)
    print(f"报告：{output_json.relative_to(PROJECT_ROOT)}")
    print(f"      {output_md.relative_to(PROJECT_ROOT)}")
    if snapshot:
        print(f"历史快照：{snapshot.relative_to(PROJECT_ROOT)}（供下次跑间对比）")

    # 退出码只表达「有没有 FAIL」，便于接进人工流程时一眼判断；
    # WARN 不阻断——那需要人看标题。
    return 0 if summary["by_verdict"].get("FAIL", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
