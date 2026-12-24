"""物理一致性校验：在 LLM 判断之前先挡掉物理上不可能的材料候选。

为什么要有这一层：模型很容易生成「看起来合理、但违反基本物理」的构效关系
（比如室温下超过理论上限的导热率、密度小于元素单质的合金）。这类错误一旦
流进后面的 LLM 评估环节，会白白消耗一次调用，还会污染候选池。

放在 LLM 之前做硬筛，成本低（纯计算）、效果好（早拒绝）。校验是保守的：
只在明确越界时拒绝，拿不准就放行交给 LLM，避免把好候选误杀。
"""

from core.physics_consistency.checker import (
    PropertyCheckResult,
    check_candidate,
    check_property_window,
)

__all__ = ["PropertyCheckResult", "check_candidate", "check_property_window"]
