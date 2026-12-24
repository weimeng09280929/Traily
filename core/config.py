"""全局配置与路径管理。

设计原则：
- 所有路径通过 ProjectPaths 统一管理，避免散落的硬编码路径
- 配置可被环境变量覆盖，便于不同机器部署
- LLM/向量库等外部依赖配置走 YAML，代码层不绑定具体实现
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


# 项目根目录（core/config.py 的上两级）
PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class ProjectPaths:
    """项目内统一路径管理。所有路径均为绝对路径。"""

    root: Path
    core: Path
    stages: Path
    projects: Path  # 具体科研项目数据存放处（git忽略）
    tests: Path

    @staticmethod
    def from_root(root: Path | str) -> "ProjectPaths":
        root = Path(root).resolve()
        return ProjectPaths(
            root=root,
            core=root / "core",
            stages=root / "stages",
            projects=root / "projects",
            tests=root / "tests",
        )

    @staticmethod
    def default() -> "ProjectPaths":
        return ProjectPaths.from_root(PROJECT_ROOT)

    def project_dir(self, project_id: str) -> Path:
        """单个科研项目的数据目录。"""
        return self.projects / project_id

    def project_db(self, project_id: str) -> Path:
        """单个项目的 SQLite 知识库路径。"""
        return self.project_dir(project_id) / "knowledge.db"

    def project_vector_store(self, project_id: str) -> Path:
        """单个项目的向量库目录。"""
        return self.project_dir(project_id) / "vectors"

    def project_snapshots(self, project_id: str) -> Path:
        """单个项目的快照目录。"""
        return self.project_dir(project_id) / "snapshots"

    def project_artifacts(self, project_id: str) -> Path:
        """单个项目的产出物目录。"""
        return self.project_dir(project_id) / "artifacts"


@dataclass
class LLMConfig:
    """LLM 适配层配置。具体 provider 凭据从环境变量读取。

    MiniMax / MiMo / DeepSeek / SiliconFlow 均兼容 OpenAI 协议，复用 OpenAIProvider，
    通过不同的 base_url + api_key 区分。
    """

    tasks_config_path: Path  # tasks.yaml 路径
    openai_api_key_env: str = "OPENAI_API_KEY"
    anthropic_api_key_env: str = "ANTHROPIC_API_KEY"
    local_model_base_url_env: str = "LOCAL_LLM_BASE_URL"  # 兼容 OpenAI 协议的本地服务

    # MiniMax Token Plan（兼容 OpenAI 协议）
    minimax_api_key_env: str = "MINIMAX_API_KEY"
    minimax_base_url_env: str = "MINIMAX_BASE_URL"
    minimax_base_url_default: str = "https://api.minimaxi.com/v1"

    # 小米 MiMo（兼容 OpenAI 协议）
    mimo_api_key_env: str = "MIMO_API_KEY"
    mimo_base_url_env: str = "MIMO_BASE_URL"
    mimo_base_url_default: str = "https://api.mimo.xiaomi.com/v1"

    # DeepSeek（兼容 OpenAI 协议）
    deepseek_api_key_env: str = "DEEPSEEK_API_KEY"
    deepseek_base_url_env: str = "DEEPSEEK_BASE_URL"
    deepseek_base_url_default: str = "https://api.deepseek.com/v1"

    # 讯飞 Spark-X2-Flash（OpenAI 兼容 HTTP 接口）
    spark_api_key_env: str = "SPARK_API_KEY"
    spark_base_url_env: str = "SPARK_BASE_URL"
    spark_base_url_default: str = "https://spark-api-open.xf-yun.com/agent/v1/"

    # 硅基流动 SiliconFlow（OpenAI 兼容接口）
    siliconflow_api_key_env: str = "SILICONFLOW_API_KEY"
    siliconflow_base_url_env: str = "SILICONFLOW_BASE_URL"
    siliconflow_base_url_default: str = "https://api.siliconflow.cn/v1"

    # TokenDance 聚合网关（OpenAI 兼容接口）
    # 站点共享一把服务端 key，用户消耗的是「科研点」；用户也可以自带 key
    # （服务端加密保存），自带 key 优先于共享 key，费用从用户自己账户扣。
    tokendance_api_key_env: str = "TOKENDANCE_API_KEY"
    tokendance_base_url_env: str = "TOKENDANCE_BASE_URL"
    tokendance_base_url_default: str = "https://tokendance.space/gateway/v1"
    # 开放平台 API（余额 / 密钥限额 / 用量对账 / 充值会话），与网关同一把 key
    tokendance_portal_base: str = "https://tokendance.space/portal/api/v1"
    # OAuth 式授权页：用户在那边确认后回调带回 code，用它换一把新 key
    tokendance_auth_url: str = "https://tokendance.space/auth"
    # 应用归因地址，随 X-App-URL 发给网关，用于后台区分流量来源。
    # 留空就不发这个头。
    tokendance_app_url_env: str = "TOKENDANCE_APP_URL"
    # 主模型全线失败时是否让网关自动切备选模型。
    # 默认开启：多一层兜底，用户少看到一次"服务不可用"。
    tokendance_fallbacks: bool = True
    # 供应商路由：控制网关在多个上游供应商之间怎么选。
    # 逗号分隔的供应商 slug。order 只影响优先级（找不到就往后找），
    # only 是白名单（不在里面的一个都不用），ignore 是黑名单。
    # 三者都留空就交给网关默认策略——本地开发不需要动它们，
    # 只有定位「某家供应商超时拖慢整条链路」时才需要收紧。
    tokendance_provider_order: str = ""
    tokendance_provider_only: str = ""
    tokendance_provider_ignore: str = ""
    # 用户注册时发放的初始科研点。
    #
    # 定 20000（≈2 元）的依据是实测：走到「方案构建」（发现 → 调研 → 构思 →
    # 设计，约 94 次模型调用、111 次预检）实际消耗 10984 点，最低门槛 11028 点。
    # 留出接近一倍余量是必要的——调研阶段单独就要 6204 点（占 56%），一旦
    # 结果不满意要重跑，额度只有 11000 的话第二次连调研都跑不起来。
    # 20000 点走完还剩 9016 点，够完整重跑一次调研。
    #
    # 改这个数只影响此后的新注册用户：ensure_credits 是幂等的，
    # 已有用户余额不重算，历史账本也不会被重新解释。
    initial_credits: int = 20000

    # 管理员邮箱（逗号分隔）。云端模式下本地账号库是空的，管理员标识只能靠
    # 登录时按邮箱自动授予——否则线上第一个管理员永远没处点出来。
    # 本地 accounts 模式也可以用，作用等价于跑一次 set_admin。
    admin_emails: str = ""

    default_timeout_seconds: int = 120
    max_retries: int = 3


@dataclass
class VectorStoreConfig:
    """向量库配置（ChromaDB 起步）。"""

    collection_prefix: str = "paper_chunks_"  # 每个项目独立 collection
    # 与 config/tasks.yaml 的 embedding.dim 保持一致。
    # 现在是 qwen3.7-text-embedding 的 1024 维（旧值是 OpenAI
    # text-embedding-3-small 的 1536）。改这里必须同时重建向量索引：
    # 维度变了，旧向量在 Chroma 里既查不了也补不进同一个 collection。
    # 注意：向量检索（Retriever / ChromaVectorStore）目前只有测试在用，
    # 生产检索走 paper_reading 的词法打分，这个值是给它接线那天准备的。
    embedding_dim: int = 1024
    distance_metric: str = "cosine"


@dataclass
class GlobalConfig:
    """全局配置聚合。"""

    paths: ProjectPaths = field(default_factory=ProjectPaths.default)
    llm: LLMConfig = field(
        default_factory=lambda: LLMConfig(
            tasks_config_path=PROJECT_ROOT / "config" / "tasks.yaml"
        )
    )
    vector_store: VectorStoreConfig = field(default_factory=VectorStoreConfig)
    # dry_run=True 时不执行真实 LLM 调用，全部用占位数据返回（默认 True）
    # 用户配置好 .env 且确认调用后，设为 False 或设环境变量 SRA_DRY_RUN=false
    dry_run: bool = True

    @classmethod
    def load(cls) -> "GlobalConfig":
        """从环境变量加载配置。"""
        cfg = cls()
        if os.environ.get("SRA_DATA_ROOT"):
            cfg.paths = ProjectPaths.from_root(os.environ["SRA_DATA_ROOT"])
        if os.environ.get("SRA_PROJECTS_DIR"):
            cfg.paths = ProjectPaths(
                root=cfg.paths.root, core=cfg.paths.core, stages=cfg.paths.stages,
                projects=Path(os.environ["SRA_PROJECTS_DIR"]).resolve(), tests=cfg.paths.tests,
            )
        # 允许通过环境变量覆盖 tasks 配置路径
        env_tasks_path = os.environ.get("SRA_TASKS_CONFIG_PATH")
        if env_tasks_path:
            cfg.llm.tasks_config_path = Path(env_tasks_path)
        # dry_run 开关：默认 true，设 SRA_DRY_RUN=false 关闭
        env_dry_run = os.environ.get("SRA_DRY_RUN", "true").strip().lower()
        cfg.dry_run = env_dry_run not in ("false", "0", "no", "off")
        # 管理员邮箱引导：云端部署时账号库是空的，只能靠这个把站点所有者标成管理员
        env_admin_emails = os.environ.get("SRA_ADMIN_EMAILS")
        if env_admin_emails:
            cfg.llm.admin_emails = env_admin_emails.strip()
        return cfg


# 默认全局配置实例（懒加载）
_default_config: Optional[GlobalConfig] = None


def get_config() -> GlobalConfig:
    """获取默认全局配置（懒加载单例）。"""
    global _default_config
    if _default_config is None:
        _default_config = GlobalConfig.load()
    return _default_config
