"""科研点计费与模型调用闸门。

这一层回答一个问题：**一次模型调用该不该发出去、发出去之后扣多少点。**

顺序是刻意这样的：

1. **先算预算**：用模型单价 + prompt 长度 + max_tokens 估一个上限；
2. **预扣**：余额不够就直接拒绝，不发出请求（缺口子比超支便宜得多）；
3. **调用**：真正走网关，拿回 `usage` 里的真实 token 数；
4. **按实结算**：用真实 token 重算科研点，多退少补。

「按实结算」而不是「按估算扣」是重点：估算只用于拦住必然超支的调用，
实际扣费必须落在真实用量上，否则用户会觉得点数掉得莫名其妙。

没有配模型凭据时（例如本地 dry_run 环境）这里返回 ``None``，
由调用方回退到原有的占位数据逻辑，不影响离线开发。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from core.llm.tokendance_catalog import (
    AUTO_MODEL_ID, ModelSpec, estimated_credits, resolve, resolve_auto,
)
from core.local_accounts import AccountStore

logger = logging.getLogger("sra.billing")

# 用户自带 key 的 provider 名，与 registry 里保持一致
USER_KEY_PROVIDER = "tokendance"
# 未指定模型时走哪个任务路由（沿用 tasks.yaml 里的默认生成配置）
DEFAULT_TASK_TYPE = "design_method_formalize"


class InsufficientCredits(RuntimeError):
    """科研点不足。``balance`` / ``needed`` 供前端直接展示。"""

    def __init__(self, balance: int, needed: int):
        super().__init__(f"科研点不足：需要 {needed} 点，当前剩余 {balance} 点")
        self.balance = balance
        self.needed = needed


class ModelUnavailable(RuntimeError):
    """没有任何可用的模型凭据。"""


@dataclass
class Charge:
    """一次调用的结算结果。"""

    credits: int          # 实际扣掉的科研点
    balance: int          # 扣后余额
    prompt_tokens: int
    completion_tokens: int
    model: str
    used_user_key: bool


def _user_key_secret(store: AccountStore, user_id: str) -> str | None:
    """取出并解封用户自带的 key；没有或解不开都返回 None（回退到共享 key）。"""
    if not user_id:
        return None
    try:
        record = store.user_key(user_id)
    except Exception:  # noqa: BLE001 - 账号库异常不该阻断调用
        return None
    if not record or record.get("provider") != USER_KEY_PROVIDER:
        return None
    from core import user_secrets

    try:
        return user_secrets.unseal(record["sealed"])
    except ValueError as exc:
        # 解不开通常是主密钥换了，让用户重新授权即可，不影响本次调用
        logger.warning("用户自带密钥无法解密，回退到共享密钥: %s", exc)
        return None


def build_registry(store: AccountStore, user_id: str | None, config):
    """按「用户自带 key 优先，其次站点共享 key」构造 registry。

    返回 ``(registry, used_user_key)``。两者都不可用时返回 ``(None, False)``。
    """
    from core.llm import LLMRegistry

    secret = _user_key_secret(store, user_id or "")
    if secret:
        from core.llm.providers.openai_provider import OpenAIProvider

        base_url = (os.environ.get(config.llm.tokendance_base_url_env)
                    or config.llm.tokendance_base_url_default)
        provider = OpenAIProvider(
            api_key=secret,
            base_url=base_url,
            timeout=config.llm.default_timeout_seconds,
            max_retries=config.llm.max_retries,
            provider_name="tokendance",
        )
        registry = LLMRegistry.from_config(config)
        # 把用户 key 的 provider 临时顶替掉同名条目：调用链其他地方不用改
        registry._providers[USER_KEY_PROVIDER] = provider
        registry._providers["deepseek"] = provider  # tasks.yaml 里历史路由值
        return registry, True

    registry = LLMRegistry.from_config(config)
    if not registry._providers:
        return None, False
    return registry, False


def _credit_rate(spec: ModelSpec, prompt_tokens: int, completion_tokens: int) -> int:
    """把真实 token 用量折算成科研点（1 科研点 = 100 微元，见 catalog）。

    这里刻意不逐次回头查网关账单：usage 接口对同一用户限流 1 秒 1 次，
    而且要多一次网络往返，等于给每次对话额外加几百毫秒到几秒。
    单价表由 ``tools/calibrate_prices.py`` 用真实账单离线校准，
    运行时只做乘法——够准，且没有额外延迟。
    """
    from core.llm.tokendance_catalog import micro_to_credits

    micro = (prompt_tokens / 1000.0) * spec.cost_in + (completion_tokens / 1000.0) * spec.cost_out
    return micro_to_credits(micro)


def _gateway_hints(config, session_id: str | None, spec: ModelSpec):
    """组装这次请求要带给 TokenDance 的扩展信息。

    只有走 TokenDance 网关（站点 key 或用户自带 key）才有意义；
    以后换成别的 provider 时，这些字段对方不认，网关会直接 400，
    所以这里统一按「配置项不存在就当不支持」处理，不硬编码。

    降级链取自 ``catalog.fallback_chain``，与主模型同档或更低档——
    绝不向上降级，否则便宜模型的请求会被升到旗舰，用户不知情被扣几十倍。
    """
    from core.llm.gateway_hints import GatewayHints, normalize_session_id

    hints = GatewayHints(session_id=normalize_session_id(session_id))

    app_url_env = getattr(config.llm, "tokendance_app_url_env", "")
    if app_url_env:
        hints.app_url = (os.environ.get(app_url_env) or "").strip() or None

    if getattr(config.llm, "tokendance_fallbacks", True):
        from core.llm.tokendance_catalog import fallback_chain

        hints.fallback_models = fallback_chain(spec.id)

    # 供应商路由：只在显式配了才发，空字符串意味着交给网关默认策略。
    # 三个字段都要拆成列表——网关认的是 ["slug"] 而不是 "slug,slug"。
    for field_name, attr in (
        ("provider_order", "tokendance_provider_order"),
        ("provider_only", "tokendance_provider_only"),
        ("provider_ignore", "tokendance_provider_ignore"),
    ):
        raw = getattr(config.llm, attr, "") or ""
        values = [v.strip() for v in raw.split(",") if v.strip()]
        if values:
            setattr(hints, field_name, values)

    return hints


def invoke(
    *,
    store: AccountStore,
    user_id: str,
    config,
    model_id: str | None,
    prompt: str,
    system: str | None = None,
    max_tokens: int = 2048,
    task_type: str | None = None,
    temperature: float | None = None,
    session_id: str | None = None,
):
    """带计费的模型调用。

    ``task_type`` 给了就走任务路由（沿用 tasks.yaml 的配置）；
    没给就按 ``model_id`` 直接指定模型。

    ``session_id`` 是 TokenDance 的会话粘滞标识：同一个会话的多轮请求带上
    同一个值，网关会把它们优先路由到上一轮命中 prompt cache 的端点，
    输入按缓存价计费——省的是用户自己的科研点。留空则不带该头。

    返回 ``(text, charge)``。
    """
    # prompt 的 token 数要早算：``auto`` 模式靠它决定挑哪个模型。
    # 这个估算（字符数 // 3）本来就只用于预检，拿来做选型判断精度足够——
    # 选型松一档的代价只是多花几十点，不会选错数量级。
    prompt_tokens = max(1, len(prompt) // 3)

    if (model_id or "").strip() == AUTO_MODEL_ID:
        # 用户选了「自动」：交给系统按「装得下 + 最便宜」挑。
        # 注意这里挑出来的 spec 会作为 model_override 传给网关，
        # 所以结算和预检用的都是同一个模型，不会出现「按 A 估、按 B 扣」。
        spec = resolve_auto(prompt_tokens, max_tokens)
    else:
        spec = resolve(model_id)

    registry, used_user_key = build_registry(store, user_id, config)
    if registry is None:
        raise ModelUnavailable("当前没有可用的模型凭据，请联系站点维护者")

    # 管理员免费：不预扣、不结算、不写扣费流水，但仍走同一条调用链。
    # 这是站点所有者的自有额度——key 里的余额没用完就能一直用，
    # 没必要再在自己的系统里给自己记账。
    is_admin = store.is_admin(user_id)

    # prompt_tokens 已在函数开头算过（auto 选型要用），这里直接复用
    needed = estimated_credits(spec, prompt_tokens, max_tokens)

    # 用户自带 key 时费用从用户自己的 TokenDance 账户扣，不占本站科研点
    if is_admin:
        store.ensure_credits(user_id, config.llm.initial_credits)
    elif not used_user_key:
        balance = store.ensure_credits(user_id, config.llm.initial_credits)
        if balance < needed:
            raise InsufficientCredits(balance, needed)
        # 先预占估算值，挡住并发穿透；预占不写流水，等真实用量回来只记一条
        if store.reserve_credits(user_id, needed) is None:
            raise InsufficientCredits(store.credits_balance(user_id), needed)
    else:
        store.ensure_credits(user_id, config.llm.initial_credits)

    try:
        response = registry.complete(
            task_type=task_type or DEFAULT_TASK_TYPE,
            prompt=prompt,
            system=system,
            max_tokens_override=max_tokens,
            temperature_override=temperature,
            # 给了 model_id 就按用户选的模型走；没给则沿用 tasks.yaml 的路由
            model_override=None if task_type else spec.id,
            gateway_hints=_gateway_hints(config, session_id, spec),
        )
    except Exception:
        # 调用失败：把预占全额退回。仍记一条 0 消耗的失败记录，
        # 否则用户看到余额少了又回弹，会以为系统在乱扣。
        if not used_user_key and not is_admin:
            store.settle_credits(user_id, needed, 0, model=spec.id, failed=True)
        raise

    actual = _credit_rate(spec, response.prompt_tokens, response.completion_tokens)
    if is_admin:
        # 管理员：报实际用量给前端看（「这次花了多少」仍有意义），但余额不动。
        balance = store.credits_balance(user_id)
    elif used_user_key:
        balance = store.credits_balance(user_id)
    else:
        # 预扣 needed，按实结算：多退少补，流水只写一条
        balance = store.settle_credits(
            user_id, needed, actual, model=spec.id,
            tokens=response.prompt_tokens + response.completion_tokens,
        )

    return response.text, Charge(
        credits=actual,
        balance=balance,
        prompt_tokens=response.prompt_tokens,
        completion_tokens=response.completion_tokens,
        model=spec.id,
        used_user_key=used_user_key,
    )


def settle(store: AccountStore, user_id: str, charge: Charge, ledger_model: str = "") -> None:
    """把一次结算写进流水（供用户自查消耗去向）。

    ``invoke`` 已经写过流水了，这里只作为外部调用方（例如批量跑 pipeline
    后想补一条记录）的补充入口；直接对已结算的 Charge 再调一次会重复记账，
    所以默认什么都不做，保留函数只为兼容旧调用点。
    """
    return None
