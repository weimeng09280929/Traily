"""Local, explicitly initialized account registry; never reads project databases."""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError

SESSION_SECONDS = 7 * 24 * 60 * 60  # 7 天：登录一次可连续使用一周
# 会话剩余时间低于这个阈值时，访问会自动续期，避免用户在第 7 天被突然踢出。
SESSION_RENEW_THRESHOLD = 24 * 60 * 60  # 剩余不足 1 天就顺延
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 256
# 本机验证码（accounts 模式）的有效期与试错上限。
# 与线上对齐成 10 分钟：本机验证码是屏幕上直接显示的，不存在「邮件延迟」，
# 但保留同样的口径才能让本地跑通的分支和线上一致。
LOCAL_CODE_TTL = 10 * 60
LOCAL_CODE_MAX_ATTEMPTS = 5
# Small offline denylist, not a claim to cover all compromised passwords.
_COMMON_PASSWORDS = frozenset({
    "password", "password1", "password123", "password1234", "p@ssw0rd", "p@ssw0rd1",
    "12345678", "123456789", "1234567890", "87654321", "abcdefgh", "abcdefghij",
    "qwertyui", "qwertyuiop", "qwerty123", "qwerty12345", "admin123", "admin1234",
    "letmein1", "letmein123", "iloveyou", "welcome1", "welcome123", "changeme",
    "abc12345", "abcd1234", "qwer1234", "1qaz2wsx", "zaq12wsx", "football",
    "sunshine", "princess", "computer", "trustno1", "passw0rd",
})
_HASHER = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
_DUMMY_HASH = _HASHER.hash("unregistered-account-dummy-password")


def normalize_email(value: str) -> str:
    value = value.strip().lower()
    if len(value) > 254 or value.count("@") != 1 or any(c.isspace() for c in value):
        raise ValueError("邮箱格式不正确")
    local, domain = value.split("@")
    if not local or not domain or "." not in domain or len(local) > 64:
        raise ValueError("邮箱格式不正确")
    return value


def validate_password(value: str) -> None:
    if not MIN_PASSWORD_LENGTH <= len(value) <= MAX_PASSWORD_LENGTH or len(value.encode("utf-8")) > 1024:
        raise ValueError("密码长度须为 8–256 个字符且不超过 1024 字节")
    if value.strip().casefold() in _COMMON_PASSWORDS or len(set(value)) == 1:
        raise ValueError("密码过于常见或容易猜测，请换一个密码；建议组合大小写字母、数字和特殊符号")


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class LoginThrottled(Exception):
    def __init__(self, retry_after: int):
        self.retry_after = retry_after
        super().__init__("Login temporarily rate limited")


class AccountStore:
    def __init__(self, path: Path):
        self.path = Path(path)

    def _connect(self):
        if not self.path.is_file():
            raise RuntimeError("账号库未初始化；请先运行本地管理命令")
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                  id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE,
                  password_hash TEXT NOT NULL, disabled INTEGER NOT NULL DEFAULT 0,
                  email_verified INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL,
                  is_admin INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS sessions (
                  token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                  csrf_token TEXT NOT NULL, expires_at INTEGER NOT NULL,
                  revoked_at INTEGER);
                CREATE TABLE IF NOT EXISTS project_owners (
                  project_id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                  created_at INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS project_owners_user ON project_owners(user_id);
                CREATE TABLE IF NOT EXISTS login_attempts (
                  bucket TEXT PRIMARY KEY, count INTEGER NOT NULL, first_at INTEGER NOT NULL,
                  blocked_until INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS credits (
                  user_id TEXT PRIMARY KEY REFERENCES users(id),
                  balance INTEGER NOT NULL, updated_at INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS credit_ledger (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
                  delta INTEGER NOT NULL, reason TEXT NOT NULL, model TEXT NOT NULL DEFAULT '',
                  tokens INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS credit_ledger_user ON credit_ledger(user_id, id);
                CREATE TABLE IF NOT EXISTS user_keys (
                  user_id TEXT PRIMARY KEY REFERENCES users(id),
                  provider TEXT NOT NULL, sealed TEXT NOT NULL,
                  label TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS oauth_pkce (
                  state TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                  verifier TEXT NOT NULL, expires_at INTEGER NOT NULL,
                  created_at INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS admin_audit (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id TEXT NOT NULL,
                  actor_email TEXT NOT NULL DEFAULT '', action TEXT NOT NULL,
                  target_id TEXT NOT NULL DEFAULT '', target_email TEXT NOT NULL DEFAULT '',
                  detail TEXT NOT NULL DEFAULT '', before_state TEXT NOT NULL DEFAULT '',
                  after_state TEXT NOT NULL DEFAULT '', ip TEXT NOT NULL DEFAULT '',
                  created_at INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS admin_audit_time ON admin_audit(id DESC);
                CREATE TABLE IF NOT EXISTS local_codes (
                  verification_id TEXT PRIMARY KEY, email TEXT NOT NULL,
                  code_hash TEXT NOT NULL, purpose TEXT NOT NULL DEFAULT 'login',
                  attempts INTEGER NOT NULL DEFAULT 0,
                  expires_at INTEGER NOT NULL, consumed_at INTEGER,
                  created_at INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS local_codes_email ON local_codes(email);
                CREATE TABLE IF NOT EXISTS user_endpoints (
                  user_id TEXT PRIMARY KEY REFERENCES users(id),
                  base_url TEXT NOT NULL, model TEXT NOT NULL,
                  sealed TEXT NOT NULL, label TEXT NOT NULL DEFAULT '',
                  tools INTEGER NOT NULL DEFAULT 0, vision INTEGER NOT NULL DEFAULT 0,
                  reasoning INTEGER NOT NULL DEFAULT 0,
                  protocol TEXT NOT NULL DEFAULT 'chat',
                  created_at INTEGER NOT NULL);
                PRAGMA user_version=6;
            """)
        # 建完立刻自检一遍：新库也该走同一条校验路径，
        # 否则「建库成功但少一列」要等到第一次查询才炸。
        self.check_schema()

    def _current_version(self) -> int:
        """用一条独立连接读版本号，读完立刻关闭。

        不在外面长期持有一个连接是有原因的：升级方法内部会**再开一条**连接
        写库，如果外层连接此时仍开着（哪怕只做过一次读），里层提交时要拿
        EXCLUSIVE 锁就可能拿不到，表现成迁移静默不生效——库还是老版本，
        而升级函数看起来"跑过了"。把读写彻底错开就不会有这个问题。
        """
        with closing(self._connect()) as conn:
            return conn.execute("PRAGMA user_version").fetchone()[0]

    def check_schema(self):
        version = self._current_version()
        if version not in (1, 2, 3, 4, 5, 6):
            raise RuntimeError("账号库版本不受支持，请先执行显式升级")
        # 逐级递进，任何一级的旧库都能走到最新版本。
        # 每一步都自己开连接、自己提交，所以这里只推进局部变量。
        if version == 1:
            self._upgrade_v1_to_v2()
            version = 2
        if version == 2:
            self._upgrade_v2_to_v3()
            version = 3
        if version == 3:
            self._upgrade_v3_to_v4()
            version = 4
        if version == 4:
            self._upgrade_v4_to_v5()
            version = 5
        if version == 5:
            self._upgrade_v5_to_v6()
            version = 6
        # 所有迁移都已提交，现在才开一条新连接做收尾自检。
        with closing(self._connect()) as conn:
            # 兜底：v4 库如果是早期版本建出来的（users 表没有 is_admin 列），
            # 这里补一次。ALTER 不能进 executescript 的事务，所以单独走。
            columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
            if "is_admin" not in columns:
                conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")
                conn.commit()
            for table in ("users", "sessions", "project_owners", "login_attempts",
                          "credits", "credit_ledger", "user_keys", "oauth_pkce", "admin_audit",
                          "local_codes", "user_endpoints"):
                if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                    raise RuntimeError("账号库不完整，请检查初始化")

    def _upgrade_v1_to_v2(self):
        """给已经在线跑着的 v1 库补表：不重建、不清数据，可重复执行。"""
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS credits (
                  user_id TEXT PRIMARY KEY REFERENCES users(id),
                  balance INTEGER NOT NULL, updated_at INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS credit_ledger (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
                  delta INTEGER NOT NULL, reason TEXT NOT NULL, model TEXT NOT NULL DEFAULT '',
                  tokens INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS credit_ledger_user ON credit_ledger(user_id, id);
                CREATE TABLE IF NOT EXISTS user_keys (
                  user_id TEXT PRIMARY KEY REFERENCES users(id),
                  provider TEXT NOT NULL, sealed TEXT NOT NULL,
                  label TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL);
                PRAGMA user_version=2;
            """)

    def _upgrade_v2_to_v3(self):
        """v2 → v3：补 OAuth PKCE 暂存表。同样不重建、不动数据。"""
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS oauth_pkce (
                  state TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                  verifier TEXT NOT NULL, expires_at INTEGER NOT NULL,
                  created_at INTEGER NOT NULL);
                PRAGMA user_version=3;
            """)

    def _upgrade_v3_to_v4(self):
        """v3 → v4：管理员标识 + 管理员操作审计日志。

        管理员标识放在 users 表里而不是单独的角色表：目前只有「普通用户 / 管理员」
        两档，加一张角色表只会让每条权限判断多一次 join，收益不足以抵消复杂度。
        将来真要细分角色，再把这列迁到独立表即可，用户数据不受影响。

        审计日志设计成 append-only：只有 INSERT 路径，没有任何 UPDATE/DELETE 方法。
        管理员改了什么、改之前是什么样，几个月后还能查得到。
        """
        with closing(sqlite3.connect(self.path)) as conn, conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
            conn.execute("CREATE TABLE IF NOT EXISTS admin_audit ("
                         "id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id TEXT NOT NULL,"
                         "actor_email TEXT NOT NULL DEFAULT '', action TEXT NOT NULL,"
                         "target_id TEXT NOT NULL DEFAULT '', target_email TEXT NOT NULL DEFAULT '',"
                         "detail TEXT NOT NULL DEFAULT '', before_state TEXT NOT NULL DEFAULT '',"
                         "after_state TEXT NOT NULL DEFAULT '', ip TEXT NOT NULL DEFAULT '',"
                         "created_at INTEGER NOT NULL)")
            conn.execute("CREATE INDEX IF NOT EXISTS admin_audit_time ON admin_audit(id DESC)")
            conn.executescript("PRAGMA user_version=4;")
        # ALTER TABLE 在部分 SQLite 版本里不能和 executescript 的事务共存，
        # 单独走一次；列已存在就跳过，保证可重复执行。
        if "is_admin" not in columns:
            with closing(sqlite3.connect(self.path)) as conn, conn:
                conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")

    def _upgrade_v4_to_v5(self):
        """v4 → v5：本机邮箱验证码表。

        为什么本机也要验证码：线上（cloud 模式）注册必须过邮箱验证码，
        本机（accounts 模式）没有邮件通道，原先只能把验证码那一行整行隐藏、
        提交空字段。结果就是**本机永远测不到线上那条注册流程**——发码、
        错码、过期、重发这些分支只有等真上线才会暴露。

        本机不发邮件，改成把验证码直接回给前端显示。这样两边走的是同一套
        代码路径与同一批校验分支，差别只在「码从哪来」。

        存的是 code 的 sha256 而不是明文：本机库虽然只在自己机器上，
        但「验证码」本质上是短期凭据，明文落库没有任何好处。
        """
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS local_codes (
                  verification_id TEXT PRIMARY KEY, email TEXT NOT NULL,
                  code_hash TEXT NOT NULL, purpose TEXT NOT NULL DEFAULT 'login',
                  attempts INTEGER NOT NULL DEFAULT 0,
                  expires_at INTEGER NOT NULL, consumed_at INTEGER,
                  created_at INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS local_codes_email ON local_codes(email);
            """)
            conn.executescript("PRAGMA user_version=5;")

    def _upgrade_v5_to_v6(self):
        """v5 → v6：用户自带模型接口（自定义 OpenAI 兼容端点）。

        为什么单开一张表而不是往 user_keys 加列：``user_keys`` 以 user_id
        为主键，一个用户只能存一条，这是它承载 TokenDance 官方 key 的前提。
        自定义接口需要存 base_url、模型名、若干开关（工具调用 / 图片输入 /
        思考模式 / 协议选择），字段性质完全不同，塞进同一行会让那条记录的
        语义变成「取决于 provider 是谁」，读的地方到处要分支。分开存，
        两条路的读写各自独立。

        密文同样只存 sealed：api_key 是明文凭据，加密后才落库，读出只在
        构造 provider 的那一瞬间解封，任何接口都不回传明文——前端只看
        masked（后四位），跟 TokenDance key 一个待遇。
        """
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS user_endpoints (
                  user_id TEXT PRIMARY KEY REFERENCES users(id),
                  base_url TEXT NOT NULL,
                  model TEXT NOT NULL,
                  sealed TEXT NOT NULL,
                  label TEXT NOT NULL DEFAULT '',
                  tools INTEGER NOT NULL DEFAULT 0,
                  vision INTEGER NOT NULL DEFAULT 0,
                  reasoning INTEGER NOT NULL DEFAULT 0,
                  protocol TEXT NOT NULL DEFAULT 'chat',
                  created_at INTEGER NOT NULL);
            """)
            conn.executescript("PRAGMA user_version=6;")

    def issue_local_code(self, email: str, purpose: str = "login") -> tuple[str, str]:
        """签发一个本机验证码，返回 (verification_id, 明文 code)。

        明文 code 只在这一次返回值里出现，库里只留哈希——它马上要显示在
        页面上给用户抄，所以调用方必须原样交给前端，不能存进任何日志。
        """
        email = normalize_email(email)
        verification_id = secrets.token_urlsafe(24)
        code = f"{secrets.randbelow(900000) + 100000}"  # 6 位数字，与线上一致
        now = int(time.time())
        with closing(self._connect()) as conn, conn:
            # 同一邮箱未用掉的旧码作废：留着会让「重发」之后两个码都能用，
            # 用户抄了旧码在新页面上失败，看起来像产品坏了。
            conn.execute(
                "UPDATE local_codes SET consumed_at=? WHERE email=? AND consumed_at IS NULL",
                (now, email))
            conn.execute(
                "INSERT INTO local_codes(verification_id,email,code_hash,purpose,"
                "expires_at,created_at) VALUES(?,?,?,?,?,?)",
                (verification_id, email, _digest(code), purpose, now + LOCAL_CODE_TTL, now))
        return verification_id, code

    def verify_local_code(self, verification_id: str, code: str) -> str:
        """校验本机验证码，成功返回邮箱。所有失败分支都抛 ValueError。

        错误信息刻意分得细：本机是给开发者自己用的，写得具体能省掉
        「到底是码错了还是过期了」的排查时间。线上不这么做是因为那会
        泄露账号是否存在——本机没有这个顾虑。

        实现上**不能**把 raise 放在 ``with conn`` 里面：那样每次抛异常都会
        触发事务回滚，连刚 +1 的 attempts 一起被撤销，「错 5 次就作废」
        形同虚设（试多少次都不作数）。所以这里先算清结果、提交计数，
        再在事务外面抛。
        """
        code = (code or "").strip()
        error = None
        email = ""
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT email,code_hash,attempts,expires_at,consumed_at FROM local_codes "
                "WHERE verification_id=?", (verification_id,)).fetchone()
            now = int(time.time())
            if row is None:
                error = "验证码不存在或已失效，请重新获取"
            elif row["consumed_at"] is not None:
                error = "这个验证码已经用过了，请重新获取"
            elif row["expires_at"] < now:
                error = "验证码已过期，请重新获取"
            elif row["attempts"] >= LOCAL_CODE_MAX_ATTEMPTS:
                # 次数已用尽：顺手把这个 id 彻底作废，别留着继续被试探
                conn.execute("UPDATE local_codes SET consumed_at=? WHERE verification_id=?",
                             (now, verification_id))
                error = "尝试次数过多，请重新获取验证码"
            elif not secrets.compare_digest(row["code_hash"], _digest(code)):
                # 这一步必须落库：不提交的话，暴力枚举 6 位数字的上限就没了
                conn.execute("UPDATE local_codes SET attempts=attempts+1 WHERE verification_id=?",
                             (verification_id,))
                error = "验证码不正确"
            else:
                conn.execute("UPDATE local_codes SET consumed_at=? WHERE verification_id=?",
                             (now, verification_id))
                email = row["email"]
        # 事务已经提交，此时抛异常不会撤销上面的计数
        if error:
            raise ValueError(error)
        return email

    def create_user(self, email: str, password: str) -> str:
        email = normalize_email(email)
        validate_password(password)
        uid = uuid.uuid4().hex
        hashed = _HASHER.hash(password)
        with closing(self._connect()) as conn, conn:
            conn.execute("INSERT INTO users(id,email,password_hash,created_at) VALUES(?,?,?,?)",
                         (uid, email, hashed, int(time.time())))
        return uid

    # ===== 云端验证码账号 =====

    def cloud_user(self, email: str) -> dict | None:
        """按邮箱查已有账号（cloud 模式用）。"""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT id,email,disabled FROM users WHERE email=?", (normalize_email(email),)
            ).fetchone()
            return dict(row) if row else None

    def upsert_cloud_user(self, user_id: str, email: str) -> dict:
        """用云端返回的用户标识建立本地账号记录。

        密码由云端负责，这里不保存任何密码哈希（password_hash 存不可用占位符）。
        同一邮箱已有本地账号时把 id 对齐到云端 id，保证项目归属不分裂。
        """
        email = normalize_email(email)
        if not user_id or len(user_id) > 128:
            raise ValueError("云端账号标识不合法")
        with closing(self._connect()) as conn, conn:
            row = conn.execute("SELECT id,email,disabled FROM users WHERE email=?", (email,)).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO users(id,email,password_hash,created_at,email_verified) VALUES(?,?,?,?,1)",
                    (user_id, email, "!cloud-no-password", int(time.time())),
                )
                return {"id": user_id, "email": email, "disabled": 0}
            if row["disabled"]:
                raise ValueError("该账号已被停用")
            return dict(row)

    def open_session(self, user_id: str) -> tuple[str, str]:
        """为已核实的身份开一个本地会话，返回 (token, csrf)。"""
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with closing(self._connect()) as conn, conn:
            conn.execute("INSERT INTO sessions VALUES(?,?,?,?,NULL)",
                         (_digest(token), user_id, csrf, int(time.time()) + SESSION_SECONDS))
        return token, csrf

    def allow_registration_attempt(self, remote: str) -> bool:
        """Reserve a bounded attempt before hashing, across service restarts."""
        return self._reserve("register-ip:", remote, limit=5, window=900)

    def allow_code_attempt(self, remote: str) -> bool:
        """验证码发送的**来源**级限流。

        真正面向用户的规则是「同一邮箱 1 分钟一次」（见 allow_code_for_email），
        这条只负责兜住批量刷号。**不能设成 1 次/分钟**：校园网、公司网、运营商
        NAT 后面成千上万人共用一个出口 IP，按 IP 卡 1 分钟会让彼此互相误伤，
        表现成"我明明没发过却说我发太频繁"。宽一点只挡脚本，不影响正常人。
        """
        return self._reserve("code-ip:", remote, limit=20, window=600)

    def allow_code_for_email(self, email: str) -> bool:
        """同一邮箱 1 分钟内只能发一次，防止对着别人的邮箱反复骚扰。"""
        return self._reserve("code-email:", email.lower(), limit=1, window=60)

    def allow_login_attempt(self, remote: str, email: str) -> bool:
        """密码登录限流：来源与账号各算一份，防止暴力破解。

        注意只用于**密码**登录。验证码登录自带一次性与发码限流，
        再套一层会误伤正常的重试。
        """
        return (self._reserve("pwd-ip:", remote, limit=10, window=900)
                and self._reserve("pwd-email:", email.lower(), limit=10, window=900))

    def _reserve(self, prefix: str, remote: str, *, limit: int, window: int) -> bool:
        """在指定桶里预约一次尝试，冷却期内直接拒绝。"""
        bucket = prefix + _digest(remote)
        now = int(time.time())
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM login_attempts WHERE bucket=?", (bucket,)).fetchone()
            if row and row["blocked_until"] > now:
                return False
            count = row["count"] + 1 if row and now - row["first_at"] < window else 1
            first = row["first_at"] if row and now - row["first_at"] < window else now
            conn.execute("INSERT INTO login_attempts VALUES(?,?,?,?) ON CONFLICT(bucket) DO UPDATE SET count=excluded.count,first_at=excluded.first_at,blocked_until=excluded.blocked_until",
                         (bucket,count,first,now+window if count >= limit else 0))
            return True

    def disable_user(self, email: str):
        with closing(self._connect()) as conn, conn:
            row = conn.execute("SELECT id FROM users WHERE email=?", (normalize_email(email),)).fetchone()
            if row is None:
                raise ValueError("账号不存在")
            conn.execute("UPDATE users SET disabled=1 WHERE id=?", (row["id"],))
            conn.execute("UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                         (int(time.time()), row["id"]))

    def login(self, email: str, password: str, remote: str) -> tuple[str, str, dict] | None:
        try:
            email = normalize_email(email)
        except ValueError:
            email = "invalid"
        now = int(time.time())
        # Bound both a source and an account name, including nonexistent names.
        buckets = ("ip:" + _digest(remote), "mail:" + _digest(email))
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            blocked_until = conn.execute(
                "SELECT MAX(blocked_until) FROM login_attempts WHERE bucket IN (?,?)", buckets
            ).fetchone()[0]
            if blocked_until is not None and blocked_until > now:
                raise LoginThrottled(blocked_until - now)
            row = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            try:
                valid = _HASHER.verify(row["password_hash"] if row else _DUMMY_HASH, password)
            except (VerifyMismatchError, VerificationError):
                valid = False
            if not valid or row is None or row["disabled"]:
                for bucket in buckets:
                    prior = conn.execute("SELECT count,first_at FROM login_attempts WHERE bucket=?", (bucket,)).fetchone()
                    count = (prior["count"] + 1) if prior and now - prior["first_at"] < 900 else 1
                    first = prior["first_at"] if prior and now - prior["first_at"] < 900 else now
                    conn.execute("INSERT INTO login_attempts VALUES(?,?,?,?) ON CONFLICT(bucket) DO UPDATE SET count=excluded.count,first_at=excluded.first_at,blocked_until=excluded.blocked_until",
                                 (bucket, count, first, now + 900 if count >= 5 else 0))
                return None
            for bucket in buckets:
                conn.execute("DELETE FROM login_attempts WHERE bucket=?", (bucket,))
            token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            conn.execute("INSERT INTO sessions VALUES(?,?,?,?,NULL)",
                         (_digest(token), row["id"], csrf, now + SESSION_SECONDS))
            return token, csrf, {"id": row["id"], "email": row["email"], "email_verified": False}

    def session(self, token: str | None) -> dict | None:
        if not token:
            return None
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT u.id,u.email,u.disabled,u.email_verified,s.csrf_token,s.expires_at,s.revoked_at FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=?", (_digest(token),)).fetchone()
            if row is None or row["disabled"] or row["revoked_at"] is not None or row["expires_at"] <= int(time.time()):
                return None
            return dict(row)

    def renew_if_stale(self, token: str | None, expires_at: int) -> int | None:
        """会话剩余不足阈值时顺延一周，返回新的过期时间。

        滚动续期让"一周内不用二次登录"成立：只要用户还在用，
        就不会在某个固定时刻被踢出。返回 None 表示无需续期。
        """
        if not token:
            return None
        now = int(time.time())
        if expires_at - now > SESSION_RENEW_THRESHOLD:
            return None
        new_expiry = now + SESSION_SECONDS
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE sessions SET expires_at=? WHERE token_hash=?",
                         (new_expiry, _digest(token)))
        return new_expiry

    def logout(self, token: str | None):
        if token:
            with closing(self._connect()) as conn, conn:
                conn.execute("UPDATE sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
                             (int(time.time()), _digest(token)))

    def claim_new(self, project_id: str, user_id: str):
        with closing(self._connect()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO project_owners VALUES(?,?,?)", (project_id, user_id, int(time.time())))
            row = conn.execute("SELECT user_id FROM project_owners WHERE project_id=?", (project_id,)).fetchone()
            if row is None or row["user_id"] != user_id:
                raise PermissionError("项目不存在")

    def owns(self, project_id: str, user_id: str) -> bool:
        with closing(self._connect()) as conn:
            return conn.execute("SELECT 1 FROM project_owners WHERE project_id=? AND user_id=?", (project_id, user_id)).fetchone() is not None

    def project_ids(self, user_id: str) -> set[str]:
        with closing(self._connect()) as conn:
            return {r[0] for r in conn.execute("SELECT project_id FROM project_owners WHERE user_id=?", (user_id,))}

    # ===== 科研点（credits） =====
    # 设计要点：扣减用一条带条件的 UPDATE 完成（balance >= amount 才扣），
    # 靠 SQLite 的行级原子性挡住并发下的超额消费；
    # 不能"先查余额再扣"，那是先读后写，两个并发请求都能通过检查。

    def ensure_credits(self, user_id: str, initial: int) -> int:
        """发放初始科研点（只发一次）。返回当前余额。"""
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO credits(user_id,balance,updated_at) VALUES(?,?,?)",
                (user_id, int(initial), int(time.time())),
            )
            if cur.rowcount:
                # 开户那一刻也记一笔，否则用户第一次打开流水只有支出、看不出起点是哪来的
                conn.execute(
                    "INSERT INTO credit_ledger(user_id,delta,reason,model,tokens,created_at) "
                    "VALUES(?,?,?,'',0,?)",
                    (user_id, int(initial), "initial", int(time.time())),
                )
            row = conn.execute("SELECT balance FROM credits WHERE user_id=?", (user_id,)).fetchone()
            return int(row["balance"]) if row else 0

    def credits_balance(self, user_id: str) -> int:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT balance FROM credits WHERE user_id=?", (user_id,)).fetchone()
            return int(row["balance"]) if row else 0

    def credits_spent(self, user_id: str) -> int:
        """累计已消耗的科研点（从流水里取，补发和退款都算准）。"""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(CASE WHEN delta<0 THEN -delta ELSE 0 END),0) "
                "FROM credit_ledger WHERE user_id=?", (user_id,)
            ).fetchone()
            return int(row[0] or 0) if row else 0

    def reserve_credits(self, user_id: str, amount: int) -> int | None:
        """预扣科研点，**不写流水**。

        预扣只是防止并发穿透的临时占用，最终扣多少要等真实 token 回来才知道。
        所以预扣阶段不落账：否则一次调用会在用户账单里留下「预扣 + 补扣」两行，
        看起来像被扣了两次。流水统一由 ``settle_credits`` 写一条。
        """
        amount = max(0, int(amount))
        now = int(time.time())
        with closing(self._connect()) as conn, conn:
            if amount == 0:
                row = conn.execute("SELECT balance FROM credits WHERE user_id=?", (user_id,)).fetchone()
                return int(row["balance"]) if row else 0
            cur = conn.execute(
                "UPDATE credits SET balance=balance-?, updated_at=? WHERE user_id=? AND balance>=?",
                (amount, now, user_id, amount),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT balance FROM credits WHERE user_id=?", (user_id,)).fetchone()
            return int(row["balance"]) if row else 0

    def settle_credits(self, user_id: str, reserved: int, actual: int, *,
                       model: str = "", tokens: int = 0, failed: bool = False) -> int:
        """按真实用量结算，并写下这一笔调用唯一的一条流水。

        ``reserved`` 已经在 ``reserve_credits`` 里扣掉了，这里只调整差额；
        差额需要补扣而余额又不够时，能扣多少扣多少，余额不允许变成负数
        （用户可能是并发调用把余额花超了，宁可少收一点也不让账面出现负值）。
        """
        reserved, actual = max(0, int(reserved)), max(0, int(actual))
        now = int(time.time())
        with closing(self._connect()) as conn, conn:
            extra = max(0, actual - reserved)
            # billed 是这次实际收的钱，必须跟着实际用量走：
            # 如果沿用 reserved，用户看到"返回 3 点、账单记 4 点"，数字对不上。
            billed = min(reserved, actual)
            if extra:
                cur = conn.execute(
                    "UPDATE credits SET balance=balance-?, updated_at=? WHERE user_id=? AND balance>=?",
                    (extra, now, user_id, extra),
                )
                if cur.rowcount:  # 余额够，把差额也收上
                    billed = actual
                # 余额不够就只收到 reserved，billed 保持上面的值，不出现负余额
            elif actual < reserved:
                conn.execute(
                    "UPDATE credits SET balance=balance+?, updated_at=? WHERE user_id=?",
                    (reserved - actual, now, user_id),
                )
            if billed:
                conn.execute(
                    "INSERT INTO credit_ledger(user_id,delta,reason,model,tokens,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (user_id, -billed, "call_failed" if failed else "call",
                     model, int(tokens), now),
                )
            row = conn.execute("SELECT balance FROM credits WHERE user_id=?", (user_id,)).fetchone()
            return int(row["balance"]) if row else 0

    def spend_credits(self, user_id: str, amount: int, *, reason: str,
                      model: str = "", tokens: int = 0) -> int | None:
        """扣除科研点并记账。余额不足时返回 None 且不扣任何点数。

        返回扣后的余额，方便直接回给前端。
        """
        amount = max(0, int(amount))
        now = int(time.time())
        with closing(self._connect()) as conn, conn:
            if amount == 0:
                row = conn.execute("SELECT balance FROM credits WHERE user_id=?", (user_id,)).fetchone()
                return int(row["balance"]) if row else 0
            cur = conn.execute(
                "UPDATE credits SET balance=balance-?, updated_at=? WHERE user_id=? AND balance>=?",
                (amount, now, user_id, amount),
            )
            if cur.rowcount == 0:
                return None
            conn.execute(
                "INSERT INTO credit_ledger(user_id,delta,reason,model,tokens,created_at) VALUES(?,?,?,?,?,?)",
                (user_id, -amount, reason, model, int(tokens), now),
            )
            row = conn.execute("SELECT balance FROM credits WHERE user_id=?", (user_id,)).fetchone()
            return int(row["balance"]) if row else 0

    def charge_credits(self, user_id: str, amount: int, *, model: str = "",
                       tokens: int = 0) -> dict:
        """事后按实扣费：能扣多少扣多少，余额扣到 0 为止，绝不出现负数。

        与 ``spend_credits`` 的区别在余额不足时的行为：``spend_credits``
        要求「全额扣得动」才扣，否则一动都不动，适合**扣费前**做准入判断；
        这里用于**已经花出去之后**的记账——token 已经消耗了，模型也回了话，
        此时拒绝记账等于白送，所以按实际余额收，收不满的部分就那样。

        与 ``reserve_credits`` + ``settle_credits`` 的组合也不同：那两步假设
        「先预扣、后按实调整」，如果一次调用没经过预扣（例如聊天主链路，
        它无法在生成前估出准确额度），传 reserved=0 会让结算算出
        ``billed = min(0, actual) = 0``，一分都扣不到。

        返回 ``{"charged": 实际扣除, "balance": 扣后余额, "shortfall": 未收足的部分}``。
        ``shortfall > 0`` 表示用户余额不够付这一笔，前端可以据此提示充值。
        """
        amount = max(0, int(amount))
        now = int(time.time())
        with closing(self._connect()) as conn, conn:
            row = conn.execute(
                "SELECT balance FROM credits WHERE user_id=?", (user_id,)
            ).fetchone()
            balance = int(row["balance"]) if row else 0
            charged = min(amount, max(0, balance))
            if charged:
                conn.execute(
                    "UPDATE credits SET balance=balance-?, updated_at=? WHERE user_id=?",
                    (charged, now, user_id),
                )
                conn.execute(
                    "INSERT INTO credit_ledger(user_id,delta,reason,model,tokens,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (user_id, -charged, "call", model, int(tokens), now),
                )
            return {"charged": charged, "balance": balance - charged,
                    "shortfall": amount - charged}

    def grant_credits(self, user_id: str, amount: int, reason: str) -> int:
        """加回科研点（管理员补发、失败退款都走这里，留痕可查）。"""
        amount = int(amount)
        now = int(time.time())
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO credits(user_id,balance,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET balance=balance+excluded.balance, updated_at=excluded.updated_at",
                (user_id, amount, now),
            )
            conn.execute(
                "INSERT INTO credit_ledger(user_id,delta,reason,model,tokens,created_at) VALUES(?,?,?,'',0,?)",
                (user_id, amount, reason, now),
            )
            row = conn.execute("SELECT balance FROM credits WHERE user_id=?", (user_id,)).fetchone()
            return int(row["balance"]) if row else 0

    def credit_usage(self, user_id: str, limit: int = 30) -> list[dict]:
        """最近的科研点流水，供用户自查消耗去向。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT delta,reason,model,tokens,created_at FROM credit_ledger "
                "WHERE user_id=? ORDER BY id DESC LIMIT ?", (user_id, int(limit))
            ).fetchall()
            return [dict(r) for r in rows]

    # ===== 用户自带 TokenDance key =====
    # key 是敏感凭据：落库前用 Fernet 对称加密，密钥由 SRA_SECRET_KEY 派生。
    # 只存密文，读出来只在构造 provider 时短暂解封，绝不回传给前端。

    def save_user_key(self, user_id: str, provider: str, sealed: str, label: str = ""):
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO user_keys(user_id,provider,sealed,label,created_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET provider=excluded.provider, "
                "sealed=excluded.sealed, label=excluded.label, created_at=excluded.created_at",
                (user_id, provider, sealed, label, int(time.time())),
            )

    def user_key(self, user_id: str) -> dict | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT provider,sealed,label,created_at FROM user_keys WHERE user_id=?", (user_id,)
            ).fetchone()
            return dict(row) if row else None

    def delete_user_key(self, user_id: str):
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM user_keys WHERE user_id=?", (user_id,))

    # ===== 用户自带模型接口（自定义 OpenAI 兼容端点） =====
    # 与上面的 TokenDance key 并列但独立：一个人可以既填官方 key，
    # 又配一个第三方接口，两条路各自可用。落库前 api_key 加密，
    # 读出来只给后端构造 provider 用，接口层永远只回 masked。

    def save_user_endpoint(self, user_id: str, *, base_url: str, model: str,
                           sealed: str, label: str = "", tools: bool = False,
                           vision: bool = False, reasoning: bool = False,
                           protocol: str = "chat") -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO user_endpoints(user_id,base_url,model,sealed,label,"
                "tools,vision,reasoning,protocol,created_at) VALUES(?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET base_url=excluded.base_url, "
                "model=excluded.model, sealed=excluded.sealed, label=excluded.label, "
                "tools=excluded.tools, vision=excluded.vision, reasoning=excluded.reasoning, "
                "protocol=excluded.protocol, created_at=excluded.created_at",
                (user_id, base_url, model, sealed, label,
                 int(bool(tools)), int(bool(vision)), int(bool(reasoning)),
                 protocol, int(time.time())),
            )

    def user_endpoint(self, user_id: str) -> dict | None:
        """读出用户的自定义接口配置（含密文，仅供后端构造 provider 使用）。"""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT base_url,model,sealed,label,tools,vision,reasoning,protocol,"
                "created_at FROM user_endpoints WHERE user_id=?", (user_id,)
            ).fetchone()
            return dict(row) if row else None

    def delete_user_endpoint(self, user_id: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM user_endpoints WHERE user_id=?", (user_id,))

    # ===== OAuth PKCE 暂存 =====
    # verifier 是换 key 的唯一凭据，绝不能落到浏览器。
    # 这里按 state 存一份、限定到具体用户：同一个人打开两个授权标签页
    # 也不会互相覆盖，别人拿到 state 也用不了（user_id 对不上）。

    def stash_pkce(self, state: str, user_id: str, verifier: str, expires_at: int) -> None:
        with closing(self._connect()) as conn, conn:
            # 顺手清理过期记录，避免这张表无限长下去
            conn.execute("DELETE FROM oauth_pkce WHERE expires_at < ?", (int(time.time()),))
            conn.execute(
                "INSERT OR REPLACE INTO oauth_pkce(state,user_id,verifier,expires_at,created_at) "
                "VALUES(?,?,?,?,?)",
                (state, user_id, verifier, int(expires_at), int(time.time())),
            )

    def take_pkce(self, state: str, user_id: str) -> str | None:
        """取出并**立刻删除** verifier。

        一次性语义很重要：授权码只能成功交换一次，如果 verifier 留着，
        重放同一组 code+verifier 就变成了一次可重复的尝试窗口。
        """
        with closing(self._connect()) as conn, conn:
            row = conn.execute(
                "SELECT verifier,expires_at FROM oauth_pkce WHERE state=? AND user_id=?",
                (state, user_id),
            ).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM oauth_pkce WHERE state=?", (state,))
            if int(row["expires_at"]) < int(time.time()):
                return None
            return row["verifier"]

    # ===== 管理员：身份判断 =====

    def is_admin(self, user_id: str) -> bool:
        """是否管理员。user_id 为空（本地免登录模式）一律 False。"""
        if not user_id:
            return False
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT is_admin FROM users WHERE id=? AND disabled=0", (user_id,)
            ).fetchone()
            return bool(row and row["is_admin"])

    def set_admin(self, email: str, is_admin: bool = True) -> bool:
        """授予/撤销管理员。返回该账号是否存在。"""
        with closing(self._connect()) as conn, conn:
            cur = conn.execute("UPDATE users SET is_admin=? WHERE email=?",
                               (1 if is_admin else 0, normalize_email(email)))
            return cur.rowcount > 0

    # ===== 管理员：用户管理视图 =====

    def list_users(self, *, query: str = "", limit: int = 100, offset: int = 0) -> list[dict]:
        """用户列表，带余额、项目数、最后活跃时间。

        一次 join 出全部字段而不是逐个用户再查——管理员页面一屏可能几十行，
        逐行发查询会变成 N+1，翻页时尤其明显。
        """
        sql = [
            "SELECT u.id, u.email, u.disabled, u.email_verified, u.created_at,",
            "       u.is_admin,",
            "       COALESCE(c.balance, 0) AS balance,",
            "       (SELECT COUNT(*) FROM project_owners p WHERE p.user_id = u.id) AS project_count,",
            # 「已用」只统计真实调用消耗，不含管理员扣回——否则一次误发扣回
            # 会让管理员以为这个用户花掉了那么多点数，对账时看不懂。
            "       (SELECT COALESCE(SUM(CASE WHEN l.delta < 0 AND l.reason IN ('call','call_failed')",
            "                                   THEN -l.delta ELSE 0 END), 0)",
            "          FROM credit_ledger l WHERE l.user_id = u.id) AS spent,",
            "       (SELECT MAX(s.expires_at) FROM sessions s WHERE s.user_id = u.id",
            "          AND s.revoked_at IS NULL) AS last_session",
            "  FROM users u LEFT JOIN credits c ON c.user_id = u.id",
        ]
        params: list = []
        if query.strip():
            # 邮箱模糊匹配：管理员通常只记得邮箱的一段，精确匹配太苛刻
            sql.append(" WHERE u.email LIKE ?")
            params.append(f"%{query.strip().lower()}%")
        sql.append(" ORDER BY u.created_at DESC LIMIT ? OFFSET ?")
        params += [max(1, int(limit)), max(0, int(offset))]
        with closing(self._connect()) as conn:
            rows = conn.execute("".join(sql), params).fetchall()
            return [dict(r) for r in rows]

    def user_by_email(self, email: str) -> dict | None:
        """按邮箱取账号（含余额与管理员标识），管理员发放科研点前用来定位目标。"""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT u.id, u.email, u.disabled, u.is_admin, u.created_at,"
                "       COALESCE(c.balance, 0) AS balance"
                "  FROM users u LEFT JOIN credits c ON c.user_id = u.id"
                " WHERE u.email=?", (normalize_email(email),)
            ).fetchone()
            return dict(row) if row else None

    def user_by_id(self, user_id: str) -> dict | None:
        """按内部 id 取账号，审计日志记操作人邮箱时用。"""
        if not user_id:
            return None
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT id,email,disabled,is_admin FROM users WHERE id=?",
                               (user_id,)).fetchone()
            return dict(row) if row else None

    def recent_ledger(self, limit: int = 100) -> list[dict]:
        """全站最近的科研点流水，带上邮箱——管理员对账时要看清是谁。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT l.user_id, u.email, l.delta, l.reason, l.model, l.tokens, l.created_at"
                "  FROM credit_ledger l LEFT JOIN users u ON u.id = l.user_id"
                " ORDER BY l.id DESC LIMIT ?", (max(1, int(limit)),)
            ).fetchall()
            return [dict(r) for r in rows]

    def count_users(self) -> dict:
        """全站用户概览：总数、启用数、管理员数、总余额、总消耗。"""
        with closing(self._connect()) as conn:
            total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            disabled = conn.execute("SELECT COUNT(*) FROM users WHERE disabled=1").fetchone()[0]
            admins = conn.execute("SELECT COUNT(*) FROM users WHERE is_admin=1").fetchone()[0]
            balance = conn.execute("SELECT COALESCE(SUM(balance),0) FROM credits").fetchone()[0]
            spent = conn.execute(
                "SELECT COALESCE(SUM(CASE WHEN delta<0 THEN -delta ELSE 0 END),0) FROM credit_ledger"
            ).fetchone()[0]
            projects = conn.execute("SELECT COUNT(*) FROM project_owners").fetchone()[0]
            return {"users": total, "disabled": disabled, "admins": admins,
                    "total_balance": int(balance), "total_spent": int(spent),
                    "projects": int(projects)}

    def projects_of(self, user_id: str) -> list[str]:
        with closing(self._connect()) as conn:
            return [r[0] for r in conn.execute(
                "SELECT project_id FROM project_owners WHERE user_id=? ORDER BY created_at DESC",
                (user_id,))]

    def claim_projects(self, user_id: str, project_ids: list[str]) -> int:
        """把一批项目登记到某个用户名下。返回实际新增的条数。

        用 INSERT OR IGNORE 而不是直接 INSERT：重复执行同一个迁移脚本时
        不该报错，也不该把已有归属改到别人名下（那等于悄悄转移数据）。
        """
        now = int(time.time())
        added = 0
        with closing(self._connect()) as conn, conn:
            for pid in project_ids:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO project_owners(project_id,user_id,created_at) VALUES(?,?,?)",
                    (pid, user_id, now))
                added += cur.rowcount
        return added

    # ===== 管理员：账号状态操作 =====

    def set_disabled(self, user_id: str, disabled: bool) -> bool:
        """启用/禁用账号。禁用同时撤销全部会话，否则已登录的人还能继续用。"""
        with closing(self._connect()) as conn, conn:
            cur = conn.execute("UPDATE users SET disabled=? WHERE id=?",
                               (1 if disabled else 0, user_id))
            if disabled:
                conn.execute("UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                             (int(time.time()), user_id))
            return cur.rowcount > 0

    def reset_password(self, user_id: str, password: str) -> None:
        """管理员重置密码。重置后撤销全部会话，防止旧会话继续有效。"""
        validate_password(password)
        hashed = _HASHER.hash(password)
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hashed, user_id))
            conn.execute("UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                         (int(time.time()), user_id))

    # ===== 管理员：审计日志（append-only） =====
    # 只提供写入与读取，没有 update/delete 方法——审计日志能被改就失去意义了。

    def audit(self, *, actor_id: str, actor_email: str, action: str,
              target_id: str = "", target_email: str = "", detail: str = "",
              before_state: str = "", after_state: str = "", ip: str = "") -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO admin_audit(actor_id,actor_email,action,target_id,target_email,"
                "detail,before_state,after_state,ip,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (actor_id, actor_email, action, target_id, target_email,
                 detail, before_state, after_state, ip, int(time.time())))

    def audit_log(self, *, limit: int = 50, offset: int = 0,
                  action: str = "") -> list[dict]:
        sql = ("SELECT id,actor_id,actor_email,action,target_id,target_email,"
               "detail,before_state,after_state,ip,created_at FROM admin_audit")
        params: list = []
        if action.strip():
            sql += " WHERE action LIKE ?"
            params.append(f"%{action.strip()}%")
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        params += [max(1, int(limit)), max(0, int(offset))]
        with closing(self._connect()) as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def admin_grant(self, user_id: str, amount: int, reason: str) -> int:
        """管理员发放科研点：正数发放、负数扣回。

        走 grant_credits 同一个入口，所以流水一定留下记录；reason 会带上
        admin_grant 前缀，日后对账时能和「初始发放」「调用消耗」区分开。
        """
        amount = int(amount)
        if amount == 0:
            raise ValueError("调整数量不能为 0")
        label = f"admin_grant:{reason.strip()[:120] or '未填写原因'}"
        return self.grant_credits(user_id, amount, label)
