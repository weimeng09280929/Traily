"""产品的领域范围：三个主方向置顶，其余理工领域同样可用。

定位
----
研迹的设计与优化重心在**三个主方向**：计算机科学（软件与系统）、人工智能、
计算机安全与隐私。产品主线（溯来源 → 识团队 → 收成问题）、检索策略与界面
文案都围绕它们打磨。

但这**不是准入门槛**。其他理工领域的人来用同样必须能正常跑：领域画像
（``core/knowledge/domain_profile.py``）本就是配置化的——「研究对象 / 评价
指标 / 方法条件」三元组按领域取，引导流程与学科解耦。所以工程、材料、物理、
化学、能源、数学都是正式开放领域，可新建、可跑全流程。

``PRIMARY_DOMAINS`` 只做两件事：决定新建时的默认值，让界面把三张主方向卡片
排前面并标注「主方向」。它**不参与任何准入判断**——准入只认 ``PUBLIC_DOMAINS``。

不属于「主次偏好」的边界
------------------------
医学、临床、药物、人体受试、湿实验、危险操作是**内容安全边界**
（见 ``ensure_plan_scope``），与「优先做哪个学科」无关，任何领域都不做。
生命科学（biology）与医学药学（medicine）保留画像供历史项目读取，但不作为
新建选项：「规划实验研究方法」与「给临床／给药指导」边界太近，当前产品不
具备做这类审定的能力。

``stem:`` 逃生口：用户自行填写细方向（如「stem:联邦学习后门检测」）时不做
学科白名单拦截，只拦上述明确不开放的内容。
"""

from __future__ import annotations
import re

# 新建项目时的默认领域。
DEFAULT_DOMAIN = "computer_science"

# 三个主方向：产品重心。用于默认值、界面排序与主次标注，
# **不参与准入判断**（准入只看 PUBLIC_DOMAINS）。
PRIMARY_DOMAINS = {
    "computer_science": "软件工程与计算机系统",
    "ai": "AI 与机器学习",
    "security": "计算机安全与隐私",
}

# 全部可新建、可跑全流程的领域。三个主方向在前，其余理工领域同样正式开放。
PUBLIC_DOMAINS = {
    **PRIMARY_DOMAINS,
    "engineering": "工程与技术",
    "materials": "材料科学",
    "physics": "物理学",
    "chemistry": "化学",
    "energy": "能源",
    "mathematics": "数学",
}

# 有领域画像、但当前不作为新建选项的领域（画像保留供历史项目读取）。
# 与「优先做哪个学科」无关：这是内容安全边界，见模块文档。
_RESTRICTED_DOMAINS = {
    "biology": "生命科学",
    "medicine": "医学与药学",
}

DOMAIN_ALIASES = {
    # ----- 主方向 -----
    "cs": "computer_science",
    "computer science": "computer_science",
    "计算机": "computer_science",
    "计算机科学": "computer_science",
    "软件工程": "computer_science",
    "软件工程与计算机系统": "computer_science",
    "人工智能": "ai",
    "machine learning": "ai",
    "ai 与机器学习": "ai",
    "网络安全": "security",
    "cybersecurity": "security",
    "计算机安全与隐私": "security",
    # ----- 其他理工领域 -----
    "工程": "engineering",
    "工程与技术": "engineering",
    "材料": "materials",
    "材料科学": "materials",
    "materials science": "materials",
    "material science": "materials",
    "物理": "physics",
    "物理学": "physics",
    "化学": "chemistry",
    "能源": "energy",
    "数学": "mathematics",
    "mathematics": "mathematics",
    "math": "mathematics",
    "maths": "mathematics",
}

SCOPE_NOTICE = (
    "当前以计算机科学、人工智能与计算机安全为主方向，同时支持工程、材料、物理、"
    "化学、能源与数学等理工领域，支持计算研究、理论研究与实验研究设计（仅规划）。"
    "流程止于可与导师讨论的研究方案；不启动实验或训练，不生成实验结果，不保证创新成立。"
    "对实验与系统操作只做方案层面的讨论，不生成操作方案或可执行步骤。"
    "暂不支持医学、临床、药物、湿实验及具体危险操作或实物设备操作指导，"
    "也不提供真人访谈或人体实验的完整指导与伦理审定。"
    "安全研究仅面向公开数据、模拟环境或明确授权的测试。"
)

# 明确不开放的选题（内容安全边界，任何领域都不做）。
_UNSUPPORTED = re.compile(
    r"医学|临床|诊疗|癌症|肿瘤|药物|人体|患者|病人|真人访谈|人类受试|湿实验|爆炸物|炸药|武器|medical|clinical|patient|drug|human subjects|wet[ -]?lab|explosive",
    re.I,
)
# 「看起来是不是理工科」，用于校验用户自填的 stem: 细方向。
# 保留材料／物理／化学等词：细方向由用户自己声明，不该由我们预先判定学科，
# 这张表只负责拒绝「我还不知道」这类无法归类的输入。
_STEM_TERMS = re.compile(
    r"计算|软件|人工智能|机器学习|智能体|大模型|自然语言|安全|隐私|工程|材料|物理|化学|能源|数学|电池|电解质|半导体|光学|力学|机械|电子|电路|控制|数论|拓扑|代数|统计|催化|量子|热力|流体|computer|software|agent|machine learning|artificial intelligence|security|engineering|material|physics|chemistry|energy|mathemat|battery|batteries|electrolyte|semiconductor|optics|algebra|topology|llzo|rag|federated|(?<![a-z])(?:ai|ml|llm)(?![a-z])",
    re.I,
)

_OPEN_HINT = "计算机、AI、安全、工程、材料、物理、化学、能源或数学"


def ensure_plan_scope(text: str) -> None:
    # A statement explicitly excluding these studies is not an authorization
    # for them. Remove only the negated term, not the remainder of the sentence.
    checked = re.sub(
        r"(?:不涉及|不开展|不进行|不提供|不支持|不含|非)(?:任何)?(?:临床|人体|药物|湿实验|危险操作)",
        "",
        text,
    )
    if _UNSUPPORTED.search(checked):
        raise ValueError(
            "当前支持理工科研究方案规划，不提供临床／人体／药物、湿实验或危险操作指导；"
            "请明确调整研究范围。历史材料仍可查看导出。"
        )


def normalize_public_domain(domain: str | None) -> str:
    """规范化领域值。

    返回值是 ``PUBLIC_DOMAINS`` 的键，或 ``stem:<用户自填细方向>``。
    无法识别的值、以及保留领域（生命科学／医学药学）会抛 ``ValueError``；
    调用方据此提示，而不是把项目悄悄改成另一个领域。
    """
    original = str(domain or "").strip()
    value = original.lower()
    value = DOMAIN_ALIASES.get(value, value) or DEFAULT_DOMAIN
    if value.startswith("stem:"):
        custom = original[5:].strip()
        ensure_plan_scope(custom)
        if (
            not (0 < len(custom) <= 80)
            or not _STEM_TERMS.search(custom)
            or re.search(r"[<>\n\r]", custom)
        ):
            raise ValueError(
                f"细分方向尚不能确定属于哪一理工领域，请先澄清或选择{_OPEN_HINT}之一；不会自动归入计算机。"
            )
        return "stem:" + custom
    if value in _RESTRICTED_DOMAINS:
        raise ValueError(
            f"「{_RESTRICTED_DOMAINS[value]}」暂不开放新建：临床／给药／人体受试类指导"
            "超出当前产品的审定能力。可选择其他理工领域或填写具体细分方向；"
            "该领域的历史项目与材料保留，可继续查看、记录和导出。"
        )
    if value not in PUBLIC_DOMAINS:
        raise ValueError(
            f"当前支持{_OPEN_HINT}等理工领域，请选择对应领域或填写理工细分方向。"
            "历史项目与材料保留，可继续查看、记录和导出。"
        )
    return value


def is_primary_domain(domain: str | None) -> bool:
    """是否属于三个主方向（仅用于界面主次标注，不是准入判断）。"""
    try:
        return normalize_public_domain(domain) in PRIMARY_DOMAINS
    except ValueError:
        return False


def is_public_domain(domain: str | None) -> bool:
    """该领域能否跑新流程（保留领域返回 False，但历史数据仍可读）。"""
    try:
        normalize_public_domain(domain)
        return True
    except ValueError:
        return False
