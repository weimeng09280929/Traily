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

import json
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
    # 这次调用到底走谁的额度。前端据此决定文案：
    # ``site`` 显示「消耗 N 科研点」，``own_key`` / ``own_endpoint``
    # 显示「走你自己的额度，本站科研点未扣」——否则用户看到 credits=0
    # 会以为是没记账，而不是本来就不该记。
    billing_mode: str = "site"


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


def _user_endpoint(store: AccountStore, user_id: str):
    """取出用户自带的模型接口配置；没有或解不开都返回 None。

    与 ``_user_key_secret`` 是并列的两条路，不是替代关系：一个人可以既存了
    TokenDance 官方 key，又配了一个第三方端点。调用时按下面 ``build_registry``
    的优先级选一条走，不叠加。
    """
    if not user_id:
        return None
    try:
        record = store.user_endpoint(user_id)
    except Exception:  # noqa: BLE001 - 账号库异常不该阻断调用
        return None
    if not record:
        return None

    from core import user_secrets
    from core.llm.user_endpoint import EndpointConfig

    try:
        api_key = user_secrets.unseal(record["sealed"])
    except ValueError as exc:
        # 解不开通常是主密钥换了。这里不能像 TokenDance key 那样"回退到共享 key"：
        # 用户既然配了端点，多半是不想用站点额度，静默切走会让他以为在用自己
        # 的 key。所以记一条明确日志，让下面回退到 TokenDance / 站点路径时
        # 至少可追溯到原因。
        logger.warning("用户自定义接口的密钥无法解密，本次回退: %s", exc)
        return None

    return EndpointConfig(
        base_url=record["base_url"],
        model=record["model"],
        api_key=api_key,
        tools=bool(record.get("tools")),
        vision=bool(record.get("vision")),
        reasoning=bool(record.get("reasoning")),
        protocol=record.get("protocol") or "chat",
        label=record.get("label") or "",
    )


def build_registry(store: AccountStore, user_id: str | None, config):
    """按「自定义端点 > 自带 TokenDance key > 站点共享 key」构造 registry。

    返回 ``(registry, used_user_key)``。两者都不可用时返回 ``(None, False)``。

    自定义端点排在最前，理由同 ``_user_key_secret`` 的注释：用户配了端点，
    通常意味着他明确想用自己的账号和额度，站点不该越过这个选择去用官方 key。
    """
    from core.llm import LLMRegistry

    # ===== 第一优先：用户自定义的 OpenAI 兼容端点 =====
    endpoint = _user_endpoint(store, user_id or "")
    if endpoint is not None:
        from core.llm.user_endpoint import build_provider

        provider = build_provider(
            endpoint,
            timeout=config.llm.default_timeout_seconds,
            max_retries=config.llm.max_retries,
        )
        registry = LLMRegistry.from_config(config)
        # 顶替掉 tasks.yaml 里所有可能被路由到的 provider 名，让这次调用
        # 无论落到哪个任务类型都走用户端点。只换 provider 不换模型名不行：
        # 任务配置里的 model 是 TokenDance 的编号，用户端点上不存在，
        # 所以调用方必须显式给 model_override（见 ``invoke`` 与
        # ``registry.complete`` 的 model_override 参数）。
        for name in ("tokendance", "deepseek", "openai", "local"):
            registry._providers[name] = provider
        # 记住模型名，供 ``invoke`` 取用
        registry._user_endpoint_model = endpoint.model
        return registry, True

    # ===== 第二优先：用户自带的 TokenDance key =====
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

    # ===== 兜底：站点共享 key =====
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

    # 走用户自定义端点时，模型名和价格表都不是我们这套 catalog 的：
    # catalog 里的是 TokenDance 的模型编号与校准过的单价，套在第三方端点上
    # 既可能因为编号不存在直接 404，也会算出一个跟对方账单无关的科研点数。
    # 所以这条路整个绕开 catalog：模型名用用户填的，计费记 0（他花自己的钱）。
    endpoint_model = getattr(registry, "_user_endpoint_model", None)
    is_custom_endpoint = bool(endpoint_model)

    # 管理员免费：不预扣、不结算、不写扣费流水，但仍走同一条调用链。
    # 这是站点所有者的自有额度——key 里的余额没用完就能一直用，
    # 没必要再在自己的系统里给自己记账。
    is_admin = store.is_admin(user_id)

    if is_custom_endpoint:
        # 自定义端点：不占用本站科研点，也不预扣。预扣的意义是防超支，
        # 而他花的是自己 key 里的额度，本站没有任何敞口。
        store.ensure_credits(user_id, config.llm.initial_credits)
        needed = 0
        call_model = endpoint_model
        billing_mode = "own_endpoint"
    else:
        # prompt_tokens 已在函数开头算过（auto 选型要用），这里直接复用
        needed = estimated_credits(spec, prompt_tokens, max_tokens)
        call_model = None if task_type else spec.id
        billing_mode = "own_key" if used_user_key else "site"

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
            model_override=call_model,
            # 自定义端点不认 TokenDance 的网关扩展字段（models / provider /
            # session 粘滞）。原样发过去轻则被忽略、重则 400，所以这条路不带。
            gateway_hints=(None if is_custom_endpoint
                           else _gateway_hints(config, session_id, spec)),
        )
    except Exception:
        # 调用失败：把预占全额退回。仍记一条 0 消耗的失败记录，
        # 否则用户看到余额少了又回弹，会以为系统在乱扣。
        if not used_user_key and not is_admin and not is_custom_endpoint:
            store.settle_credits(user_id, needed, 0, model=spec.id, failed=True)
        raise

    if is_custom_endpoint:
        # 自定义端点：记 0，但仍把 token 用量带给前端——用户想知道这次
        # 让对方的账单涨了多少，那是有意义的信息，只是不折算成本站科研点。
        return response.text, Charge(
            credits=0,
            balance=store.credits_balance(user_id),
            prompt_tokens=response.prompt_tokens,
            completion_tokens=response.completion_tokens,
            model=endpoint_model,
            used_user_key=True,
            billing_mode="own_endpoint",
        )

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
        billing_mode=billing_mode,
    )


def settle(store: AccountStore, user_id: str, charge: Charge, ledger_model: str = "") -> None:
    """把一次结算写进流水（供用户自查消耗去向）。

    ``invoke`` 已经写过流水了，这里只作为外部调用方（例如批量跑 pipeline
    后想补一条记录）的补充入口；直接对已结算的 Charge 再调一次会重复记账，
    所以默认什么都不做，保留函数只为兼容旧调用点。
    """
    return None


# ===== 整轮结算：聊天主链路的计量 =====
# ``invoke`` 管的是「一次模型调用」，而聊天一轮会发出 1～3 次调用
# （生成、条件修复、截断重试）。这一层把一轮里所有调用的 token 汇总起来
# 一次结算，让用户在消息卡片上看到一个数字，而不是散在审计日志里。

def turn_tokens(db_path, project_id: str, operation_id: str) -> dict:
    """汇总某个操作（一轮对话）在审计表里的真实 token 用量。

    回答的是「这一轮一共让上游处理了多少 token」，取自
    ``sra_call_audit`` 的 network 事件——那是唯一记录了上游实际返回
    ``usage`` 的地方。审计表不存在或没有网络事件时返回全 0，
    让调用方按「无法计量」处理，而不是凭空编一个数。
    """
    import sqlite3
    from pathlib import Path

    empty = {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0,
             "models": [], "measured": False}
    db = Path(db_path)
    if not db.is_file():
        return empty

    try:
        # 只读连接：计量不该影响正在进行的写入事务
        with sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=10) as conn:
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name='sra_call_audit'"
            ).fetchone():
                return empty
            rows = conn.execute(
                "SELECT usage FROM sra_call_audit WHERE project_id=? AND operation_id=? "
                "AND event='network' AND usage IS NOT NULL",
                (project_id, operation_id),
            ).fetchall()
    except sqlite3.Error:
        # 存储不可用时不能因为「算不出费用」而让整轮回复失败——
        # 内容已经生成好了，比账单数字重要得多。
        logger.warning("汇总 token 用量失败，本轮按未计量处理", exc_info=True)
        return empty

    prompt = completion = calls = 0
    models: list[str] = []
    for (raw,) in rows:
        try:
            usage = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(usage, dict):
            continue
        p = usage.get("prompt_tokens")
        c = usage.get("completion_tokens")
        if not isinstance(p, int) or not isinstance(c, int):
            continue
        prompt += p
        completion += c
        calls += 1

    measured = calls > 0
    return {"prompt_tokens": prompt, "completion_tokens": completion,
            "calls": calls, "models": models, "measured": measured}


def meter_turn(*, store: AccountStore, user_id: str, config,
               db_path, project_id: str, operation_id: str,
               model_id: str | None = None) -> dict | None:
    """给一轮对话结算科研点，返回要挂到消息上的 ``billing`` 字典。

    与 ``invoke`` 的分工：``invoke`` 是一次调用的闸门（预检余额 + 调用 +
    结算），这里是事后结算——聊天链路在 generate 内部可能发多次请求，
    而且它的调用已经在审计层受额度约束，不适合再套一层预算闸门。

    因此这里不做预检、不做预扣：token 已经花出去了，能做的只是按实记账。
    余额不足时 ``settle_credits`` 会「能扣多少扣多少」，不会让余额变负。

    返回值设计成可直接塞进 ``message.billing``：
    前端只看 ``credits`` / ``balance`` / ``billing_mode`` 三个字段，
    其余（token、调用次数）放进「本轮消耗」的展开明细里。
    ``None`` 表示这一轮不该计费（规则回复、未登录、无计费能力）。
    """
    if not user_id:
        return None

    usage = turn_tokens(db_path, project_id, operation_id)
    if not usage["measured"]:
        # 没测到 usage：可能是规则回复（压根没调模型），也可能是上游没返回
        # usage 字段。两种情况都不该编一个数字出来，返回 None 让前端不显示。
        return None

    is_admin = store.is_admin(user_id)

    # 计费模式沿用 build_registry 的优先级：自定义端点 > 自带 key > 站点额度。
    # 这里不重新调 build_registry（那会再解一次密钥、再建一次 provider），
    # 只查配置判断走哪条路，成本低得多。
    if _user_endpoint(store, user_id) is not None:
        return {
            "credits": 0,
            "balance": store.credits_balance(user_id),
            "billing_mode": "own_endpoint",
            "prompt_tokens": usage["prompt_tokens"],
            "completion_tokens": usage["completion_tokens"],
            "model": model_id or "",
            "note": "走你自己的接口，未扣本站科研点",
        }
    if _user_key_secret(store, user_id):
        return {
            "credits": 0,
            "balance": store.credits_balance(user_id),
            "billing_mode": "own_key",
            "prompt_tokens": usage["prompt_tokens"],
            "completion_tokens": usage["completion_tokens"],
            "model": model_id or "",
            "note": "走你自己的密钥，未扣本站科研点",
        }

    spec = resolve(model_id)
    actual = _credit_rate(spec, usage["prompt_tokens"], usage["completion_tokens"])

    if is_admin:
        # 管理员不扣账，但把用量报出来——「这次花了多少」对他仍有信息价值
        balance = store.credits_balance(user_id)
        credits = 0
        shortfall = 0
    else:
        store.ensure_credits(user_id, config.llm.initial_credits)
        # 这一轮没有预扣（token 已经花出去了，拦不住），所以要走
        # charge_credits 而不是 settle_credits：后者假设「先预扣、后调差额」，
        # 传 reserved=0 会算出 billed=0，一分都扣不到。
        charged = store.charge_credits(
            user_id, actual, model=spec.id,
            tokens=usage["prompt_tokens"] + usage["completion_tokens"],
        )
        balance = charged["balance"]
        credits = charged["charged"]
        shortfall = charged["shortfall"]

    return {
        "credits": credits,
        "balance": balance,
        "billing_mode": "site",
        "prompt_tokens": usage["prompt_tokens"],
        "completion_tokens": usage["completion_tokens"],
        "model": spec.id,
        "calls": usage["calls"],
        # 余额不足以付清这一笔时，前端提示充值，而不是让用户看到一个
        # 比实际便宜的消耗数字还以为一切正常。
        "shortfall": shortfall,
        "note": "" if credits else "本次未扣科研点",
    }
