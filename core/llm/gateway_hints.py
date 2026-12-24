"""TokenDance 网关的非标准扩展：会话粘滞、模型降级、供应商路由、应用归因、恢复动作。

为什么单独抽一个模块
--------------------
这些字段**不是** OpenAI 协议的一部分，只是 TokenDance 网关的私有约定：
``X-Session-ID``、请求体里的 ``models`` / ``provider``、响应头
``TokenDance-Recovery-Action``。把它们写进 ``LLMProvider`` 会让一个通用
provider 认识某一家网关的私货，将来换网关就得清理一地特判。

所以这里只负责「把意图翻译成 header / body 片段」，provider 只管照单发出去：

    hints = GatewayHints(session_id=..., fallback_models=[...])
    hints.headers()            -> {"X-Session-ID": "..."}
    hints.body_extras(model)   -> {"models": [...]}

没有传 ``GatewayHints`` 时 provider 行为与改造前完全一致，
离线环境、其他 provider、单元测试都不受影响。
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field

# 网关对恢复动作的三个取值，见 docs/api-key-oauth「可选：处理 Key 失效与余额不足」
RECOVERY_TOP_UP = "top_up_balance"
RECOVERY_REAUTHORIZE = "reauthorize_api_key"
RECOVERY_QUOTA = "api_key_quota"

# 会话标识只用于网关内部路由，不参与鉴权。
# 长度放宽到 8–128，字符集限制在 URL 安全范围内——这个值会进请求头，
# 放任任意字符进去等于给 HTTP 头注入留口子。
_SESSION_RE = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")


def new_session_id() -> str:
    """生成一个会话标识。前缀便于在网关日志里一眼认出是本站的请求。"""
    return "sra-" + secrets.token_hex(16)


def normalize_session_id(value: str | None) -> str | None:
    """校验前端传来的会话标识；不合法就丢弃，绝不抛错。

    前端传上来的东西没理由让整个请求失败——**没有会话标识只是少省一点钱**，
    比报错好得多。所以这里返回 None 由调用方回落到"不带该头"。
    """
    if not value:
        return None
    value = value.strip()
    return value if _SESSION_RE.match(value) else None


@dataclass
class GatewayHints:
    """一次请求要带给网关的扩展信息。"""

    session_id: str | None = None
    app_url: str | None = None
    # 主模型不可用时按顺序尝试的备选模型（对应请求体 models 字段）
    fallback_models: list[str] = field(default_factory=list)
    # 供应商路由偏好（对应请求体 provider 字段）
    provider_order: list[str] = field(default_factory=list)
    provider_only: list[str] = field(default_factory=list)
    provider_ignore: list[str] = field(default_factory=list)
    allow_fallbacks: bool | None = None

    @property
    def has_provider_prefs(self) -> bool:
        return bool(
            self.provider_order or self.provider_only or self.provider_ignore
            or self.allow_fallbacks is not None
        )

    def headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.session_id:
            headers["X-Session-ID"] = self.session_id
        if self.app_url:
            headers["X-App-URL"] = self.app_url
        return headers

    def body_extras(self, model: str) -> dict:
        """拼出要合并进请求体的额外字段。

        ``models`` 里必须排除主模型自己：网关语义是「先试 model，失败再按
        models 顺序试」，把主模型塞进列表会让它在失败后被重试一次，
        白白多等一轮超时。
        """
        extras: dict = {}
        fallbacks = [m for m in self.fallback_models if m and m != model]
        if fallbacks:
            extras["models"] = fallbacks
        if self.has_provider_prefs:
            provider: dict = {}
            if self.provider_order:
                provider["order"] = list(self.provider_order)
            if self.provider_only:
                provider["only"] = list(self.provider_only)
            if self.provider_ignore:
                provider["ignore"] = list(self.provider_ignore)
            if self.allow_fallbacks is not None:
                provider["allow_fallbacks"] = bool(self.allow_fallbacks)
            extras["provider"] = provider
        return extras


def parse_recovery_action(value: str | None) -> str | None:
    """读响应头里的恢复动作；无法识别的值当作没有。"""
    if not value:
        return None
    value = value.strip().lower()
    return value if value in (RECOVERY_TOP_UP, RECOVERY_REAUTHORIZE, RECOVERY_QUOTA) else None


def recovery_message(action: str | None) -> str | None:
    """把恢复动作翻译成用户能照着做的一句话。

    三种失败的原因完全不同，混成一句"调用失败"用户只会反复重试：
    - 余额不足：充值就能继续，密钥本身没问题；
    - 密钥失效：必须重新授权，重试一万次也没用；
    - 周期额度用完：等到周期重置，或者换一把密钥。
    """
    if action == RECOVERY_TOP_UP:
        return "TokenDance 账户余额不足，需要充值后才能继续使用 AI 功能"
    if action == RECOVERY_REAUTHORIZE:
        return "密钥已失效或被删除，需要重新授权 TokenDance"
    if action == RECOVERY_QUOTA:
        return "本周期额度已用完，等额度重置后再试，或换一把密钥"
    return None
