"""cloud 模式下「设置里添加已有账号」必须真的可用。

钉住 ``/api/auth/accounts/add`` 在 cloud 模式下返回 200 而不是 404。

背景：这个端点原先写的是 ``if _AUTH_MODE != "accounts": raise 404``。设置面板
里「＋ 添加账号」按钮**不按模式隐藏**（它和「切换 / 移除」同属一个动作组），
所以线上（cloud）用户点开、填入另一个账号的邮箱密码、点「添加并切换」，
拿到的是前端直接吐出来的 "Not Found" —— 一个每个人都点得到的坏功能。
列表里的 `/switch`、`/forget`、`/register` 三个兄弟端点都写了
``not in {"accounts","cloud"}``，只有 `/add` 漏了 cloud 分支。

这个文件专门用 cloud 模式跑，因为既有的账号测试全是 accounts 模式，
正好覆盖不到那条分支。
"""
import importlib
import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


class _FakeCloud:
    """把 core.cloud_auth 的登录换成可控的假实现。

    只替换 ``sign_in_with_password``：本测试关心的是「密码交给谁验、
    验过之后本地怎么收尾」，不关心真实的云 HTTP 往返。
    """

    def __init__(self):
        self.calls = []
        self.passwords = {}

    def sign_in_with_password(self, email, password):
        from core import cloud_auth
        self.calls.append(email)
        if self.passwords.get(email) != password:
            raise cloud_auth.CloudAuthError(
                "邮箱或密码不正确", "bad_credentials", 401)
        return cloud_auth.CloudSession(
            user=cloud_auth.CloudUser(
                user_id="uid-" + email.split("@")[0], email=email),
            access_token="access-token", refresh_token="refresh-token")


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    """cloud 模式下的一套干净环境。

    用 monkeypatch.setenv 而不是直接改 os.environ：这个文件跑完必须不留
    痕迹。既有的 ``tests/test_local_registration.py`` 里就有一次
    ``configure()`` 直接把 SRA_AUTH_MODE 写进 os.environ 没还原，
   导致全量 pytest 跑到 24% 后同进程的后续用例行为漂移（见 DEVLOG）。
    """
    env = {
        "SRA_AUTH_MODE": "cloud",
        "SRA_AUTH_INSECURE_HTTP": "1",
        "SRA_DATA_ROOT": str(tmp_path),
        "SRA_PROJECTS_DIR": str(tmp_path / "projects"),
        "SRA_ACCOUNTS_DB": str(tmp_path / "accounts.db"),
        "SRA_WEB_SKIP_GUARD": "1",
        "SRA_WEB_SKIP_PROJECT_SCAN": "1",
        "SRA_DRY_RUN": "true",
        "SRA_ALLOW_LOCAL_REGISTRATION": "0",
        # _cloud_gate() 要求「已配置」才放行；这里给非空值让守卫通过，
        # 真正的外呼被 _FakeCloud 拦住，不会出门。
        "WB_CLOUD_ENDPOINT": "https://cloud.invalid",
        "WB_CLOUD_PUBLISHABLE_KEY": "pk-test",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    from core.local_accounts import AccountStore
    store = AccountStore(tmp_path / "accounts.db")
    store.initialize()

    from core import config
    config._default_config = None
    from web import api
    api = importlib.reload(api)

    fake = _FakeCloud()
    fake.passwords = {"alice@example.com": "alice-Secret-1",
                      "bob@example.com": "bob-Secret-1"}
    monkeypatch.setattr(api.cloud_auth, "sign_in_with_password",
                        fake.sign_in_with_password)

    from tests.local_account_fixture import install
    api._account_test_state = install(api._CONFIG)
    return store, api, fake


def _sign_in_as(api, store, email):
    """直接开一个本地会话，绕开云端登录——本测试只测 /add。"""
    from core import cloud_auth
    local_user = api._cloud_account(
        cloud_auth.CloudSession(
            user=cloud_auth.CloudUser(
                user_id="uid-" + email.split("@")[0], email=email),
            access_token="at", refresh_token="rt"),
        email)
    token, csrf = store.open_session(local_user["id"])
    return local_user, token, csrf


def test_add_existing_account_works_in_cloud_mode(cloud):
    """cloud 模式下添加已有账号：200、切过去、原账号留在列表里。

    这条就是那个 404 的回归测试。恢复 ``!= "accounts"`` 会立刻红。
    """
    store, api, fake = cloud
    with TestClient(api.app) as client:
        _, token, csrf = _sign_in_as(api, store, "alice@example.com")
        client.cookies.set("sra_session", token)
        client.headers.update({"X-SRA-CSRF": csrf})

        added = client.post("/api/auth/accounts/add",
                            json={"email": "bob@example.com",
                                  "password": "bob-Secret-1"})
        assert added.status_code == 200, added.text
        assert added.json()["user"]["email"] == "bob@example.com"
        # 密码确实交给了云端，而不是拿本地那个 !cloud-no-password 占位符去验
        assert fake.calls == ["bob@example.com"]

        client.headers.update({"X-SRA-CSRF": added.json()["csrf_token"]})
        listed = client.get("/api/auth/accounts")
        assert listed.status_code == 200, listed.text
        body = listed.json()
        assert body["current"]["email"] == "bob@example.com"
        # 原账号必须还在，否则用户在设置里点一下就把自己挤掉了
        assert [o["email"] for o in body["others"]] == ["alice@example.com"]


def test_wrong_password_is_401_not_404(cloud):
    """密码错是 401「邮箱或密码不正确」，不能退化成 404。

    404 会被前端当成「这个功能不存在」，401 才是「你密码输了」。
    """
    store, api, _ = cloud
    with TestClient(api.app) as client:
        _, token, csrf = _sign_in_as(api, store, "alice@example.com")
        client.cookies.set("sra_session", token)
        client.headers.update({"X-SRA-CSRF": csrf})

        bad = client.post("/api/auth/accounts/add",
                          json={"email": "bob@example.com",
                                "password": "definitely-wrong"})
        assert bad.status_code == 401, bad.text
        assert "密码" in bad.json()["detail"]


def test_adding_self_does_not_duplicate_entry(cloud):
    """重复添加当前账号：不进 others。

    云端验过身份就够，不该像 accounts 分支那样 logout 再重开——否则同一
    账号会在列表里出现两次（旧 token 进 keep、新 token 进 sra_session）。
    """
    store, api, _ = cloud
    with TestClient(api.app) as client:
        _, token, csrf = _sign_in_as(api, store, "alice@example.com")
        client.cookies.set("sra_session", token)
        client.headers.update({"X-SRA-CSRF": csrf})

        same = client.post("/api/auth/accounts/add",
                           json={"email": "alice@example.com",
                                 "password": "alice-Secret-1"})
        assert same.status_code == 200, same.text
        assert same.json()["user"]["email"] == "alice@example.com"

        client.headers.update({"X-SRA-CSRF": same.json()["csrf_token"]})
        body = client.get("/api/auth/accounts").json()
        assert body["current"]["email"] == "alice@example.com"
        assert body["others"] == [], body["others"]


def test_add_shares_the_login_rate_limiter(cloud):
    """从设置面板试密码同样受「15 分钟 10 次」限制。

    accounts 分支的限流藏在 AccountStore.login 内部；cloud 的
    sign_in_with_password 没有这一层。不补，设置面板就成了绕过限流的侧门。
    """
    store, api, _ = cloud
    with TestClient(api.app) as client:
        _, token, csrf = _sign_in_as(api, store, "alice@example.com")
        client.cookies.set("sra_session", token)
        client.headers.update({"X-SRA-CSRF": csrf})

        codes = []
        for _ in range(12):
            response = client.post("/api/auth/accounts/add",
                                   json={"email": "carol@example.com",
                                         "password": "definitely-wrong"})
            codes.append(response.status_code)
        assert 429 in codes, codes
        # 前几次是正常的「密码不对」，后面才被限流挡住
        assert codes[0] == 401, codes
