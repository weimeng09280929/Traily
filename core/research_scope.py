"""首版产品的开放范围；不删除旧领域画像，也不迁移历史项目。

定位
----
研迹当前面向**三个方向**：计算机科学（软件与系统）、人工智能、计算机安全
与隐私。三者共用同一条引导链路——都依赖真实论文检索、都能在公开数据与
可复现实验里落地、也都需要「先溯来源、再识团队、最后收成问题」。

收敛而不是删除的理由
--------------------
材料、物理、化学等六个领域是**上一代系统**（材料科学文献驱动发现）的遗留：
``core/knowledge/domain_profile.py`` 里的画像、``core/tools/materials_*.py``
与 Materials Project / OQMD / Nomad 数据源、抽取 schema 里的材料-性能-合成
三元组，都还在服务历史项目。删掉任何一处，历史项目的对话、方案与导出会直接
报错。

所以策略是**把「能不能新建 / 能不能跑新流程」和「还认不认得这个领域」分开**：

- ``PUBLIC_DOMAINS``：可新建、可跑新流程的领域（对外展示的选项）
- ``LEGACY_DOMAINS``：仍能识别、仍能取到画像，但 ``normalize_public_domain``
  不放行；历史项目落到 ``is_public_domain() == False``，走既有的只读分支
  （见 ``web/api.py`` 的 ``view_only`` 与 422 提示），已有材料照常查看导出。

``stem:`` 逃生口保留：用户自己写细方向时（如「stem:联邦学习后门检测」）不做
学科白名单拦截，只拦明确不开放的医学／临床／湿实验等，见 ``ensure_plan_scope``。
"""

from __future__ import annotations
import re

# 新建项目的默认与首选方向。
DEFAULT_DOMAIN = "computer_science"

# 对外开放的领域：新建项目只能从这三个里选。
PUBLIC_DOMAINS = {
    "computer_science": "软件工程与计算机系统",
    "ai": "AI 与机器学习",
    "security": "计算机安全与隐私",
}

# 上一代系统开放过、当前不再开放新建的领域。
# 仅用于**识别历史值**：画像仍在 domain_profile 里，历史项目只读不改写。
# 若将来要恢复某个方向，把它挪回 PUBLIC_DOMAINS 即可，无需改动别处。
LEGACY_DOMAINS = {
    "engineering": "工程与技术",
    "materials": "材料科学",
    "physics": "物理学",
    "chemistry": "化学",
    "energy": "能源",
    "mathematics": "数学",
}

# 别名表覆盖开放领域与历史领域两部分：历史项目的 domain 可能是别名写法，
# domain_profile 取画像时也要靠这张表把「materials science」落到「materials」。
DOMAIN_ALIASES = {
    # ----- 开放领域 -----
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
    # ----- 历史领域（识别用，不在新建选项里）-----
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
    "当前版本面向计算机科学、人工智能与计算机安全三个方向，支持计算研究、"
    "理论研究与实验研究设计（仅规划）。"
    "流程止于可与导师讨论的研究方案；不启动实验或训练，不生成实验结果，不保证创新成立。"
    "对实验与系统操作只做方案层面的讨论，不生成操作方案或可执行步骤。"
    "暂不支持医学、临床、药物、湿实验及具体危险操作或实物设备操作指导，"
    "也不提供真人访谈或人体实验的完整指导与伦理审定。"
    "安全研究仅面向公开数据、模拟环境或明确授权的测试。"
)

# 明确不开放的选题（与领域开放范围是两件事：这里是「任何方向都不做」）。
_UNSUPPORTED = re.compile(
    r"医学|临床|诊疗|癌症|肿瘤|药物|人体|患者|病人|真人访谈|人类受试|湿实验|爆炸物|炸药|武器|medical|clinical|patient|drug|human subjects|wet[ -]?lab|explosive",
    re.I,
)
# 「看起来是不是理工科」，用于校验用户自填的 stem: 细方向。
# 保留材料／物理／化学等词：细方向由用户自己声明，不该由我们预先判定学科，
# 这张表的职责只是拒绝「我还不知道」这类无法归类的输入。
_STEM_TERMS = re.compile(
    r"计算|软件|人工智能|机器学习|智能体|大模型|自然语言|安全|隐私|工程|材料|物理|化学|能源|数学|电池|电解质|半导体|光学|力学|机械|电子|电路|控制|数论|拓扑|代数|统计|催化|量子|热力|流体|computer|software|agent|machine learning|artificial intelligence|security|engineering|material|physics|chemistry|energy|mathemat|battery|batteries|electrolyte|semiconductor|optics|algebra|topology|llzo|rag|federated|(?<![a-z])(?:ai|ml|llm)(?![a-z])",
    re.I,
)

_OPEN_HINT = "计算机科学、人工智能或计算机安全"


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
            "当前仅支持计算机、AI 与安全方向的研究方案规划，"
            "不提供临床／人体／药物、湿实验或危险操作指导；请明确调整研究范围。历史材料仍可查看导出。"
        )


def normalize_public_domain(domain: str | None) -> str:
    """规范化领域值；历史领域只读不迁移，不接受新建。

    返回值只可能是 ``PUBLIC_DOMAINS`` 的键，或 ``stem:<用户自填细方向>``。
    历史领域（``LEGACY_DOMAINS``）会抛 ``ValueError``——调用方据此走只读
    或拒绝新建，而不是把历史项目悄悄改成另一个方向。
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
    if value in LEGACY_DOMAINS:
        raise ValueError(
            f"该方向属于上一代系统的历史领域，当前版本不再开放新建。"
            f"请选择{_OPEN_HINT}之一，或在细分方向里填写具体问题；"
            f"原领域的历史项目与材料保留，可继续查看、记录和导出。"
        )
    if value not in PUBLIC_DOMAINS:
        raise ValueError(
            f"当前版本面向{_OPEN_HINT}三个方向，请选择对应领域或填写理工细分方向。"
            "原领域的历史项目与材料保留，可继续查看、记录和导出；"
            "暂不启动该领域的新推荐或自动科研指导。"
        )
    return value


def is_public_domain(domain: str | None) -> bool:
    """该领域是否还能跑新流程（历史领域返回 False，但数据仍可读）。"""
    try:
        normalize_public_domain(domain)
        return True
    except ValueError:
        return False
