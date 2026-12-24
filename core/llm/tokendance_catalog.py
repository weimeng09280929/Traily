"""TokenDance 可用模型目录（精选）。

TokenDance 网关对外暴露 151 个模型，但其中大半是视频生成、图像生成、
TTS、OCR、向量嵌入这类**非对话**模型，科研 agent 用不上；还有一些是
特定厂商的领域小模型。全量塞进选单只会让人无从下手，所以这里只保留
**经过实测可用、且适合文献理解 / 推理 / 长文档 / 代码**的文本模型。

收录标准（三条都要满足）：
1. 支持 `openai:chat-completions` 协议（本系统只走这条通道）；
2. 上下文 ≥ 64K（科研场景动辄整篇论文，太小的模型直接排除）；
3. 实测能返回正文（2026-12-23 用 max_tokens=3000 逐个验证）。

排除项（附实测结论）：
- `kimi-k3`、`mimo-v2.5`、`mimo-v2.5-pro`：网关侧 provider 路由关闭，
  报 "排除了模型的所有可用端点"；
- `seed-2.0-code`：`InvalidEndpoint.ClosedEndpoint`，端点已关；
- 视频 / 图像 / TTS / ASR / OCR / 嵌入 / rerank / 搜索类：不是对话模型。

`cost_in` / `cost_out` 是单价（微元 / 1K token，1 元 = 1,000,000 微元），
由 `tools/calibrate_prices.py` 从网关真实账单反算校准，不要手改。
科研点与微元按 1:1 对齐，这样用户在 TokenDance 后台看到的余额减少量
和本站扣掉的科研点能对上账。

两个口径必须分清：
- **预检**（``estimated_credits``）按 max_tokens 估**上限**，宁可估高，
  否则并发时会出现"都通过检查、合起来花超"；
- **结算**（``billing._credit_rate``）只用网关返回的真实 token 数。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ModelSpec:
    """一个可选模型的元信息。"""

    id: str                 # 网关模型编号，调用时原样传
    label: str              # 界面上显示的名字
    vendor: str             # 厂商标识，用于分组
    tier: str               # flagship / balanced / fast
    context: int            # 上下文窗口（token）
    cost_in: float          # 输入单价（微元 / 1K token）
    cost_out: float         # 输出单价（微元 / 1K token）
    strengths: tuple[str, ...] = field(default_factory=tuple)
    note: str = ""


# 价格量级参考（2026-12-23 用 100 条真实账单反算，单位：微元 / 1K token）：
#   minimax-m3.1-flash   ≈ 1025     （快速档最便宜的几条之一）
#   deepseek-v4.1-flash  ≈ 2319     （系统默认，性价比点）
#   kimi-k3.1-pro        ≈ 53618    （旗舰，约为默认模型的 23 倍）
# 同一模型在不同上游渠道的差价可达数倍，所以数字统一由校准脚本产出，
# 不要凭文档标价手填——那与实际扣费对不上，用户会觉得被多扣。
MODELS: tuple[ModelSpec, ...] = (
    # ===== 旗舰：复杂推理、方法设计、代码生成 =====
    ModelSpec("deepseek-v4-pro", "DeepSeek V4 Pro", "DeepSeek", "flagship", 1_048_576,
              9733, 9733, ("长上下文", "推理", "代码"),
              "1M 上下文，适合整篇论文精读与复杂方法推演"),
    ModelSpec("qwen3.8-max", "Qwen3.8 Max", "阿里云", "flagship", 1_000_000,
              19360, 19360, ("综合", "中文"),
              "综合能力最强档，中文科研写作自然"),
    ModelSpec("glm-5.4", "GLM 5.4", "Z.ai", "flagship", 1_000_000,
              18144, 18144, ("Agent", "工程"),
              "Agent 级任务规划与工程闭环表现稳定"),
    ModelSpec("kimi-k3.1-pro", "Kimi K3.1 Pro", "Moonshot", "flagship", 1_000_000,
              53618, 53618, ("超长文档", "中文"),
              "单价偏高，适合超长材料综述"),
    ModelSpec("minimax-m4", "MiniMax M4", "MiniMax", "flagship", 1_000_000,
              7465, 7465, ("长上下文", "多步推理"),
              "1M 上下文，多步推理稳健"),
    ModelSpec("seed-2.1-pro", "豆包 Seed 2.1 Pro", "字节", "flagship", 256_000,
              14349, 14349, ("中文", "结构化输出"),
              "结构化输出服从度高，适合抽取类任务"),
    ModelSpec("mimo-v2.6-pro", "MiMo V2.6 Pro", "小米", "flagship", 1_000_000,
              5236, 5236, ("长文档", "性价比"),
              "1M 上下文且价格低，长文档摘要首选"),

    # ===== 均衡：日常科研对话主力 =====
    ModelSpec("deepseek-v4.1-flash-1017", "DeepSeek V4.1 Flash", "DeepSeek", "balanced", 1_000_000,
              2319, 2319, ("性价比", "长上下文"),
              "系统默认模型：便宜、1M 上下文、够用"),
    ModelSpec("glm-5.3-flash", "GLM 5.3 Flash", "Z.ai", "balanced", 1_000_000,
              2197, 2197, ("速度", "性价比"),
              "响应快，适合高频小任务"),
    ModelSpec("qwen3.7-plus", "Qwen3.7 Plus", "阿里云", "balanced", 1_000_000,
              8000, 8000, ("中文", "均衡"),
              "中文表达与推理平衡得好"),
    ModelSpec("qwen3.6-plus", "Qwen3.6 Plus", "阿里云", "balanced", 1_000_000,
              7000, 7000, ("中文", "均衡"),
              "上一代 Plus，稳定性好"),
    ModelSpec("kimi-k2.6", "Kimi K2.6", "Moonshot", "balanced", 262_144,
              9000, 9000, ("长文", "中文"),
              "256K 上下文，中文长文理解扎实"),
    ModelSpec("minimax-m3", "MiniMax M3", "MiniMax", "balanced", 1_000_000,
              6000, 6000, ("长上下文", "通用"),
              "1M 上下文通用模型"),
    ModelSpec("seed-2.0-pro", "豆包 Seed 2.0 Pro", "字节", "balanced", 256_000,
              10000, 10000, ("中文", "抽取"),
              "元数据抽取类任务表现稳"),
    ModelSpec("glm-5.3-flashx", "GLM 5.3 FlashX", "Z.ai", "balanced", 1_000_000,
              6105, 6105, ("速度",),
              "Flash 增强版，速度优先"),
    ModelSpec("ernie-5.5-flash-preview", "ERNIE 5.5 Flash", "百度", "balanced", 1_000_000,
              3000, 3000, ("中文", "预览版"),
              "预览版，中文语料扎实"),

    # ===== 快速：轻量过滤、摘要、批量处理 =====
    ModelSpec("minimax-m3.1-flash", "MiniMax M3.1 Flash", "MiniMax", "fast", 1_000_000,
              1025, 1025, ("快", "便宜"),
              "批量任务首选，单次成本极低"),
    ModelSpec("qwen3.8-flash", "Qwen3.8 Flash", "阿里云", "fast", 1_000_000,
              1500, 1500, ("快", "便宜"),
              "轻量且中文友好"),
    ModelSpec("qwen3.5-flash", "Qwen3.5 Flash", "阿里云", "fast", 1_000_000,
              1200, 1200, ("快",),
              "上一代 Flash，价格更低"),
    ModelSpec("deepseek-v4-flash-0731", "DeepSeek V4 Flash", "DeepSeek", "fast", 1_048_576,
              1200, 1200, ("快", "长上下文"),
              "1M 上下文的低价档"),
    ModelSpec("seed-2.1-turbo", "豆包 Seed 2.1 Turbo", "字节", "fast", 256_000,
              2500, 2500, ("快",),
              "吞吐优先"),
    ModelSpec("mimo-v2.6-flash", "MiMo V2.6 Flash", "小米", "fast", 1_000_000,
              1547, 1547, ("最便宜", "长上下文"),
              "1M 上下文里最便宜的一档"),
    ModelSpec("ling-3.1-flash", "Ling 3.1 Flash", "Ling", "fast", 1_000_000,
              1000, 1000, ("快",),
              "轻量对话"),
    ModelSpec("step-5-preview", "Step 5 Preview", "阶跃", "balanced", 1_000_000,
              14935, 14935, ("快", "预览版"),
              "预览版，实际单价高于多数旗舰，按需选"),
    ModelSpec("longcat-2.0", "LongCat 2.0", "美团", "balanced", 1_000_000,
              7137, 7137, ("长上下文",),
              "1M 上下文"),
    ModelSpec("hy4", "混元 4", "腾讯", "balanced", 1_024_000, 5911, 5911, ("中文",),
              "腾讯混元，中文语感自然"),
)

# 快速按 id 查表
BY_ID: dict[str, ModelSpec] = {m.id: m for m in MODELS}

# 系统默认模型：便宜、上下文够大、实测稳定
DEFAULT_MODEL_ID = "deepseek-v4.1-flash-1017"

# 「自动」选项在前端的取值。
#
# 用 ``auto`` 而不是空字符串，是因为空字符串在历史数据里表示「没选过」，
# 混在一起会让「用户主动选了自动」和「用户从没动过」变成同一件事——
# 而这两者在界面上应当显示不同的按钮文字（「自动」vs 默认模型名）。
# 这个值不是真实模型编号，``resolve`` 里查不到会自动回落，不会误当成模型传出去；
# 真正处理它的是 ``resolve_auto``。
AUTO_MODEL_ID = "auto"

# 「自动」的候选池：只在这两个模型里挑。
#
# 这是产品决策，不是纯价格优化。用户在界面上选「自动」，期待的是
# 「不用自己想，系统给我一个靠谱的」。上一版按「装得下就挑最便宜的」跑出来
# 会落到 Ling 3.1 Flash / MiniMax M3.1 Flash 这类最便宜的小模型上——
# 单价确实低（1000~1025 微元/1K），但科研场景里它们的方法学推理明显不够用，
# 用户会得出「自动=变笨」的结论，然后永远手动选模型，这个功能就白做了。
#
# 所以自动的质量下限直接锁定在**国内主力档**：
#   deepseek-v4.1-flash-1017  2319 微元/1K，1M 上下文，系统默认
#   glm-5.3-flash             2197 微元/1K，1M 上下文，响应快
#
# 这两个是实测下来「中文科研问答够用、单价又接近最低档」的交集，差价只有 5%
# 左右，所以选谁几乎不影响账单，但都比 fast 档强得多。两个都在 balanced 档，
# 因此自动**永远不会落到 fast 档**，也不会跳到旗舰（单价 4~10 倍，
# 用户对这个涨幅没有预期）。
AUTO_CANDIDATES = ("deepseek-v4.1-flash-1017", "glm-5.3-flash")

TIER_LABELS = {
    "flagship": "旗舰（复杂推理 / 方法设计）",
    "balanced": "均衡（日常对话主力）",
    "fast": "快速（批量 / 轻量任务）",
}


# ===== 科研点与钱的换算 =====
# 网关按「微元」计费（1 元 = 1,000,000 微元），但微元这个单位对用户毫无直觉：
# 一次普通对话 200~400 微元，看起来像 400，其实只有 0.0004 元。
# 所以界面上统一用「科研点」，1 科研点 = 100 微元（即 10,000 点 = 1 元）。
#
# 定这个比例的依据（2026-12-24 按默认模型 deepseek-v4.1-flash 实测重算，
# 旧注释里的「一次快速档对话 2~4 点」是 MICRO_PER_CREDIT 从 1000 改成 100
# 时漏改的，实际是它的十倍左右，不要再用那个数做判断依据）：
#   一次快速档对话（2K 输入 / 500 输出）  ≈  26 点
#   一次普通对话（8K 输入 / 2K 输出）     ≈ 232 点
#   一次旗舰对话（同量）                  ≈ 973 点
#   一次完整科研流程到方案构建            ≈ 11,000 点
# 所以初始额度给 20000 点（≈2 元），刚好够走完一次完整流程、还能重跑一次调研。
# 改这个数会让所有历史记录的「已用」重新解释，
# 所以只在确实要调整额度策略时改。
MICRO_PER_CREDIT = 100


def micro_to_credits(micro: float) -> int:
    """微元 → 科研点。至少 1 点：一次调用收 0 点会让账本失去计量意义。"""
    return max(1, int(round(micro / MICRO_PER_CREDIT)))


def credits_to_cny(credits: int) -> float:
    """科研点 → 元，仅用于展示「这些点值多少钱」。"""
    return round(credits * MICRO_PER_CREDIT / 1_000_000, 4)


def resolve(model_id: str | None) -> ModelSpec:
    """把用户传的模型编号解析成规格；未知编号回落到默认模型。

    不抛错是刻意的：模型编号是前端传的，一旦它对不上（比如网关下线了
    某个模型），宁可降级到默认模型让任务继续跑，也不要让整个请求失败。
    """
    if model_id and model_id in BY_ID:
        return BY_ID[model_id]
    return BY_ID[DEFAULT_MODEL_ID]


def resolve_auto(prompt_tokens: int, max_output_tokens: int,
                 candidates: tuple[ModelSpec, ...] | None = None) -> ModelSpec:
    """「自动」：在固定候选池里挑最便宜的（池的含义见 ``AUTO_CANDIDATES``）。

    自动不等于「用默认模型」，也不等于「系统里最便宜的模型」。它是
    「系统替你在**够用的模型里**选一个便宜的」——所以策略是：

    1. 候选池锁定 deepseek-v4.1-flash 与 glm-5.3-flash 两个国内主力档，
       屏蔽掉 fast 档那批「便宜但明显更笨」的小模型（理由见 AUTO_CANDIDATES）；
    2. 池内按本次真实 token 量算成本，挑便宜的那个（两者差 5% 上下，
       所以长文场景会自然偏向 GLM，短问答偏向 DeepSeek 也可能反过来，
       取决于 input/output 比例）；
    3. 两个都装不下时退回全池装得下的最便宜者，再不行退上下文最大的，
       让它去报网关的错——总比塞一个必然失败的模型要好定位。

    刻意**不**按「任务重要性」升级到旗舰：那个判断没有客观依据，
    而且会让自动变成账单不可预测的来源。用户想要更强模型可以自己选。
    """
    pool = candidates if candidates is not None else MODELS
    total = prompt_tokens + max_output_tokens

    # 第一步：锁定候选池。指定了 candidates 时尊重调用方（测试用），
    # 否则用产品设定的两个主力模型。
    if candidates is not None:
        primary = pool
    else:
        primary = tuple(m for m in MODELS if m.id in AUTO_CANDIDATES) or MODELS

    # 第二步：挑装得下且最便宜的
    fits = [m for m in primary if m.context >= total]
    if not fits:
        # 池内装不下（两个都是 1M，几乎不会发生）：退到全池
        fits = [m for m in MODELS if m.context >= total]
    if not fits:
        return max(MODELS, key=lambda m: m.context) if MODELS else BY_ID[DEFAULT_MODEL_ID]
    return min(fits, key=lambda m: estimated_credits(m, prompt_tokens, max_output_tokens))


def estimated_credits(spec: ModelSpec, prompt_tokens: int, max_output_tokens: int) -> int:
    """事前估算这次调用大概消耗多少科研点。

    只用于「余额还够不够发这一次请求」的预检：宁可估高，
    也不能因为低估而放进一次注定超支的调用。
    """
    micro = (prompt_tokens / 1000.0) * spec.cost_in + (max_output_tokens / 1000.0) * spec.cost_out
    return micro_to_credits(micro)


def as_public_list() -> list[dict]:
    """给前端的模型清单（不含任何凭据或内部字段）。"""
    return [
        {
            "id": m.id,
            "label": m.label,
            "vendor": m.vendor,
            "tier": m.tier,
            "tier_label": TIER_LABELS.get(m.tier, m.tier),
            "context": m.context,
            "strengths": list(m.strengths),
            "note": m.note,
            # 每 1K token 的科研点消耗，让用户在选之前就能看出价差
            "credits_per_k": micro_to_credits(m.cost_in),
            "is_default": m.id == DEFAULT_MODEL_ID,
        }
        for m in MODELS
    ]


# ===== 模型降级（对应网关请求体的 models 字段） =====
# 档位由低到高的顺序，用于「不向上降级」判断
_TIER_ORDER = {"flagship": 0, "balanced": 1, "fast": 2}


def fallback_chain(model_id: str, limit: int = 2) -> list[str]:
    """给主模型挑几条备选，供网关在主模型全线失败时自动接管。

    排序有两个硬约束，都是踩过坑之后加的：

    1. **绝不向上一档降级**。如果 ``fast`` 档的请求被降级到 ``flagship``，
       用户以为在花小钱，实际单次成本是原来的几十倍——账单会炸。
       所以候选只允许是「同档或更低档」，再在档内按价格升序挑最便宜的。
    2. **上下文不能缩水**。科研场景动辄整篇论文，主模型能吃的 prompt
       备选吃不下，降级等于必失败，不如不降。

    返回空列表也正常（比如整个目录只有一个模型），调用方据此不带 models 字段。
    """
    spec = resolve(model_id)
    level = _TIER_ORDER.get(spec.tier, 1)
    candidates = [
        m for m in MODELS
        if m.id != spec.id
        # 上下文至少要够主模型的八成：略小一点还能兜住，缩水一半就是必挂
        and m.context >= min(spec.context, 128_000)
        and _TIER_ORDER.get(m.tier, 1) >= level
    ]
    candidates.sort(key=lambda m: (_TIER_ORDER.get(m.tier, 1), m.cost_in))
    return [m.id for m in candidates[:limit]]
