"""科研点整轮结算与自定义接口接入。

覆盖三件事：
1. ``turn_tokens`` 能否从审计表正确汇总一轮的真实用量；
2. ``meter_turn`` 在三种计费模式下记的账对不对；
3. ``build_registry`` 的优先级（自定义端点 > 自带 key > 站点额度）。
"""

import json
import sqlite3
import time
from pathlib import Path

import pytest

from core.llm import billing
from core.local_accounts import AccountStore


@pytest.fixture
def store(tmp_path):
    s = AccountStore(tmp_path / "accounts.db")
    # AccountStore 构造只记路径，建表要显式 initialize；直接 create_user
    # 会撞上「账号库未初始化」的保护。
    s.initialize()
    # create_user 会对密码做强度校验（8 位以上、不常见），所以这里用
    # 一组长一点的占位密码，测试关心的不是密码本身。
    s.create_user("u1@example.com", "test-password-1")
    s.create_user("admin@example.com", "test-password-2")
    s.set_admin("admin@example.com", True)
    return s


def _user_id(store, email):
    with sqlite3.connect(store.path) as conn:
        row = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
    return row[0]


def _audit_db(path: Path, project_id: str, operation_id: str, usages):
    """造一个只含审计表的项目库，模仿 provider 写进去的样子。"""
    with sqlite3.connect(path) as conn:
        conn.execute(
            """CREATE TABLE sra_call_audit (
            id TEXT PRIMARY KEY, project_id TEXT, operation_id TEXT, group_id TEXT,
            conversation_id TEXT, request_id TEXT, task_id TEXT, parent_id TEXT,
            event TEXT, kind TEXT, name TEXT, started_at TEXT, finished_at TEXT,
            elapsed_ms REAL, outcome TEXT, http_status INTEGER, usage TEXT,
            cost REAL, cost_basis TEXT, reserved_cost REAL, retry_at REAL)"""
        )
        for i, usage in enumerate(usages):
            conn.execute(
                "INSERT INTO sra_call_audit(id,project_id,operation_id,event,kind,name,usage) "
                "VALUES(?,?,?,?,?,?,?)",
                (f"e{i}", project_id, operation_id, "network", "model", "m",
                 json.dumps(usage) if usage is not None else None),
            )


class TestTurnTokens:
    def test_sums_across_calls(self, tmp_path):
        # 一轮对话可能发多次请求（主生成 + 修复 + 重试），必须全部计入
        db = tmp_path / "p.db"
        _audit_db(db, "p1", "chat:c1:r1", [
            {"prompt_tokens": 100, "completion_tokens": 200},
            {"prompt_tokens": 50, "completion_tokens": 80},
        ])
        result = billing.turn_tokens(db, "p1", "chat:c1:r1")
        assert result["prompt_tokens"] == 150
        assert result["completion_tokens"] == 280
        assert result["calls"] == 2
        assert result["measured"] is True

    def test_ignores_other_operations(self, tmp_path):
        db = tmp_path / "p.db"
        _audit_db(db, "p1", "chat:c1:r1", [{"prompt_tokens": 10, "completion_tokens": 20}])
        with sqlite3.connect(db) as conn:
            conn.execute(
                "INSERT INTO sra_call_audit(id,project_id,operation_id,event,kind,name,usage) "
                "VALUES('x','p1','chat:c1:r2','network','model','m',?)",
                (json.dumps({"prompt_tokens": 999, "completion_tokens": 999}),),
            )
        result = billing.turn_tokens(db, "p1", "chat:c1:r1")
        assert result["prompt_tokens"] == 10

    def test_ignores_non_network_events(self, tmp_path):
        # phase / logical 事件没有上游 usage，算进去会重复计数
        db = tmp_path / "p.db"
        _audit_db(db, "p1", "chat:c1:r1", [{"prompt_tokens": 10, "completion_tokens": 20}])
        with sqlite3.connect(db) as conn:
            conn.execute(
                "INSERT INTO sra_call_audit(id,project_id,operation_id,event,kind,name,usage) "
                "VALUES('y','p1','chat:c1:r1','phase','phase','generation',?)",
                (json.dumps({"prompt_tokens": 500, "completion_tokens": 500}),),
            )
        assert billing.turn_tokens(db, "p1", "chat:c1:r1")["prompt_tokens"] == 10

    def test_missing_db_is_unmeasured(self, tmp_path):
        result = billing.turn_tokens(tmp_path / "nope.db", "p1", "op")
        assert result["measured"] is False

    def test_missing_table_is_unmeasured(self, tmp_path):
        db = tmp_path / "empty.db"
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE other(x)")
        assert billing.turn_tokens(db, "p1", "op")["measured"] is False

    def test_malformed_usage_skipped(self, tmp_path):
        # 上游返回的 usage 缺字段时不能中断汇总，也不能当成 0 贡献一次调用
        db = tmp_path / "p.db"
        _audit_db(db, "p1", "op", [{"prompt_tokens": 10, "completion_tokens": 20}, {"foo": 1}])
        result = billing.turn_tokens(db, "p1", "op")
        assert result["calls"] == 1
        assert result["prompt_tokens"] == 10


class TestMeterTurn:
    def _config(self, initial=20000):
        return type("C", (), {"llm": type("L", (), {"initial_credits": initial})()})()

    def test_site_user_is_charged(self, tmp_path, store):
        uid = _user_id(store, "u1@example.com")
        db = tmp_path / "p.db"
        _audit_db(db, "p1", "op", [{"prompt_tokens": 5000, "completion_tokens": 2000}])
        before = store.credits_balance(uid) or 20000

        result = billing.meter_turn(
            store=store, user_id=uid, config=self._config(), db_path=db,
            project_id="p1", operation_id="op", model_id=None,
        )
        assert result["billing_mode"] == "site"
        assert result["credits"] > 0
        assert result["balance"] == before - result["credits"]

    def test_unmeasured_turn_returns_none(self, tmp_path, store):
        uid = _user_id(store, "u1@example.com")
        db = tmp_path / "p.db"
        _audit_db(db, "p1", "op", [])
        assert billing.meter_turn(
            store=store, user_id=uid, config=self._config(), db_path=db,
            project_id="p1", operation_id="op",
        ) is None

    def test_empty_user_returns_none(self, tmp_path, store):
        db = tmp_path / "p.db"
        _audit_db(db, "p1", "op", [{"prompt_tokens": 100, "completion_tokens": 100}])
        assert billing.meter_turn(
            store=store, user_id="", config=self._config(), db_path=db,
            project_id="p1", operation_id="op",
        ) is None

    def test_admin_reports_usage_but_charges_nothing(self, tmp_path, store):
        uid = _user_id(store, "admin@example.com")
        db = tmp_path / "p.db"
        _audit_db(db, "p1", "op", [{"prompt_tokens": 50000, "completion_tokens": 20000}])
        store.ensure_credits(uid, 20000)

        result = billing.meter_turn(
            store=store, user_id=uid, config=self._config(), db_path=db,
            project_id="p1", operation_id="op",
        )
        # 点数不扣，但 token 用量照样报出来——"这次花了多少"对他仍有意义
        assert result["credits"] == 0
        assert result["prompt_tokens"] == 50000
        assert store.credits_balance(uid) == 20000

    def test_own_endpoint_charges_nothing(self, tmp_path, store, monkeypatch):
        monkeypatch.setenv("SRA_SECRET_KEY", "test-secret-for-endpoint")
        from core import user_secrets

        uid = _user_id(store, "u1@example.com")
        store.ensure_credits(uid, 20000)
        store.save_user_endpoint(
            uid, base_url="https://api.x.com/v1", model="gpt-4o",
            # 必须是真能解开的密文：_user_endpoint 解不开会回退，
            # 那样测出来的就不是 own_endpoint 分支了
            sealed=user_secrets.seal("sk-test-key"), protocol="chat",
        )
        db = tmp_path / "p.db"
        _audit_db(db, "p1", "op", [{"prompt_tokens": 50000, "completion_tokens": 20000}])

        result = billing.meter_turn(
            store=store, user_id=uid, config=self._config(), db_path=db,
            project_id="p1", operation_id="op",
        )
        # 用户花的是自己 key 里的钱，本站不该二次收费
        assert result["billing_mode"] == "own_endpoint"
        assert result["credits"] == 0
        assert store.credits_balance(uid) == 20000

    def test_insufficient_balance_does_not_go_negative(self, tmp_path, store):
        uid = _user_id(store, "u1@example.com")
        store.ensure_credits(uid, 1)  # 开户只发 1 点，模拟余额快花光
        db = tmp_path / "p.db"
        # 这一轮的真实用量远超 1 点
        _audit_db(db, "p1", "op", [{"prompt_tokens": 900000, "completion_tokens": 400000}])

        result = billing.meter_turn(
            store=store, user_id=uid, config=self._config(initial=0), db_path=db,
            project_id="p1", operation_id="op",
        )
        # 内容已经生成好了，不能因为扣不动就报错：能扣多少扣多少，扣到 0 为止。
        assert result["credits"] == 1
        assert store.credits_balance(uid) == 0
        # 没付清的部分要如实报出来，前端据此提示充值；
        # 不能静默少收，让用户看到一个比实际便宜的消耗数字。
        assert result["shortfall"] > 0

    def test_balance_covers_cost_writes_full_amount(self, tmp_path, store):
        uid = _user_id(store, "u1@example.com")
        store.ensure_credits(uid, 20000)
        db = tmp_path / "p.db"
        _audit_db(db, "p1", "op", [{"prompt_tokens": 5000, "completion_tokens": 2000}])

        result = billing.meter_turn(
            store=store, user_id=uid, config=self._config(), db_path=db,
            project_id="p1", operation_id="op",
        )
        # 余额充足时应当足额扣，shortfall 为 0
        assert result["shortfall"] == 0
        assert result["credits"] > 0

    def test_meter_writes_one_ledger_row(self, tmp_path, store):
        uid = _user_id(store, "u1@example.com")
        store.ensure_credits(uid, 20000)
        db = tmp_path / "p.db"
        _audit_db(db, "p1", "op", [{"prompt_tokens": 5000, "completion_tokens": 2000}])
        billing.meter_turn(
            store=store, user_id=uid, config=self._config(), db_path=db,
            project_id="p1", operation_id="op",
        )
        rows = [r for r in store.credit_usage(uid, 10) if r["reason"] == "call"]
        assert len(rows) == 1


class TestBuildRegistryPriority:
    def _config(self):
        """用真实的全局配置，而不是手搓一个假的。

        ``LLMRegistry.from_config`` 会读十来个配置项来决定注册哪些 provider，
        手搓的对象每少一个字段就是一个 AttributeError——而这段测试关心的
        根本不是配置结构，是「哪条凭据优先」。用真配置省掉这层维护成本。
        """
        from core.config import get_config

        return get_config()

    def _clear_credentials(self, monkeypatch):
        cfg = self._config()
        for attr in dir(cfg.llm):
            if attr.endswith("_env"):
                monkeypatch.delenv(getattr(cfg.llm, attr) or "", raising=False)

    def test_no_credentials_returns_none(self, store, monkeypatch):
        self._clear_credentials(monkeypatch)
        uid = _user_id(store, "u1@example.com")
        registry, used = billing.build_registry(store, uid, self._config())
        assert (registry, used) == (None, False)

    def test_endpoint_beats_site_key(self, store, monkeypatch):
        # 用户配了端点，站点也配了共享 key：应该走用户的
        monkeypatch.setenv("SRA_SECRET_KEY", "test-secret-for-priority")
        from core import user_secrets

        self._clear_credentials(monkeypatch)
        cfg = self._config()
        monkeypatch.setenv(cfg.llm.openai_api_key_env, "sk-site")
        uid = _user_id(store, "u1@example.com")
        store.save_user_endpoint(
            uid, base_url="https://api.x.com/v1", model="gpt-4o",
            sealed=user_secrets.seal("sk-user-key"), protocol="chat",
        )
        registry, used = billing.build_registry(store, uid, cfg)
        assert used is True
        # 端点的 provider 顶替了同名条目，且记住了模型名供 invoke 取用
        assert registry._user_endpoint_model == "gpt-4o"

    def test_endpoint_provider_replaces_all_routed_names(self, store, monkeypatch):
        # tasks.yaml 里不同任务配的 provider 名不一样，只顶替一个会让
        # 某些任务仍然打到站点 key 上——那是最难排查的一类 bug
        monkeypatch.setenv("SRA_SECRET_KEY", "test-secret-for-priority")
        from core import user_secrets

        self._clear_credentials(monkeypatch)
        uid = _user_id(store, "u1@example.com")
        store.save_user_endpoint(
            uid, base_url="https://api.x.com/v1", model="gpt-4o",
            sealed=user_secrets.seal("sk-user-key"), protocol="chat",
        )
        registry, _ = billing.build_registry(store, uid, self._config())
        endpoint_provider = registry._providers["tokendance"]
        for name in ("deepseek", "openai", "local"):
            # 有的名字可能本来就没注册（没配对应环境变量），注册了就必须是同一个
            assert registry._providers.get(name, endpoint_provider) is endpoint_provider

    def test_no_user_returns_site_registry(self, store, monkeypatch):
        self._clear_credentials(monkeypatch)
        cfg = self._config()
        monkeypatch.setenv(cfg.llm.openai_api_key_env, "sk-site")
        registry, used = billing.build_registry(store, "", cfg)
        # 未登录（本地模式）：没有用户凭据可用，回落到站点 key，不计入自带额度
        assert used is False
        assert registry is not None


class TestChargeCredits:
    """事后按实扣费。

    与 spend_credits 的分界是「余额够不够」：spend_credits 用于扣费前的准入，
    够就扣、不够一分不动；charge_credits 用于已经花出去之后的记账，
    能收多少收多少。这两条语义混用会直接导致漏收或多收。
    """

    def test_full_charge(self, store):
        uid = _user_id(store, "u1@example.com")
        store.ensure_credits(uid, 100)
        result = store.charge_credits(uid, 30, model="m", tokens=500)
        assert result == {"charged": 30, "balance": 70, "shortfall": 0}

    def test_partial_charge_when_balance_short(self, store):
        uid = _user_id(store, "u1@example.com")
        store.ensure_credits(uid, 20)
        result = store.charge_credits(uid, 50, model="m")
        assert result["charged"] == 20
        assert result["balance"] == 0
        assert result["shortfall"] == 30

    def test_zero_cost_writes_nothing(self, store):
        uid = _user_id(store, "u1@example.com")
        store.ensure_credits(uid, 100)
        result = store.charge_credits(uid, 0)
        assert result == {"charged": 0, "balance": 100, "shortfall": 0}
        assert [r for r in store.credit_usage(uid, 10) if r["reason"] == "call"] == []

    def test_writes_exactly_one_ledger_row(self, store):
        uid = _user_id(store, "u1@example.com")
        store.ensure_credits(uid, 100)
        store.charge_credits(uid, 15, model="deepseek", tokens=800)
        rows = [r for r in store.credit_usage(uid, 10) if r["reason"] == "call"]
        assert len(rows) == 1
        assert rows[0]["delta"] == -15
        assert rows[0]["tokens"] == 800

    def test_negative_amount_treated_as_zero(self, store):
        uid = _user_id(store, "u1@example.com")
        store.ensure_credits(uid, 100)
        assert store.charge_credits(uid, -5)["charged"] == 0

    def test_missing_user_row_does_not_crash(self, store):
        # 没有 credits 行的用户（没 ensure 过）：按 0 余额处理，不该抛异常
        uid = _user_id(store, "u1@example.com")
        result = store.charge_credits(uid, 10)
        assert result["charged"] == 0
        assert result["shortfall"] == 10


class TestEndpointAccountStore:
    def test_roundtrip(self, store):
        uid = _user_id(store, "u1@example.com")
        store.save_user_endpoint(
            uid, base_url="https://api.x.com/v1", model="gpt-4o",
            sealed="cipher", label="我的接口", tools=True, reasoning=True,
            protocol="chat",
        )
        record = store.user_endpoint(uid)
        assert record["base_url"] == "https://api.x.com/v1"
        assert record["model"] == "gpt-4o"
        assert record["label"] == "我的接口"
        assert bool(record["tools"]) and bool(record["reasoning"])
        assert not bool(record["vision"])

    def test_upsert_replaces_previous(self, store):
        uid = _user_id(store, "u1@example.com")
        store.save_user_endpoint(uid, base_url="https://a/v1", model="m1", sealed="s1")
        store.save_user_endpoint(uid, base_url="https://b/v1", model="m2", sealed="s2")
        record = store.user_endpoint(uid)
        # user_endpoints 以 user_id 为主键：一个人只留一套配置，
        # 换接口等于覆盖，不是并存
        assert record["base_url"] == "https://b/v1"
        assert record["model"] == "m2"

    def test_delete_returns_none_afterwards(self, store):
        uid = _user_id(store, "u1@example.com")
        store.save_user_endpoint(uid, base_url="https://a/v1", model="m", sealed="s")
        store.delete_user_endpoint(uid)
        assert store.user_endpoint(uid) is None

    def test_missing_user_returns_none(self, store):
        uid = _user_id(store, "u1@example.com")
        assert store.user_endpoint(uid) is None
