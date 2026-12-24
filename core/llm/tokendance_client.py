"""TokenDance 开放平台与 OAuth 授权的服务端客户端。

为什么这些能力要放在服务端
--------------------------
用户的 API Key 等于钱包，一旦落到浏览器就守不住了（同源脚本能读
localStorage / sessionStorage / IndexedDB）。所以：

- **OAuth 授权码换取 key**：必须由服务端发起交换再加密落库，明文 key
  只存在于这次函数调用的栈上，不写日志、不回给前端、不进 URL。
- **余额 / 密钥限额 / 用量查询**：服务端拿着已解封的 key 去查，
  前端只看折算后的结果。
- **充值会话**：创建会话需要 key，同样只能服务端做；返回给前端的
  只有 ``payment_url`` / ``alipay_url`` / ``status_url`` 这类不含凭据的字段。

``code_verifier`` 怎么保管
--------------------------
PKCE 的关键是 verifier 只有发起方知道。这里生成后存进服务端一次性表
（``oauth_pkce``），用 ``state`` 作为索引，授权回调凭 state 取回。
**不放 sessionStorage**：那需要前端参与交换，等于把换 key 的能力交给浏览器。
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from base64 import urlsafe_b64encode

logger = logging.getLogger("sra.tokendance")

# 授权码 10 分钟过期（网关约定）；这里给 verifier 5 分钟，比 code 更短，
# 因为在授权页停留超过 5 分钟的用户大概率已经放弃，重新发起成本很低。
PKCE_TTL_SECONDS = 600


class TokenDanceError(RuntimeError):
    """开放平台调用失败。``status`` 是 HTTP 状态码（网络失败时为 0）。"""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


# ===== PKCE =====


def new_verifier() -> str:
    """生成 code_verifier。

    规范要求 43–128 个 `A-Z a-z 0-9 - . _ ~` 字符。32 字节随机数做
    base64url（去填充）后正好 43 个字符，落在下限上但熵足够（256 bit）。
    """
    return urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")


def challenge_for(verifier: str) -> str:
    """S256：challenge = base64url(sha256(verifier))，去掉填充。"""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def build_authorize_url(
    *,
    auth_url: str,
    callback_url: str,
    challenge: str,
    key_name: str = "",
    state: str = "",
    expiration: str = "never",
) -> str:
    """拼授权页地址。

    ``callback_url`` 留空就是 headless 模式（用户手动复制授权码回来）——
    部署在无法接收回调的环境时也能用。
    """
    params = {"code_challenge": challenge, "code_challenge_method": "S256"}
    if callback_url:
        params["callback_url"] = callback_url
    if key_name:
        params["key_name"] = key_name
    if state:
        params["state"] = state
    if expiration:
        params["expiration"] = expiration
    return f"{auth_url}?{urllib.parse.urlencode(params)}"


# ===== 开放平台 HTTP =====


def _portal_request(
    portal_base: str,
    path: str,
    *,
    api_key: str,
    method: str = "GET",
    body: dict | None = None,
    query: dict | None = None,
    timeout: int = 20,
) -> dict:
    """调用开放平台接口。统一在这里处理错误，调用方只管成功路径。"""
    url = portal_base.rstrip("/") + path
    if query:
        url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    # 目前只有"换 key"这一个接口不需要鉴权（此刻还没拿到 key，凭的是 code+verifier）。
    # 其余接口一律要带；用空字符串占位会发出非法的 "Bearer "，服务端直接 400。
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            payload = resp.read().decode("utf-8")
        return json.loads(payload) if payload else {}
    except urllib.error.HTTPError as exc:
        status = exc.code
        detail = ""
        try:
            detail = (json.loads(exc.read().decode("utf-8")).get("error") or {}).get("message") or ""
        except Exception:  # noqa: BLE001 - 错误体不是 JSON 就只要状态码
            detail = ""
        raise TokenDanceError(_status_message(status, detail), status) from None
    except urllib.error.URLError as exc:
        raise TokenDanceError(f"连接 TokenDance 失败：{exc.reason}", 0) from None
    except Exception as exc:  # noqa: BLE001
        raise TokenDanceError(f"TokenDance 请求异常：{type(exc).__name__}", 0) from None


def _status_message(status: int, detail: str) -> str:
    """把 HTTP 状态翻译成人话。带 detail 时优先用它——网关的说明更具体。"""
    if status == 401:
        return "密钥无效或已过期，需要重新授权"
    if status == 403:
        return "该账户已被封禁"
    if status == 400:
        return detail or "请求参数不合法"
    if status == 429:
        return "请求过于频繁，请稍等一秒再试"
    if status >= 500:
        return "TokenDance 服务暂时不可用"
    return detail or f"TokenDance 返回 HTTP {status}"


def fetch_balance(portal_base: str, api_key: str) -> dict:
    """账户余额。返回值已折算成元，原始微元也一并保留。"""
    data = _portal_request(portal_base, "/user/balance", api_key=api_key)
    balance = data.get("balance") or {}
    micro_total = int(balance.get("credits") or 0)
    micro_used = int(balance.get("credits_used") or 0)
    micro_left = int(balance.get("balance") or 0)
    return {
        "total_cny": round(micro_total / 1_000_000, 4),
        "used_cny": round(micro_used / 1_000_000, 4),
        "balance_cny": round(micro_left / 1_000_000, 4),
        "micro_total": micro_total,
        "micro_used": micro_used,
        "micro_balance": micro_left,
    }


def fetch_key_info(portal_base: str, api_key: str) -> dict:
    """当前这把 key 的名称、消费限额、有效期与实际 RPM 上限。

    这是「用户想知道自己这把 key 还有多少额度」时唯一能问的地方：
    余额接口说的是账户总额，看不出 key 自己的周期限额。
    """
    data = _portal_request(portal_base, "/key", api_key=api_key)
    quota_micro = data.get("quota_limit")
    expires_at = data.get("expires_at")
    return {
        "name": data.get("name") or "",
        # quota_limit 为 null 表示这把 key 没设消费限额（不是 0！）
        "quota_limit_cny": (round(int(quota_micro) / 1_000_000, 4)
                            if quota_micro is not None else None),
        "quota_period": data.get("quota_period") or "",
        "expires_at": int(expires_at) if expires_at else None,
        "rpm": int(data.get("effective_rpm") or 0),
    }


def fetch_usage(portal_base: str, api_key: str, *, limit: int = 20,
                window: str = "7d") -> list[dict]:
    """近期调用记录，用于和本站流水对账。

    这个接口对同一用户限流 **1 秒 1 次**，超出直接 429。所以：
    1. 只在用户主动点"对账"时调，不在每次对话后回查；
    2. 单次拉满 ``limit``（上限 500），避免分页把限流撞满；
    3. 不给自动翻页——用户要看更多就再点一次，中间自然隔开一秒。
    """
    data = _portal_request(
        portal_base, "/usage", api_key=api_key,
        query={"limit": min(max(int(limit), 1), 100), "window": window},
    )
    items = []
    for row in data.get("items") or []:
        items.append({
            "id": row.get("id") or "",
            "provider": row.get("provider_name") or "",
            "created_at": row.get("created_at") or "",
            "input_tokens": int(row.get("input_tokens") or 0),
            "output_tokens": int(row.get("output_tokens") or 0),
            "cached_tokens": int(row.get("cached_tokens") or 0),
            "cost_cny": round(int(row.get("cost") or 0) / 1_000_000, 6),
            "ok": "error" not in row,
        })
    return items


def exchange_code(portal_base: str, *, code: str, verifier: str) -> str:
    """用授权码换 API Key。返回明文 key——调用方必须立刻加密落库。

    注意这里**不带 Authorization 头**：此刻还没有 key，凭的是 code + verifier。
    """
    data = _portal_request(
        portal_base, "/auth/keys",
        api_key="",  # 不带头：此刻还没有 key，凭的是 code + verifier
        method="POST",
        body={"code": code, "code_verifier": verifier, "code_challenge_method": "S256"},
    )
    key = (data.get("key") or "").strip()
    if not key:
        raise TokenDanceError("TokenDance 没有返回密钥，请重新授权", 400)
    return key


def create_payment_session(portal_base: str, api_key: str, amount: int) -> dict:
    """创建充值会话。``amount`` 是**整数元**，最低 1、最高 100000。"""
    amount = int(amount)
    if not 1 <= amount <= 100_000:
        raise TokenDanceError("充值金额须为 1–100000 元的整数", 400)
    data = _portal_request(
        portal_base, "/payment/sessions", api_key=api_key,
        method="POST", body={"amount": amount},
    )
    session = data.get("session") or {}
    if not session.get("status_url"):
        raise TokenDanceError("TokenDance 未返回支付查询地址", 400)
    return {
        "id": session.get("id") or "",
        "amount": int(session.get("amount") or amount),
        "status": session.get("status") or "pending",
        # PC 端把这个渲染成二维码（它是聚合码内容，不是网页地址）
        "payment_url": session.get("payment_url") or "",
        # 移动端专用：支付宝 App 深链，缺失说明当前会话不支持移动支付
        "alipay_url": session.get("alipay_url") or "",
        "status_url": session.get("status_url") or "",
        "expired_at": int(session.get("expired_at") or 0),
        "created_at": int(session.get("created_at") or 0),
    }


def fetch_payment_status(portal_base: str, api_key: str, status_url: str) -> dict:
    """查询支付状态。

    ``status_url`` 是网关返回的完整地址，这里只做一次白名单校验：
    必须是 ``portal_base`` 开头的 URL。否则用户能让我们带着 key
    去请求任意地址——那等于把钱包交出去了。
    """
    if not status_url.startswith(portal_base.rstrip("/") + "/"):
        raise TokenDanceError("支付查询地址不合法", 400)
    path = status_url[len(portal_base.rstrip("/")):]
    data = _portal_request(portal_base, path, api_key=api_key)
    session = data.get("session") or data
    return {
        "id": session.get("id") or "",
        "status": session.get("status") or "pending",
        "amount": int(session.get("amount") or 0),
        "paid_at": int(session.get("paid_at") or 0),
        "expired_at": int(session.get("expired_at") or 0),
    }


def now_ts() -> int:
    return int(time.time())
