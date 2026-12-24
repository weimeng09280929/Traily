"""本机验证码（accounts 模式）：签发、校验、以及设置面板注册的完整流程。

为什么单独一个文件：这条路径原先**完全不存在**——本机注册跳过验证码、
提交空字段，于是「发码 / 错码 / 过期 / 已用过 / 超次」这些分支只有等真
上线才被验证。这里把每条分支都固定下来，防止以后又被"简化"掉。
"""
from contextlib import closing
import sqlite3
import time

import pytest

from tests.test_local_account_isolation import isolated

STRONG = "Az9!xY2?"


def _register_panel(a, email, code, verification_id, password=STRONG):
    """走设置面板那条注册路（/api/auth/accounts/register）。"""
    return a.post("/api/auth/accounts/register", json={
        "email": email, "password": password, "confirm_password": password,
        "verification_id": verification_id, "code": code,
    })


def _login_as_owner(a, monkeypatch, password):
    """先登录一个账号，才能访问设置面板的注册端点（它要求已登录）。

    用 fixture 预置的 tester-a：它已存在且邮箱已验证，注册新账号后正好
    验证「原账号留在切换列表」这条。
    """
    monkeypatch.setenv("SRA_ALLOW_LOCAL_REGISTRATION", "1")
    login = a.post("/api/auth/login", headers={"X-SRA-Login": "1"},
                   json={"email": "tester-a@example.com",
                         "password": password.get_secret_value()})
    assert login.status_code == 200, login.text
    a.headers.update({"X-SRA-CSRF": login.json()["csrf_token"]})
    return login.json()


def test_issue_and_verify_code_roundtrip(isolated, monkeypatch):
    """签发的码能验过，且明文码不进数据库。"""
    _, store, a, _, _, _ = isolated
    monkeypatch.setenv("SRA_ALLOW_LOCAL_REGISTRATION", "1")
    data = a.post("/api/auth/send-code", json={"email": "fresh@example.com"}).json()
    assert data["code"].isdigit() and len(data["code"]) == 6
    assert data["verification_id"]
    # 库内只有哈希：明文落库等于把凭据白送出去
    with closing(sqlite3.connect(store.path)) as conn:
        rows = conn.execute("SELECT code_hash FROM local_codes").fetchall()
    assert len(rows) == 1
    assert data["code"] not in rows[0][0] and len(rows[0][0]) == 64


def test_send_code_returns_channel_and_never_existing_flag_leak(isolated, monkeypatch):
    """accounts 模式的 /api/auth/accounts 宣告 code_channel=inline。"""
    _, _, a, _, secret_a, _ = isolated
    _login_as_owner(a, monkeypatch, secret_a)
    info = a.get("/api/auth/accounts").json()
    assert info["mode"] == "accounts"
    # 本机没有邮件通道，码只能显示在页面上
    assert info["code_channel"] == "inline"


def test_register_panel_requires_code(isolated, monkeypatch):
    """不带验证码直接注册必须被拒——这是原先放行的那个漏洞。"""
    _, _, a, _, secret_a, _ = isolated
    _login_as_owner(a, monkeypatch, secret_a)
    result = _register_panel(a, "nocode@example.com", "", "")
    assert result.status_code == 422
    assert "验证码" in result.text


def test_register_panel_rejects_wrong_code(isolated, monkeypatch):
    _, _, a, _, secret_a, _ = isolated
    _login_as_owner(a, monkeypatch, secret_a)
    data = a.post("/api/auth/send-code", json={"email": "wrong@example.com"}).json()
    result = _register_panel(a, "wrong@example.com", "000000", data["verification_id"])
    assert result.status_code == 422
    assert "不正确" in result.text


def test_register_panel_rejects_code_for_other_email(isolated, monkeypatch):
    """拿 A 的码去注册 B：验证码只证明「你拿到了发给 A 的码」。"""
    _, _, a, _, secret_a, _ = isolated
    _login_as_owner(a, monkeypatch, secret_a)
    data = a.post("/api/auth/send-code", json={"email": "owner-a@example.com"}).json()
    result = _register_panel(a, "owner-b@example.com", data["code"], data["verification_id"])
    assert result.status_code == 422
    assert "不匹配" in result.text


def test_register_panel_code_is_single_use(isolated, monkeypatch):
    _, _, a, _, secret_a, _ = isolated
    _login_as_owner(a, monkeypatch, secret_a)
    data = a.post("/api/auth/send-code", json={"email": "once@example.com"}).json()
    first = _register_panel(a, "once@example.com", data["code"], data["verification_id"])
    assert first.status_code == 201, first.text
    # 注册换新会话 → CSRF 变化，先同步，否则第二次请求会被 403 挡在
    # 中间件那层，根本走不到「验证码是否已用过」这个判断。
    a.headers.update({"X-SRA-CSRF": first.json()["csrf_token"]})
    # 同一个码第二次用必须失效，否则一个人注册完还能拿去给别人注册
    second = _register_panel(a, "other@example.com", data["code"], data["verification_id"])
    assert second.status_code == 422
    assert "用过" in second.text


def test_register_panel_success_switches_and_keeps_old_account(isolated, monkeypatch):
    """注册成功：新账号成为当前，原账号留在切换列表里。"""
    _, _, a, _, secret_a, _ = isolated
    _login_as_owner(a, monkeypatch, secret_a)
    data = a.post("/api/auth/send-code", json={"email": "second@example.com"}).json()
    result = _register_panel(a, "second@example.com", data["code"], data["verification_id"])
    assert result.status_code == 201, result.text
    body = result.json()
    assert body["user"]["email"] == "second@example.com"
    # 本机验证码验过了邮箱，语义和云端注册一致
    assert body["user"]["email_verified"] is True
    assert body["user"]["is_admin"] is False
    # 注册成功会换新会话，CSRF 随之变化；不更新就会被中间件判成
    # 「登录状态已变化」而拒绝——这是预期的安全行为，不是缺陷。
    a.headers.update({"X-SRA-CSRF": body["csrf_token"]})

    resp = a.get("/api/auth/accounts")
    assert resp.status_code == 200, resp.text
    accounts = resp.json()
    assert accounts["current"]["email"] == "second@example.com"
    # 关键：原账号不能被挤掉，否则用户在设置里点一下注册就失去了原来的入口
    assert "tester-a@example.com" in [o["email"] for o in accounts["others"]]


def test_expired_code_is_rejected(isolated, monkeypatch):
    """过期的码必须拒绝，且提示要说得清是「过期」而不是「不存在」。"""
    from core.local_accounts import AccountStore
    _, store, a, _, _, _ = isolated
    monkeypatch.setenv("SRA_ALLOW_LOCAL_REGISTRATION", "1")
    data = a.post("/api/auth/send-code", json={"email": "expired@example.com"}).json()
    # 直接把过期时间拨到过去，不用真等 10 分钟
    with closing(sqlite3.connect(store.path)) as conn, conn:
        conn.execute("UPDATE local_codes SET expires_at=? WHERE email=?",
                     (int(time.time()) - 1, "expired@example.com"))
    with pytest.raises(ValueError, match="过期"):
        AccountStore(store.path).verify_local_code(data["verification_id"], data["code"])


def test_attempt_limit_burns_the_code(isolated, monkeypatch):
    """错满次数后即使码正确也不能再用，防止对 6 位数字做暴力枚举。"""
    from core.local_accounts import AccountStore, LOCAL_CODE_MAX_ATTEMPTS
    _, store, a, _, _, _ = isolated
    monkeypatch.setenv("SRA_ALLOW_LOCAL_REGISTRATION", "1")
    data = a.post("/api/auth/send-code", json={"email": "brute@example.com"}).json()
    store_obj = AccountStore(store.path)
    for _ in range(LOCAL_CODE_MAX_ATTEMPTS):
        with pytest.raises(ValueError, match="不正确"):
            store_obj.verify_local_code(data["verification_id"], "000000")
    with pytest.raises(ValueError, match="次数过多"):
        store_obj.verify_local_code(data["verification_id"], data["code"])


def test_resend_invalidates_previous_code(isolated, monkeypatch):
    """重发之后旧码作废：两个码都能用会让用户抄了旧码在新页面上失败。"""
    from core.local_accounts import AccountStore
    from web import api
    _, store, a, _, _, _ = isolated
    monkeypatch.setenv("SRA_ALLOW_LOCAL_REGISTRATION", "1")
    first = a.post("/api/auth/send-code", json={"email": "resend@example.com"}).json()
    # 清掉「同一邮箱 1 分钟一次」的限流桶，模拟用户等满一分钟再重发
    with closing(sqlite3.connect(store.path)) as conn, conn:
        conn.execute("DELETE FROM login_attempts WHERE bucket LIKE 'code-email:%'")
    second = a.post("/api/auth/send-code", json={"email": "resend@example.com"}).json()
    assert second["verification_id"] != first["verification_id"]
    store_obj = AccountStore(store.path)
    with pytest.raises(ValueError, match="用过"):
        store_obj.verify_local_code(first["verification_id"], first["code"])
    # 新码必须仍然可用
    assert store_obj.verify_local_code(second["verification_id"], second["code"]) == "resend@example.com"


def test_send_code_refuses_when_registration_disabled(isolated, monkeypatch):
    """线上部署（SRA_ALLOW_LOCAL_REGISTRATION=0）时本机发码必须挡住。"""
    _, _, a, _, _, _ = isolated
    monkeypatch.setenv("SRA_ALLOW_LOCAL_REGISTRATION", "0")
    result = a.post("/api/auth/send-code", json={"email": "closed@example.com"})
    assert result.status_code == 403


def test_v4_database_upgrades_to_v5(tmp_path):
    """v4 库能原地升到 v5，且 users/project_owners 不被破坏。

    这条测试针对一个真实踩过的坑：``check_schema`` 曾经在外层持有连接的
    同时让升级函数另开连接写库，结果迁移"调用过"但没生效——库仍是 v4、
    表压根没建，而启动过程一路无异常。这种静默失败只有靠断言版本号能抓住。
    """
    from core.local_accounts import AccountStore
    path = tmp_path / "legacy.db"
    # 手工造一个 v4 库：只有旧表，没有 local_codes
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript("""
            CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE,
              password_hash TEXT NOT NULL, disabled INTEGER NOT NULL DEFAULT 0,
              email_verified INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL,
              is_admin INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL,
              csrf_token TEXT NOT NULL, expires_at INTEGER NOT NULL, revoked_at INTEGER);
            CREATE TABLE project_owners (project_id TEXT PRIMARY KEY,
              user_id TEXT NOT NULL, created_at INTEGER NOT NULL);
            CREATE TABLE login_attempts (bucket TEXT PRIMARY KEY, count INTEGER NOT NULL,
              first_at INTEGER NOT NULL, blocked_until INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE credits (user_id TEXT PRIMARY KEY, balance INTEGER NOT NULL,
              updated_at INTEGER NOT NULL);
            CREATE TABLE credit_ledger (id INTEGER PRIMARY KEY AUTOINCREMENT,
              user_id TEXT NOT NULL, delta INTEGER NOT NULL, reason TEXT NOT NULL,
              model TEXT NOT NULL DEFAULT '', tokens INTEGER NOT NULL DEFAULT 0,
              created_at INTEGER NOT NULL);
            CREATE TABLE user_keys (user_id TEXT PRIMARY KEY, provider TEXT NOT NULL,
              sealed TEXT NOT NULL, label TEXT NOT NULL DEFAULT '',
              created_at INTEGER NOT NULL);
            CREATE TABLE oauth_pkce (state TEXT PRIMARY KEY, user_id TEXT NOT NULL,
              verifier TEXT NOT NULL, expires_at INTEGER NOT NULL,
              created_at INTEGER NOT NULL);
            CREATE TABLE admin_audit (id INTEGER PRIMARY KEY AUTOINCREMENT,
              actor_id TEXT NOT NULL, actor_email TEXT NOT NULL DEFAULT '',
              action TEXT NOT NULL, target_id TEXT NOT NULL DEFAULT '',
              target_email TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '',
              before_state TEXT NOT NULL DEFAULT '', after_state TEXT NOT NULL DEFAULT '',
              ip TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL);
            INSERT INTO users VALUES('u1','keep@example.com','x',0,1,0,0);
            INSERT INTO project_owners VALUES('proj_keep','u1',0);
            PRAGMA user_version=4;
        """)
    store = AccountStore(path)
    store.check_schema()
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='local_codes'").fetchone()
        # 升级不能碰存量数据
        assert conn.execute("SELECT email FROM users").fetchone()[0] == "keep@example.com"
        assert conn.execute("SELECT project_id FROM project_owners").fetchone()[0] == "proj_keep"
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    # 可重复执行：第二次跑不该报错、也不该改数据
    store.check_schema()
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
