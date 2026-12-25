"""WorkBuddy 云服务认证客户端（服务端调用）。

用途：公网部署时用邮箱验证码登录，账号体系统一由 WorkBuddy 云服务托管，
本机不再保存密码哈希。流程与官方 SDK 保持一致，只是改由 Python 后端发起：

    1. POST /.cloud/auth/v1/verification        发码，返回 verification_id
    2. POST /.cloud/auth/v1/verification/verify 验码，返回一次性 verification_token
    3. POST /.cloud/auth/v1/signin               已有用户：用 token 换会话
       POST /.cloud/auth/v1/signup               新用户：用 token + 密码建号并换会话

注意：
- verification_token 只能用来换会话，不能当 Bearer token 使用。
- 会话里同时返回 access_token / refresh_token 与用户信息，本模块只暴露必要字段。
- 凭据（publishableKey）从环境变量读取，不写入代码、不打印。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

# 认证接口前缀，与 SDK 的 CLOUD_MODULE_PATHS.auth 一致
_AUTH_PREFIX = "/.cloud/auth"
_TIMEOUT_SECONDS = 25


class CloudAuthError(Exception):
    """云认证失败。message 可直接展示给用户，code 用于区分处理分支。"""

    def __init__(self, message: str, code: str = "auth_failed", status: int = 400):
        self.message = message
        self.code = code
        self.status = status
        super().__init__(message)


@dataclass(frozen=True)
class CloudUser:
    """云服务返回的登录用户。"""

    user_id: str
    email: str

    @property
    def display(self) -> str:
        return self.email or self.user_id


@dataclass(frozen=True)
class CloudSession:
    """一次登录的会话。access_token 仅用于调用云端受保护接口。"""

    user: CloudUser
    access_token: str
    refresh_token: str


def _endpoint() -> str:
    return (os.environ.get("WB_CLOUD_ENDPOINT") or "").strip().rstrip("/")


def _publishable_key() -> str:
    return (os.environ.get("WB_CLOUD_PUBLISHABLE_KEY") or "").strip()


def configured() -> bool:
    """云端认证是否已配置。未配置时调用方应回退到本机账号库。"""
    return bool(_endpoint() and _publishable_key())


def _request(path: str, payload: dict[str, Any] | None, *, bearer: str | None = None) -> dict[str, Any]:
    """向云认证接口发一个 JSON 请求，返回解析后的 JSON。

    有意不打印任何请求体或响应体：其中包含验证码与会话令牌。
    """
    base = _endpoint()
    key = _publishable_key()
    if not base or not key:
        raise CloudAuthError("云端登录尚未配置，请先完成部署配置", "not_configured", 503)

    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        base + _AUTH_PREFIX + path,
        data=data,
        method="POST" if payload is not None else "GET",
        headers={
            "x-wb-webapp-access-key": key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            **({"Authorization": f"Bearer {bearer}"} if bearer else {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            raw = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        raise _translate(raw, exc.code) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise CloudAuthError("暂时无法连接登录服务，请稍后重试", "network_error", 503) from None

    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        raise CloudAuthError("登录服务返回了无法识别的内容", "bad_response", 502) from None


def _translate(raw: str, status: int) -> CloudAuthError:
    """把上游错误转成用户能看懂的中文，不暴露内部细节。"""
    text = raw or ""
    lowered = text.lower()
    if "does not match" in lowered or "invalid_argument" in lowered and "验证码" in text:
        return CloudAuthError("验证码不正确或已过期，请重新获取", "invalid_code", 422)
    if "invalid_client" in lowered:
        # 这是部署配置问题，不是用户操作问题
        return CloudAuthError("登录服务配置无效，请联系站点维护者", "invalid_client", 503)
    # 上游对"邮箱没注册过"回 FAILED_PRECONDITION / 账号不存在。
    # 注册时候的 is_user 本来就告诉前端这个邮箱存不存在，所以这里直说不会额外泄露什么，
    # 反而比"登录未完成"有用：用户能立刻知道该去注册，而不是反复重试。
    if ("failed_precondition" in lowered or "账号不存在" in text
            or "not exist" in lowered or "user_not_found" in lowered):
        return CloudAuthError("该邮箱还没有注册，请先注册账号", "user_not_found", 404)
    # 密码错归到 invalid_grant / invalid_credentials，统一回"邮箱或密码不正确"。
    #
    # ⚠️ 别在这里写「账号不存在也模糊掉，防枚举」——上面那段已经先返回 404 了，
    # 那句注释会和实际行为相反，误导下一个读代码的人。真实策略是：
    # **有意**在登录/发码环节告诉用户邮箱是否存在（省他一趟白跑：知道自己
    # 该去注册，而不是对着密码反复重试）。代价是允许被枚举，真正把枚举成本
    # 抬起来的是 send_code 那边的「同邮箱 60 秒、同来源 1 分钟」限流，
    # 而不是这里的措辞。要改成收口策略，得连上面那段一起改，不能只动这句。
    if ("invalid_grant" in lowered or "invalid_credentials" in lowered
            or "invalid login" in lowered or "password" in lowered and status in {400, 401}):
        return CloudAuthError("邮箱或密码不正确", "bad_credentials", 401)
    if status == 429 or "too many" in lowered or "frequent" in lowered:
        return CloudAuthError("请求过于频繁，请稍后再试", "rate_limited", 429)
    if "already" in lowered or "exists" in lowered:
        return CloudAuthError("该邮箱已注册，请直接登录", "already_exists", 409)
    if status >= 500:
        return CloudAuthError("登录服务暂时不可用，请稍后重试", "upstream_error", 503)
    return CloudAuthError("登录未完成，请稍后重试", "auth_failed", 400)


def send_code(email: str) -> tuple[str, bool]:
    """发送邮箱验证码。

    返回 (verification_id, is_existing_user)。is_existing_user 由云端给出，
    不靠"先试登录再试注册"猜测，避免把真实错误掩盖成注册尝试。
    """
    body = _request("/v1/verification", {"email": email, "usage": "email"})
    verification_id = body.get("verification_id")
    if not isinstance(verification_id, str) or not verification_id:
        raise CloudAuthError("验证码未能发出，请稍后重试", "no_verification_id", 502)
    return verification_id, body.get("is_user") is True


def verify_code(verification_id: str, code: str) -> str:
    """校验验证码，返回一次性 verification_token。

    注意：验证码是**一次性**的。一旦本函数成功返回，这个码就作废了，
    所以后面的 signin / signup 必须带着拿到的 token 走完，不能中途再问用户。
    """
    body = _request(
        "/v1/verification/verify",
        {"verification_id": verification_id, "verification_code": code},
    )
    token = body.get("verification_token")
    if not isinstance(token, str) or not token:
        raise CloudAuthError("验证码校验未完成，请重新获取", "no_verification_token", 502)
    return token


def _session_from(body: dict[str, Any], fallback_email: str) -> CloudSession:
    """从 signin / signup 的响应里取出会话与用户。

    上游把用户 id 放在**顶层 `sub`**（与官方 SDK 的 parseSession 一致），
    并没有 `user` 子对象；因此这里先看顶层，再看嵌套对象，避免漏取。
    """
    access = body.get("access_token")
    if not isinstance(access, str) or not access:
        raise CloudAuthError("登录未完成，请稍后重试", "no_access_token", 502)
    user_raw = body.get("user") if isinstance(body.get("user"), dict) else {}
    metadata = body.get("user_metadata") if isinstance(body.get("user_metadata"), dict) else {}
    user_id = ""
    for source, key in (
        (body, "sub"), (body, "user_id"), (body, "id"),
        (user_raw, "id"), (user_raw, "user_id"), (user_raw, "sub"),
    ):
        value = source.get(key)
        if isinstance(value, str) and value:
            user_id = value
            break
    email = ""
    for source, key in (
        (body, "email"), (body, "email_address"),
        (metadata, "email"),
        (user_raw, "email"), (user_raw, "email_address"),
    ):
        value = source.get(key)
        if isinstance(value, str) and value:
            email = value
            break
    if not user_id:
        # 没有 id 就无法把项目归属到具体账号，宁可失败也不要落到共享身份上
        raise CloudAuthError("登录信息不完整，请稍后重试", "no_user_id", 502)
    refresh = body.get("refresh_token")
    return CloudSession(
        user=CloudUser(user_id=user_id, email=email or fallback_email),
        access_token=access,
        refresh_token=refresh if isinstance(refresh, str) else "",
    )


def sign_in(email: str, verification_token: str) -> CloudSession:
    """已有用户登录：验证码换会话。"""
    body = _request(
        "/v1/signin", {"username": email, "verification_token": verification_token}
    )
    return _session_from(body, email)


def sign_in_with_password(email: str, password: str) -> CloudSession:
    """邮箱 + 密码登录。

    与验证码登录走同一个 /v1/signin，只是凭据从 verification_token
    换成 password。密码本身仍然只存在云端，本地不保存任何哈希。
    """
    body = _request("/v1/signin", {"username": email, "password": password})
    return _session_from(body, email)


def send_reset_code(email: str) -> tuple[str, bool]:
    """忘记密码：发一封用途为 PASSWORD_RESET 的验证码。

    与登录验证码用不同的 usage，云端据此区分邮件文案与校验用途；
    两者不能混用，否则重置流程会被判成无效凭据。
    """
    body = _request(
        "/v1/verification",
        {"email": email, "usage": "PASSWORD_RESET", "target": "USER"},
    )
    verification_id = body.get("verification_id")
    if not isinstance(verification_id, str) or not verification_id:
        raise CloudAuthError("验证码未能发出，请稍后重试", "no_verification_id", 502)
    return verification_id, body.get("is_user") is True


def reset_password(email: str, verification_token: str, new_password: str) -> CloudSession:
    """用重置验证码换新密码，随后自动登录。

    云端不把重置当作一次会话，所以这里打完 /v1/reset 还要再登录一次，
    用户才能像"注册好直接进入"那样继续用。
    """
    _request(
        "/v1/reset",
        {"email": email, "new_password": new_password,
         "verification_token": verification_token},
    )
    return sign_in_with_password(email, new_password)


def sign_up(email: str, verification_token: str, password: str) -> CloudSession:
    """新用户注册：设置密码建号并直接登录。密码最低长度由调用方校验。"""
    body = _request(
        "/v1/signup",
        {"email": email, "verification_token": verification_token, "password": password},
    )
    return _session_from(body, email)


def sign_out(access_token: str) -> None:
    """注销云端会话。失败不抛出：本地会话已经失效才是关键。"""
    try:
        _request("/v1/user/signout", {}, bearer=access_token)
    except CloudAuthError:
        pass
