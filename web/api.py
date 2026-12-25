"""Traily 研迹 Web API。

启动方式：
    python -m web.api
    # 或：uvicorn web.api:app --host 0.0.0.0 --port 8000

提供 REST 接口供前端单页应用调用。研究身份、材料与执行上下文持久化；
运行中的线程和人工等待桥仍属于单个服务进程，不支持多 worker 共享任务。
Pipeline 在独立线程中异步执行，人工节点通过 HumanCallbackBridge 桥接到 REST 接口。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import threading
import uuid
import contextvars
import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from fastapi.responses import JSONResponse
from typing import Any, Callable, Optional

# 确保项目根在 sys.path（python -m web.api 已保证，但直接运行脚本时需补充）
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

# 启动前加载 .env
from runtime.cli import _load_env  # noqa: E402

_load_env()

# 本地回环永远直连：把回环地址并入进程级 NO_PROXY（保留既有条目，
# 不清空、不全局禁用代理）。避免本机模型网关 / 本服务自调用被代理劫持。
from core.tools.http import ensure_loopback_direct  # noqa: E402

ensure_loopback_direct()


def _set_global_seed() -> None:
    """设置全局随机种子，保证搜索类节点（MCTS 等）结果可复现。

    复现要求：随机种子与复现说明。
    默认 seed=42，可用环境变量 SRA_SEED 覆盖。
    注意：LLM 输出本身有随机性，本种子保证算法内随机操作（节点扩展、
    tie-breaking、采样扰动等）在相同 LLM 输入下可复现。
    """
    import random

    seed = int(os.environ.get("SRA_SEED", "42"))
    random.seed(seed)
    try:
        import numpy as np

        np.random.seed(seed)
    except ImportError:  # numpy 非必需
        pass
    print(f"[SRA] 全局随机种子已设置: {seed}（可用 SRA_SEED 覆盖）", file=sys.stderr)


_set_global_seed()


def _guard_single_instance() -> None:
    """启动时检测端口冲突，防止多 uvicorn 实例分裂内存状态。

    多实例会导致 _PROJECTS / _BRIDGE（进程内存单例）互相不可见：
    人工节点提交失败、项目进度丢失。本函数在模块 import 时探测端口。

    兼容性：
    - python -m web.api：import 时端口尚未被自己绑定，能准确识别旧实例。
    - uvicorn web.api:app / --reload：worker 子进程 import 本模块时端口尚未被自己
      绑定，不会误判；若检测到旧实例则报错退出（reload supervisor 会反复重启，
      必须先清理旧实例）。
    - 测试/嵌入式场景：设 SRA_WEB_SKIP_GUARD=1 跳过。
    """
    if os.environ.get("SRA_WEB_SKIP_GUARD", "").lower() in ("1", "true", "yes"):
        return
    # 托管平台（sites/Render/Fly 等）由平台自己保证单实例，且重启时旧进程
    # 可能还在优雅退出，这时端口探测只会把新实例判成"重复启动"直接退出，
    # 表现就是"服务没有在指定端口上响应"。因此云端部署显式关掉本检查。
    if os.environ.get("SRA_CLOUD_HOSTED", "").lower() in ("1", "true", "yes"):
        return
    import socket

    port = int(os.environ.get("SRA_WEB_PORT") or os.environ.get("PORT") or "8001")
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("0.0.0.0", port))
    except OSError:
        print(
            f"[FATAL] 端口 {port} 已被占用，检测到另一个 uvicorn 实例在运行。\n"
            "多实例会导致项目状态互相不可见（人工节点提交失败、进度丢失）。\n"
            "请先停止旧实例再启动：\n"
            f"  netstat -ano | findstr :{port}\n"
            "  taskkill /PID <pid> /F",
            file=sys.stderr,
        )
        sys.exit(1)
    finally:
        probe.close()


_guard_single_instance()

from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import FileResponse  # noqa: E402
from fastapi import FastAPI, HTTPException, UploadFile, File, Form  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.middleware.gzip import GZipMiddleware  # noqa: E402
from fastapi.responses import FileResponse, Response  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel  # noqa: E402
from pydantic import Field, ValidationError  # noqa: E402
from core.experiment_results import SubmittedResult  # noqa: E402
from core.project_archive import archive_project_directories  # noqa: E402
from core.project_catalog import project_metadata, project_rows, project_page, recent_conversations, has_active_chat  # noqa: E402
from typing import Annotated
from fastapi import Query
from fastapi import Request
from pydantic import Field as AuthField
from core.local_accounts import AccountStore, LoginThrottled, SESSION_SECONDS, MIN_PASSWORD_LENGTH, MAX_PASSWORD_LENGTH, normalize_email, validate_password
from core import cloud_auth
from core import cloud_sync
from core.resource_limits import RESOURCES, ACTOR, CapacityError, heavy_operation
import hmac
import secrets

from core.config import get_config  # noqa: E402
from core.product_boundary import inspect_boundary, public_boundary, historical_stage, NOTICE  # noqa: E402
from core.document_math import MATH_DOCUMENT_GUIDE, split_table_row  # noqa: E402
from core.research_scope import normalize_public_domain, is_public_domain  # noqa: E402
from core.knowledge import KnowledgeStore, ExperimentStatus  # noqa: E402
from core.llm.base import strip_think_tags  # noqa: E402
from core.llm import LLMRegistry  # noqa: E402
from core.orchestration.node import HumanRequest, HumanResponse  # noqa: E402
from core.state.lifecycle import LifecycleStage, StageStatus  # noqa: E402
from core.state.session import ProjectSession  # noqa: E402
from core.tools.journal_quality import enrich_paper_quality, build_pdf_url  # noqa: E402
from core.tools.doi_resolve import find_open_access_pdf, resolve_doi_by_title  # noqa: E402


# PDF 解析结果内存缓存（key = doi 或 title 前 120 字符 → pdf_url）
# 避免 list_papers 每刷新一次页面就重复发起 Crossref/Unpaywall 网络请求
_pdf_resolve_cache: dict[str, str] = {}
_pdf_resolve_lock = threading.Lock()
from core.tools.doi_resolve import find_open_access_pdf, resolve_doi_by_title  # noqa: E402
from runtime.pipeline import Pipeline, PipelineResult  # noqa: E402
from stages.common import RESEARCH_SEARCH_PREFS  # noqa: E402


# ===== 请求/响应模型 =====


class CreateProjectRequest(BaseModel):
    topic: str
    # 首版只开放计算机范围；空值兼容旧客户端，归入 computer_science。
    domain: str = ""


class TopicDiscoveryRequest(BaseModel):
    """方向推荐请求。"""
    interest: str
    domain: str = ""
class RunProjectRequest(BaseModel):
    force_writing: bool = False


class NoteRequest(BaseModel):
    text: str


class BatchDeleteProjectsRequest(BaseModel):
    model_config = {"extra": "forbid"}
    project_ids: list[str] = Field(min_length=1, max_length=200)


class HumanResponseRequest(BaseModel):
    action: str = "continue"  # continue / abort / rollback
    text: Optional[str] = None
    selected_option: Optional[str] = None
    expected_node_id: Optional[str] = None
    # 检索偏好（可选）：年份区间 + 期刊关键词，在确认检索方向节点提交
    search_prefs: Optional[dict] = None


# ===== 人工节点桥接 =====


class HumanCallbackBridge:
    """跨线程的人工节点桥接。

    Pipeline 在工作线程中执行，遇到 HumanNode 时调用 callback 阻塞等待；
    主线程的 REST 接口接收用户响应后唤醒 callback，让 Pipeline 继续。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # project_id -> 等待中的人工请求描述（dict 形式，便于序列化）
        self._pending: dict[str, dict[str, Any]] = {}
        # project_id -> threading.Event，用于阻塞 callback
        self._events: dict[str, threading.Event] = {}
        # project_id -> HumanResponse，由 REST 接口注入
        self._responses: dict[str, HumanResponse] = {}

    def make_callback(
        self,
        project_id: str,
        on_pending: Optional[Callable[[], None]] = None,
        on_resume: Optional[Callable[[], None]] = None,
    ):
        def _cb(req: HumanRequest) -> HumanResponse:
            event = threading.Event()
            payload = {
                "prompt": req.prompt,
                "options": list(req.options) if req.options else [],
                "allow_free_text": req.allow_free_text,
                "context": dict(req.context) if req.context else {},
                "appeared_at": datetime.now().isoformat(),
            }
            with self._lock:
                self._pending[project_id] = payload
                self._events[project_id] = event
            # 通知外部（工作线程）项目进入人工等待状态
            if on_pending is not None:
                on_pending()
            # 仅用户明确提交才结束等待；长时间阅读/离开页面不等于中止。
            event.wait()
            if on_resume is not None:
                on_resume()
            with self._lock:
                resp = self._responses.pop(project_id, None)
                self._pending.pop(project_id, None)
                self._events.pop(project_id, None)
            if resp is None:
                return HumanResponse(action="abort")
            return resp

        return _cb

    def submit(self, project_id: str, response: HumanResponse) -> bool:
        """注入响应并唤醒 callback。返回是否成功（存在等待中的请求）。"""
        with self._lock:
            event = self._events.get(project_id)
            if event is None:
                return False
            self._responses[project_id] = response
        event.set()
        return True

    def get_pending(self, project_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            req = self._pending.get(project_id)
            return dict(req) if req else None

    def clear(self, project_id: str) -> None:
        with self._lock:
            self._pending.pop(project_id, None)
            self._responses.pop(project_id, None)
            event = self._events.pop(project_id, None)
        if event is not None:
            event.set()


# ===== 项目状态 =====


@dataclass
class ProjectState:
    project_id: str
    topic: str
    created_at: str
    # 研究领域（领域自适应）：决定各阶段 prompt 中「抽取什么对象 /
    # 关注什么指标 / 记录什么方法」的语义，材料只是可选值之一
    domain: str = ""
    display_name: str = ""  # Presentation only; never replaces the research topic.
    status: str = "created"  # created / running / pending_human / completed / failed / aborted
    summary: str = ""
    last_result: Optional[PipelineResult] = None
    error: Optional[str] = None
    thread: Optional[threading.Thread] = None
    node_history: list[dict] = field(default_factory=list)
    # 当前正在执行的节点 + 下一步候选（长任务实时进度提示）
    current_node: Optional[dict] = None
    next_nodes: list[str] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)
    recommendation: str = ""
    # 方法改进建议（实验成败评估 advice，逐条可执行；experiment_failed 后展示）
    advice: list[dict] = field(default_factory=list)
    # 关系发现子流程产出（从 discovery 子图 context 收集，可选）
    discovery: dict = field(default_factory=dict)
    # 方向推荐产出（从 topic_discovery 子图收集）
    topic_discovery: dict = field(default_factory=dict)
    # 当前运行模式：pipeline / discovery / topic_discovery
    run_mode: str = ""
    # 用户检索偏好（论文抓取范围）：{year_min, year_max, venue_hint}
    search_prefs: dict = field(default_factory=dict)


# ===== 全局状态 =====

logger = logging.getLogger("sra.api")
_CONFIG = get_config()
_AUTH_MODE = os.environ.get("SRA_AUTH_MODE", "accounts").strip().lower()
if _AUTH_MODE not in {"local", "accounts", "public", "cloud"}:
    raise RuntimeError("SRA_AUTH_MODE 必须为 local、accounts、public 或 cloud")
# public：公网免登录单工作区。所有访客共享同一身份与同一批项目，用于公开演示。
# cloud：公网上线模式。身份由 WorkBuddy 云服务用邮箱验证码确认，
#        本机账号库只保存会话与项目归属，不保存密码。
_PUBLIC_USER = "public"
_ACCOUNT_STORE = AccountStore(Path(os.environ.get("SRA_ACCOUNTS_DB") or (_CONFIG.paths.projects / ".local-accounts.db")))
if _AUTH_MODE == "accounts" and not _ACCOUNT_STORE.path.is_file():
    raise RuntimeError("账号模式的账号库尚未初始化；请先运行管理命令")
if _AUTH_MODE == "cloud" and not _ACCOUNT_STORE.path.is_file():
    # 只存放会话与项目归属，没有任何密码材料，因此可以自动初始化。
    _ACCOUNT_STORE.initialize()
if _AUTH_MODE in {"accounts", "cloud"}:
    _ACCOUNT_STORE.check_schema()
_CURRENT_USER: contextvars.ContextVar[str | None] = contextvars.ContextVar("sra_user", default=None)


def _needs_login() -> bool:
    """本地会话是否必须存在。cloud 与 accounts 都要，public/local 不要。"""
    return _AUTH_MODE in {"accounts", "cloud"}


def _active_user() -> str:
    user = _CURRENT_USER.get()
    if _needs_login() and user is None:
        raise HTTPException(401, "请重新登录")
    if _AUTH_MODE == "public":
        return user or _PUBLIC_USER
    return user or ""


def _check_owner(project_id: str) -> None:
    if _needs_login():
        directory = _CONFIG.paths.project_dir(project_id)
        if (directory.is_symlink() or directory.resolve().parent != _CONFIG.paths.projects.resolve()
                or not _CONFIG.paths.project_db(project_id).resolve().is_relative_to(directory.resolve())
                or not _ACCOUNT_STORE.owns(project_id, _active_user())):
            raise HTTPException(404, "项目不存在")
    elif _AUTH_MODE == "public":
        # 免登录公开模式仍拒绝符号链接与越界路径，避免借项目编号读到目录外文件。
        directory = _CONFIG.paths.project_dir(project_id)
        if (directory.is_symlink()
                or directory.resolve().parent != _CONFIG.paths.projects.resolve()
                or not _CONFIG.paths.project_db(project_id).resolve().is_relative_to(directory.resolve())):
            raise HTTPException(404, "项目不存在")
_PROJECTS: dict[str, ProjectState] = {}
_BRIDGE = HumanCallbackBridge()
_LOCK = threading.RLock()  # Move confirmation and project archive share this short guard.


def _recover_project_topic(pid: str) -> str:
    """服务重启后从磁盘恢复项目主题。

    优先级：
    1. KV `research.topic`（pipeline start/resume 时持久化，最准确）
    2. 调研报告 cross_validation_report 里的子问题（subquery 字段，带语义）
    3. 兜底空字符串（前端提示重新确认主题）
    """
    try:
        store = KnowledgeStore(_CONFIG.paths.project_db(pid),read_only=True)
        saved = store.get_kv("pipeline.context.v1", {}) or {}
        selected = (saved.get("data", {}) or {}).get("topic_discovery.selected_topic")
        if selected:
            return str(selected)
        topic = store.get_kv("research.topic", "")
        if topic:
            return str(topic)
        # 兜底：从交叉验证报告提取信息最丰富的子问题（去掉疑问后缀，保留主干）
        report = store.get_kv("cross_validation_report", {}) or {}
        for key in ("gaps", "consensus", "conflicts"):
            items = report.get(key) or []
            for it in items:
                sq = (it or {}).get("subquery") if isinstance(it, dict) else None
                if sq and str(sq).strip():
                    # 子问题语义最接近主题，直接作为恢复主题（保留完整可读）
                    return str(sq).strip()[:60]
    except Exception:  # noqa: BLE001
        pass
    return ""


def _scan_existing_projects() -> None:
    """启动时从磁盘扫描已存在项目并恢复内存状态。

    项目数据（knowledge.db / snapshots）持久化在 projects/ 目录，
    但 ProjectState 是进程内存单例，服务重启即丢失。此函数让重启后
    旧项目仍可通过 Web 访问（论文/知识三元组/证据等数据按 project_id 读取）。
    topic 不持久化（ProjectSession 快照不含），恢复项目显示 topic 为空，
    重新运行前需在 UI 确认主题。
    """
    projects_dir = _CONFIG.paths.projects
    if not projects_dir.exists():
        return
    for pdir in sorted(projects_dir.iterdir()):
        if not pdir.is_dir() or pdir.is_symlink() or pdir.name in _PROJECTS:
            continue
        if not (pdir / "knowledge.db").exists():
            continue
        pid = pdir.name
        # Read persisted times, never make a historical project "new" on scan.
        catalog_entry = project_metadata(pdir / "knowledge.db", pid)
        created_at = catalog_entry["created_at"] or ""
        if catalog_entry["data_status"] != "available":
            _PROJECTS[pid] = ProjectState(project_id=pid, topic="", created_at=created_at,
                status="unavailable", summary="项目数据库不可读取，原目录保留；未自动修复或建立替代库。")
            continue
        # 从 session 快照推断运行状态
        status, summary = "created", ""
        try:
            boundary=inspect_boundary(_CONFIG.paths,pid)
            cur = historical_stage(boundary)
            done = [s for s in LifecycleStage.ordered()
                    if boundary["stage_statuses"].get(s.value) in ("done","blocked")]
            if all(boundary["stage_statuses"].get(s.value) == "done" for s in LifecycleStage.ordered()):
                status = "completed"
                summary = "服务重启后恢复：全流程已完成"
            elif done or cur != LifecycleStage.RESEARCH.value:
                status = "stopped"
                summary = f"服务曾重启，运行已中断；数据已保留（最近阶段: {cur}），可继续运行"
            else:
                summary = "服务重启后自动恢复（数据可查看，重新运行需确认主题）"
        except Exception:
            status, summary = "created", "服务重启后自动恢复"
        try:
            store = KnowledgeStore(_CONFIG.paths.project_db(pid),read_only=True)
            saved_run = store.get_kv("pipeline.context.v1", {}) or {}
            domain = store.get_kv("project.domain", "") or ""
        except Exception:
            logger.warning("项目 %s 的知识库无法读取，跳过恢复", pid)
            continue
        if not isinstance(saved_run, dict):
            saved_run = {}
        saved_history = saved_run.get("history", []) or []
        if saved_history and status == "created":
            status = "stopped"
            summary = "已有执行材料和节点历史已恢复，可从上次位置继续"
        if saved_history and saved_history[-1].get("status") == "failed" and status != "completed":
            status = "failed"
            summary = saved_history[-1].get("summary", "上次节点执行失败，可从失败处恢复")
        if status != "completed" and (saved_run.get("data", {}).get("experiment.outcome") or {}).get("recommendation") == "wait_for_user_results":
            status = "experiment_pending"
            summary = "历史实验任务与方法已恢复，仅供查看与导出；当前产品不继续实验或写作。"
        try:
            persisted_discovery = KnowledgeStore(_CONFIG.paths.project_db(pid),read_only=True).get_kv(
                "web.topic_discovery", {}
            ) or {}
        except Exception:
            persisted_discovery = {}
        if persisted_discovery and status == "created":
            status = "stopped"
            summary = "服务曾重启，方向推荐已保留；可查看推荐并继续项目"
        _PROJECTS[pid] = ProjectState(
            project_id=pid,
            topic=persisted_discovery.get("selected_topic") or _recover_project_topic(pid),
            created_at=created_at,
            status=status,
            summary=summary,
            topic_discovery=persisted_discovery,
            domain=domain,
            display_name=store.get_kv("project.display_name", "") or "",
            node_history=saved_history,
            run_mode="pipeline" if (saved_run.get("data", {}) or {}).get("topic_discovery.selected_topic") else (
                "topic_discovery" if saved_run.get("current_stage") == "topic_discovery"
                else store.get_kv("web.run_mode", "pipeline")),
            search_prefs=store.get_kv("web.search_prefs") or None,
        )


if os.environ.get("SRA_WEB_SKIP_PROJECT_SCAN") != "1":
    _scan_existing_projects()


# ===== Pipeline 工作线程 =====


def _set_state_status(state: ProjectState, status: str) -> None:
    """线程安全更新项目状态。"""
    with _LOCK:
        state.status = status
        if status == "pending_human":
            state.summary = "等待你的审核与确认，已有产出已保留"
        elif status == "running":
            state.summary = "后台任务运行中，浏览其他页面不会取消任务"


def _make_progress_callback(
    state: ProjectState,
) -> tuple[Callable[[list[dict]], None], Callable[[str, list[str]], None]]:
    """构造节点级实时进度回调对（完成回调 + 开始回调）。

    完成回调：每完成一个节点就把最新节点历史写入 state.node_history。
    开始回调：每开始一个节点就把当前节点 ID 与下一步候选写入 state。

    这是解决“页面长时间无反应”的关键：research 阶段真实运行需 15-25 分钟，
    若只在 pipeline 结束后才写 node_history，前端会一直空白。此回调让
    /status 轮询能实时看到节点进度，并展示「正在执行 / 下一步」避免干等。

    注意：只写 node_history / current_node，不改 state.status。status 由
    线程函数与 on_pending/on_resume（pending_human ↔ running）统一管理，
    避免回调在人工等待期间误覆盖状态。
    """
    def _on_progress(history: list[dict]) -> None:
        with _LOCK:
            state.node_history = history

    def _on_node_started(node_id: str, next_nodes: list[str]) -> None:
        with _LOCK:
            state.current_node = {
                "node_id": node_id,
                "next_nodes": next_nodes,
                "started_at": datetime.utcnow().isoformat(),
            }
            state.next_nodes = list(next_nodes)

    return _on_progress, _on_node_started


# ===== Pipeline 工作线程 =====


def _run_pipeline_thread(project_id: str, topic: str, resume: bool, force_writing: bool = False) -> None:
    """工作线程函数：执行 Pipeline 并更新项目状态。"""
    state = _PROJECTS.get(project_id)
    if state is None:
        return
    boundary = inspect_boundary(_CONFIG.paths,project_id,pending=_BRIDGE.get_pending(project_id),observed_status=state.status,observed_history=state.node_history)
    if boundary["restricted"] or boundary["reason"] == "design_generated":
        return  # Never repair or restart an out-of-scope historical checkpoint.
    try:
        _set_state_status(state, "running")
        pipeline = Pipeline(config=_CONFIG)
        # dry_run 模式下也使用桥接回调，让用户能介入；非 dry_run 同样使用桥接
        # 人工等待期间将 status 置为 pending_human，前端可明确感知
        _progress_cbs = _make_progress_callback(state)
        state.run_mode = "pipeline"
        KnowledgeStore(_CONFIG.paths.project_db(project_id)).save_kv("web.run_mode", "pipeline")
        human_cb = _BRIDGE.make_callback(
            project_id,
            on_pending=lambda: _set_state_status(state, "pending_human"),
            on_resume=lambda: _set_state_status(state, "running"),
        )
        result: PipelineResult = pipeline.run_pipeline(
            project_id=project_id,
            topic=topic,
            human_callback=human_cb,
            resume=resume,
            on_progress=_progress_cbs[0],
            on_node_started=_progress_cbs[1],
            force_writing=force_writing,
            initial_ctx={RESEARCH_SEARCH_PREFS: state.search_prefs} if state.search_prefs else None,
            domain=state.domain,
        )
        state.last_result = result
        state.status = result.status
        state.summary = result.summary
        state.recommendation = result.recommendation
        # 方法改进建议：从实验成败评估 outcome.advice 透传给前端展示
        state.advice = (result.experiment_outcome or {}).get("advice", []) or []
        state.node_history = result.node_history or []
        state.current_node = None
        state.next_nodes = []
    except Exception as e:  # noqa: BLE001
        state.status = "failed"
        state.error = f"{type(e).__name__}: {e}"
        state.summary = f"Pipeline 执行异常: {e}"



def _run_topic_discovery_thread(project_id: str, interest: str, resume: bool) -> None:
    """工作线程函数：执行方向推荐并更新项目状态。"""
    state = _PROJECTS.get(project_id)
    if state is None:
        return
    boundary = inspect_boundary(_CONFIG.paths,project_id,pending=_BRIDGE.get_pending(project_id),observed_status=state.status,observed_history=state.node_history)
    if boundary["restricted"] or boundary["reason"] == "design_generated":
        return
    try:
        _set_state_status(state, "running")
        state.run_mode = "topic_discovery"
        KnowledgeStore(_CONFIG.paths.project_db(project_id)).save_kv("web.run_mode", "topic_discovery")
        pipeline = Pipeline(config=_CONFIG)
        human_cb = _BRIDGE.make_callback(
            project_id,
            on_pending=lambda: _set_state_status(state, "pending_human"),
            on_resume=lambda: _set_state_status(state, "running"),
        )
        def _publish_recommendations(recs: list[dict]) -> None:
            """推荐就绪时提前写入 state，供 pending_human 状态下前端展示卡片。"""
            with _LOCK:
                state.topic_discovery = {
                    **state.topic_discovery,
                    "recommendations": recs,
                    "interest": interest,
                }
            KnowledgeStore(_CONFIG.paths.project_db(project_id)).save_kv(
                "web.topic_discovery", state.topic_discovery
            )

        _progress_cbs = _make_progress_callback(state)
        result: PipelineResult = pipeline.run_topic_discovery(
            project_id=project_id,
            interest=interest,
            human_callback=human_cb,
            auto_research=False,
            resume=resume,
            on_recommendations=_publish_recommendations,
            on_progress=_progress_cbs[0],
            on_node_started=_progress_cbs[1],
            domain=state.domain,
        )
        state.last_result = result
        state.status = result.status
        state.summary = result.summary
        state.recommendation = result.recommendation
        state.node_history = result.node_history or []
        state.current_node = None
        state.next_nodes = []
        # 存储方向推荐完整数据（推荐列表 + 选择结果）
        # 失败/中止结果通常没有 extra；不可擦掉已发布的真实推荐。
        if result.extra:
            state.topic_discovery = {**state.topic_discovery, **result.extra}
        if state.topic_discovery:
            KnowledgeStore(_CONFIG.paths.project_db(project_id)).save_kv(
                "web.topic_discovery", state.topic_discovery
            )
        # 若用户已选定主题，自动把所选主题写入 state.topic，并启动 research pipeline
        selected = (result.extra or {}).get("selected_topic", "") or ""
        if result.status == "completed" and selected.strip():
            boundary = inspect_boundary(_CONFIG.paths,project_id,pending=_BRIDGE.get_pending(project_id),observed_status=state.status,observed_history=state.node_history)
            if boundary["restricted"] or boundary["reason"] == "design_generated":
                return
            with _LOCK:
                state.topic = selected.strip()
                state.run_mode = "pipeline"
            # 在新线程中异步启动 research pipeline，避免阻塞 topic_discovery 线程
            resume2 = True  # 复用已有 project_dir 中的 snapshots
            pipeline_thread = threading.Thread(
                target=_run_pipeline_thread,
                args=(project_id, selected.strip(), resume2, False),
                daemon=True,
            )
            with _LOCK:
                # Track the new worker, not the topic-discovery worker that is
                # about to exit; otherwise resume may mistake a live wait for
                # an orphan and clear its human confirmation bridge.
                state.thread = pipeline_thread
                state.status = "running"
                pipeline_thread.start()
            pipeline_thread.join()
    except Exception as e:  # noqa: BLE001
        state.status = "failed"
        state.error = f"{type(e).__name__}: {e}"
        state.summary = f"TopicDiscovery 执行异常: {e}"


def _extract_topic_discovery_summary(node_history: list[dict]) -> dict:
    """从节点历史提取方向推荐产出摘要。"""
    summary = {
        "trends_fetched": False,
        "emerging_count": 0,
        "stable_count": 0,
        "saturated_count": 0,
        "recommendations_count": 0,
        "selected_topic": "",
        "nodes": [],
    }
    for h in node_history or []:
        node_id = h.get("node_id", "")
        if node_id in ("trend_fetch", "trend_analysis", "topic_recommend", "topic_select"):
            summary["nodes"].append({
                "node_id": node_id,
                "status": h.get("status"),
                "summary": h.get("summary", ""),
            })
            if node_id == "trend_fetch":
                summary["trends_fetched"] = True
            if node_id == "trend_analysis":
                # 从 summary 提取数量
                s = h.get("summary", "")
                try:
                    if "个新兴方向" in s:
                        summary["emerging_count"] = int(s.split("个新兴方向")[0].split("：")[-1])
                    if "个稳定方向" in s:
                        summary["stable_count"] = int(s.split("个稳定方向")[0].split("，")[-1])
                    if "个饱和方向" in s:
                        summary["saturated_count"] = int(s.split("个饱和方向")[0].split("，")[-1])
                except (IndexError, ValueError):
                    pass
            if node_id == "topic_recommend":
                s = h.get("summary", "")
                try:
                    if "个推荐主题" in s:
                        summary["recommendations_count"] = int(s.split("生成")[1].split("个")[0])
                except (IndexError, ValueError):
                    pass
            if node_id == "topic_select":
                s = h.get("summary", "")
                # 用户选择的主题会通过 context 写入，这里只是标记
                summary["selected_topic"] = ""
    return summary


# ===== FastAPI 应用 =====


from contextlib import asynccontextmanager
from core.instance_state import running_instance


@asynccontextmanager
async def _instance_lifespan(application):
    def settled():
        counts = RESOURCES.snapshot()
        return not counts["heavy"] and not counts["receive"] and not any(
            p.thread is not None and p.thread.is_alive() for p in _PROJECTS.values()
        )
    with running_instance(_CONFIG.paths.root, _CONFIG.paths.projects,
                          _ACCOUNT_STORE.path if _needs_login() else None,
                          _AUTH_MODE, clean_shutdown=settled):
        from core.workspace.conversation_moves import recover_journals
        if recover_journals(_CONFIG.paths):_scan_existing_projects()
        yield


app = FastAPI(title="Traily 研迹", version="0.1.0", lifespan=_instance_lifespan)

from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler


@app.exception_handler(RequestValidationError)
async def private_login_validation(request, exc):
    if request.url.path in {"/api/auth/login", "/api/auth/register"}:
        # FastAPI's default validation includes the rejected input. Never echo
        # a password in a validation response or an attached error report.
        registering = request.url.path == "/api/auth/register"
        return JSONResponse({"detail":"请填写有效邮箱，并设置 8–256 位且确认一致的密码" if registering else "请填写有效的邮箱和密码。"}, status_code=422 if registering else 401,
                            headers={"Cache-Control":"private, no-store"})
    return await request_validation_exception_handler(request, exc)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 响应压缩。前端静态资源里 app.js 332KB、MathJax 2.17MB，都是文本，
# 不压缩时这些字节原样走公网——实测用 HTTPS 拉 MathJax 要 2.5 秒。
# 压到约三分之一后，首屏和公式渲染都能明显变快。
#
# minimum_size 用 500（默认值）：小响应压了反而变大，gzip 头 + 分块
# 开销不划算；这个阈值以下的内容本来就是几十字节。
#
# compresslevel 用 6 而不是默认的 9：9 只比 6 小约 3%，CPU 却要多花
# 近一倍。这是线上服务，宁可省 CPU。
#
# SSE（text/event-stream）不需要额外排除：Starlette 的
# DEFAULT_EXCLUDED_CONTENT_TYPES 已包含它，且会跳过 206 与已带
# Content-Encoding 的响应，不会把流式输出缓冲成一次性吐完。
app.add_middleware(GZipMiddleware, minimum_size=500, compresslevel=6)


STATIC_DIR = Path(__file__).resolve().parent / "static"


# ===== 接口实现 =====


def _public_domain(domain: str) -> str:
    try:
        return normalize_public_domain(domain)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _writing_artifact_count(store) -> int:
    from core.knowledge.schema import ArtifactType
    latest = {}
    for artifact in store.list_artifacts():
        if artifact.artifact_type in (ArtifactType.PAPER_DRAFT, ArtifactType.REVIEW_NOTE):
            old = latest.get(artifact.artifact_group)
            if old is None or artifact.version > old.version:
                latest[artifact.artifact_group] = artifact
    return sum(bool(a.content or a.content_path) for a in latest.values())


def _engine_continuation(state: ProjectState, store=None, stage_statuses=None) -> dict:
    """只描述当前可执行动作；浏览状态不自动启动任务或确认科研结论。"""
    boundary=inspect_boundary(_CONFIG.paths,state.project_id,pending=_BRIDGE.get_pending(state.project_id),observed_status=state.status,observed_history=state.node_history)
    if boundary["restricted"]:
        return {"action":"view_only","label":"查看与导出历史材料","page":"dashboard","hint":boundary["message"],
                "stage":boundary.get("execution_stage",""),"run_mode":state.run_mode or "pipeline","product_boundary":public_boundary(boundary)}
    store = store or KnowledgeStore(_CONFIG.paths.project_db(state.project_id),read_only=True)
    saved = store.get_kv("pipeline.context.v1", {}) or {}
    data = saved.get("data", {}) or {}
    history = saved.get("history", []) or state.node_history or []
    last = history[-1] if history else {}
    td = {**(store.get_kv("web.topic_discovery", {}) or {}), **state.topic_discovery}
    selected = data.get("topic_discovery.selected_topic") or td.get("selected_topic")
    mode = "pipeline" if selected else (
        "topic_discovery" if saved.get("current_stage") == "topic_discovery"
        else state.run_mode or store.get_kv("web.run_mode", "pipeline"))
    stage = saved.get("current_stage") or ("topic_discovery" if mode == "topic_discovery" else "research")
    info = {"action": "resume", "label": "继续当前任务", "page": "progress", "run_mode": mode,
            "stage": stage, "node_id": saved.get("current_node_id") or last.get("node_id"),
            "hint": "从已保存的阶段继续；已完成的材料保留，未完成或失败的请求可能需要重试。"}
    if not is_public_domain(state.domain):
        return {**info, "action": "view_only", "label": "查看历史材料", "page": "dashboard", "hint": "该历史领域暂不开放新运行，已有材料与记录保留。"}
    live = state.thread is not None and state.thread.is_alive()
    if live:
        pending = _BRIDGE.get_pending(state.project_id)
        return {**info, "action": "confirm" if pending else "running", "label": "前往确认" if pending else "查看运行进度",
                "page": "human" if pending else "progress", "hint": "等待你审核，浏览器可以关闭。" if pending else "任务正在运行，不会重复启动。"}
    done = stage_statuses and all(stage_statuses.get(s.value) == "done" for s in LifecycleStage.ordered())
    if boundary["reason"]=="design_generated":
        return {**info,"action":"materials","page":"experiments","label":"确认并审阅已有方案","hint":"方法文档已保留；请确认研究问题及关联方案后审阅或导出，不启动后续阶段。"}
    if done or (state.status == "completed" and mode != "topic_discovery"):
        hint = "后台流程已结束，可核对与导出已有材料；不代表创新已经成立。"
        if store.get_kv("writing.results_need_review"):
            hint = "终稿保存后结果有更新，已有稿件未自动改写。请核对新结果与稿件差异后人工修订，不能将旧稿视为最新结论。"
        return {**info, "action": "materials", "label": "核对已有问题与方案", "page": "experiments", "hint": "后台材料任务已结束，请核对已有研究问题与方案；本轮止于方案，不继续写作。"}
    outcome = data.get("experiment.outcome", {}) or {}
    if state.status == "experiment_pending" or outcome.get("recommendation") == "wait_for_user_results":
        return {**info, "action": "view_only", "label": "查看历史实验材料", "page": "experiments", "hint": NOTICE,
                "product_boundary": {**public_boundary(boundary), "restricted": True, "reason": "legacy_stage_restricted", "execution_stage": "experiment"}}
    if mode == "topic_discovery":
        info.update(label="继续选题探索", hint="恢复选题探索及主题确认，不跳过选题直接启动主科研流程。")
    if last.get("status") == "pending_human":
        info.update(label="恢复待确认事项", hint="重新打开上次的确认节点，保留已有材料，不会自动替你确认。",restore_gate=True)
    return info


def _workspace_workflow(state: ProjectState, store=None, stage_statuses=None, *, include_materials=False) -> dict:
    from core.workspace.service import WorkspaceService
    execution = _engine_continuation(state,store,stage_statuses)
    service = WorkspaceService(state.project_id,_CONFIG.paths.project_db(state.project_id),initialize_store=False)
    workflow = service.workflow(execution=execution)
    if not include_materials:
        workflow["materials"] = [{key:value for key,value in source.items() if key!="content"} for source in workflow["materials"]]
    return workflow


def _continuation(state: ProjectState, store=None, stage_statuses=None) -> dict:
    return _workspace_workflow(state,store,stage_statuses)["continuation"]


@app.post("/api/projects")
def create_project(req: CreateProjectRequest) -> dict:
    """创建新项目，返回 project_id。"""
    topic = (req.topic or "").strip()
    if not topic:
        raise HTTPException(status_code=400, detail="topic 不能为空")
    domain = _public_domain(req.domain)
    project_id = f"proj_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    state = ProjectState(
        project_id=project_id,
        topic=topic,
        created_at=datetime.utcnow().isoformat(),
        domain=domain,
    )
    with _LOCK:
        _PROJECTS[project_id] = state
    if _needs_login():
        _ACCOUNT_STORE.claim_new(project_id, _active_user())
        cloud_sync.record_project(project_id, _active_user(), topic)
    store = KnowledgeStore(_CONFIG.paths.project_db(project_id))
    store.save_kv("research.topic", topic)
    store.save_kv("project.domain", state.domain)
    store.save_kv("project.created_at", state.created_at)
    return {
        "project_id": project_id,
        "topic": topic,
        "created_at": state.created_at,
        "domain": state.domain,
    }


@app.get("/api/projects")
def list_projects(
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
    offset: Annotated[int, Query(ge=0, le=1000000)] = 0,
    q: Annotated[str, Query(max_length=200)] = "",
    include_project_id: str | None = None,
) -> dict:
    """Bounded catalog for new clients; no-query legacy response is preserved."""
    with _LOCK:
        _scan_existing_projects()
        states = list(_PROJECTS.values())
        if _needs_login():
            allowed = _ACCOUNT_STORE.project_ids(_active_user())
            states = [state for state in states if state.project_id in allowed]
    page = project_page(project_rows(_CONFIG.paths, states), limit=limit, offset=offset,
                        q=q, include_project_id=include_project_id)
    # New paged clients only: derive shared progress for the visible project
    # page, not every project's conversations or full history on each sidebar read.
    if limit is not None:
        from core.workspace.read_model import progress
        from core.workspace.service import WorkspaceService
        for row in [*page["projects"], *([page["current_project"]] if page["current_project"] else [])]:
            if row.get("data_status") != "available":
                continue
            try:
                row["research_progress"] = progress(WorkspaceService(row["project_id"], _CONFIG.paths.project_db(row["project_id"]), initialize_store=False).workflow())
            except Exception:  # Read failure is not permission to initialize/repair a historical DB.
                row["research_progress"] = {"label": "研究材料暂不可读取，请核对", "planReady": False}
    return page


@app.get("/api/conversations/recent")
def list_recent_conversations(
    limit: Annotated[int, Query(ge=1, le=50)] = 8,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
    include_project_id: str | None = None,
    include_conversation_id: str | None = None,
    q: Annotated[str, Query(max_length=200)] = "",
) -> dict:
    with _LOCK:
        _scan_existing_projects()
        states = list(_PROJECTS.values())
        if _needs_login():
            allowed = _ACCOUNT_STORE.project_ids(_active_user())
            states = [state for state in states if state.project_id in allowed]
    projects = project_rows(_CONFIG.paths, states)
    result = recent_conversations(_CONFIG.paths, projects, limit=limit, offset=offset,q=q)
    result["current_conversation"] = None
    selected = next((p for p in projects if p["project_id"] == include_project_id and p["data_status"] == "available"), None)
    if selected and include_conversation_id:
        from core.workspace.conversations import ConversationService
        try:
            c = ConversationService(include_project_id, _CONFIG.paths.project_db(include_project_id)).get(include_conversation_id)
            result["current_conversation"] = {**c, "project_name": selected["display_name"], "project_topic": selected["topic"]}
        except ValueError:
            pass  # Bad/deleted selection never invents a replacement conversation.
    return result


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str) -> dict:
    result = delete_projects_batch(BatchDeleteProjectsRequest(project_ids=[project_id]))
    return {"project_id": project_id, "deleted": True, "recoverable": True, "archive_id": result["archive_id"]}


@app.post("/api/projects/batch-delete")
def delete_projects_batch(req: BatchDeleteProjectsRequest) -> dict:
    """Preflight the whole selection, archive files, then remove active entries."""
    ids = req.project_ids
    for pid in ids:
        _check_owner(pid)
    if len(ids) != len(set(ids)):
        raise HTTPException(status_code=422, detail="项目编号重复，本批未删除")
    if any(not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", pid) for pid in ids):
        raise HTTPException(status_code=422, detail="项目编号不合法，本批未删除")
    with _LOCK:
        for pid in ids:
            state = _PROJECTS.get(pid)
            if state is None:
                raise HTTPException(status_code=404, detail=f"项目不存在：{pid}；本批未删除，请刷新列表")
            if (state.status in ("running", "pending_human") or state.thread and state.thread.is_alive()
                    or _METHOD_REGEN_JOBS.get(pid, {}).get("status") == "running"):
                raise HTTPException(status_code=409, detail=f"项目 {pid} 正在运行或等待确认；本批未删除")
            try:
                if has_active_chat(_CONFIG.paths.project_db(pid), pid):
                    raise HTTPException(409, f"项目 {pid} 对话仍在生成；本批未归档，请完成后再试")
            except ValueError as exc:
                raise HTTPException(409, f"项目 {pid} 的对话运行状态暂不可核对；本批未归档") from exc
        try:
            archive_id = archive_project_directories(_CONFIG.paths, ids)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except (RuntimeError, OSError) as error:
            raise HTTPException(status_code=500, detail=str(error)) from error
        for pid in ids:
            _PROJECTS.pop(pid, None)
            _METHOD_REGEN_JOBS.pop(pid, None)
            _BRIDGE.clear(pid)
    return {"deleted": ids, "recoverable": True, "archive_id": archive_id,
            "message": f"已将 {len(ids)} 个项目移入本机可恢复归档，不会直接抹除研究文件。"}


@app.get("/api/projects/{project_id}/status")
def get_status(project_id: str) -> dict:
    state = _require_project(project_id)
    # 当前阶段：从 session 读取（若已启动）
    current_stage = ""
    stage_statuses: dict[str, str] = {}
    boundary = inspect_boundary(_CONFIG.paths,project_id)
    current_stage = historical_stage(boundary)
    stage_statuses = {s.value:boundary["stage_statuses"].get(s.value,"not_started") for s in LifecycleStage.ordered()}

    # 产出物计数
    counts = {"papers": 0, "ideas": 0, "claims": 0, "experiments": 0, "evidence": 0,
              "entities": 0, "properties": 0, "methods": 0, "gaps": 0, "report_gaps": 0, "writing_artifacts": 0}
    notes_count = None
    try:
        store = KnowledgeStore(_CONFIG.paths.project_db(project_id),read_only=True)
        counts["papers"] = len(store.list_papers())
        counts["ideas"] = len(store.list_ideas())
        counts["claims"] = len(store.list_claims())
        counts["experiments"] = len(store.list_experiments())
        counts["evidence"] = store.evidence_stats()["total"]
        mstats = store.material_stats()
        counts["entities"] = mstats["total_materials"]
        # 兼容字段：前端/下载模板沿用 materials 键名，语义为「研究对象」
        counts["materials"] = mstats["total_materials"]
        counts["properties"] = mstats["total_properties"]
        counts["synthesis"] = mstats["total_synthesis"]
        counts["gaps"] = store.gap_stats()["total"]
        # 导航「研究现状」统计报告内的问题，而非全部结构化研究缺口。
        report = store.get_kv("cross_validation_report") or {}
        counts["report_gaps"] = len(report.get("gaps") or [])
        counts["writing_artifacts"] = _writing_artifact_count(store)
        notes_count = len(_merged_project_notes(store, state))
    except Exception:  # noqa: BLE001
        pass

    pending = _BRIDGE.get_pending(project_id)

    # 节点级进度（如 paper_fetch 的检索进度条），读不到则不返回该字段
    node_progress = None
    try:
        store = KnowledgeStore(_CONFIG.paths.project_db(project_id),read_only=True)
        node_progress = store.get_kv("web.paper_fetch_progress")
    except Exception:  # noqa: BLE001
        node_progress = None

    with _LOCK:
        status_value = state.status
        pending = _BRIDGE.get_pending(project_id)
    workflow = _workspace_workflow(state,stage_statuses=stage_statuses)
    from core.workspace.read_model import material_counts
    from core.workspace.conversations import ConversationService
    try:
        saved_material_counts = material_counts(ConversationService(project_id, _CONFIG.paths.project_db(project_id)))
    except Exception:
        saved_material_counts = {}
    return {
        "project_id": project_id,
        "topic": state.topic,
        "domain": state.domain,
        "created_at": state.created_at,
        "status": status_value,
        "run_mode": state.run_mode,
        "summary": state.summary,
        "recommendation": state.recommendation,
        "advice": state.advice,
        "error": state.error,
        "current_stage": current_stage,
        "stage_statuses": stage_statuses,
        "node_history": state.node_history,
        "current_node": state.current_node,
        "next_nodes": state.next_nodes,
        "counts": counts,
        "notes_count": notes_count,
        "pending_human": pending,
        "search_prefs": state.search_prefs,
        "topic_discovery": state.topic_discovery,
        "node_progress": node_progress,
        "product_stage":workflow["product_stage"],
        "product_boundary":workflow["product_boundary"],
        "continuation": workflow["continuation"],
        "workflow": workflow,
        "material_counts": saved_material_counts,
    }


@app.post("/api/projects/{project_id}/resume")
def resume_project_task(project_id: str) -> dict:
    """统一继续入口：选题/主流程自动分流，运行中与等待结果时不重复启动。"""
    state = _require_project(project_id)
    status_view = get_status(project_id)
    info = {**status_view["continuation"],"product_stage":status_view["product_stage"],"product_boundary":status_view["product_boundary"]}
    if info["action"] != "resume":
        return {"project_id": project_id, **info, "message": info["hint"]}
    with _LOCK:
        if state.thread is not None and state.thread.is_alive():
            return {"project_id": project_id, **info, "action": "running", "page": "progress", "message": "任务已在运行，不会重复启动。"}
        if state.status in ("running", "pending_human"):
            state.status = "stopped"
            _BRIDGE.clear(project_id)
    store = KnowledgeStore(_CONFIG.paths.project_db(project_id))
    saved = store.get_kv("pipeline.context.v1", {}) or {}
    selected = (saved.get("data", {}) or {}).get("topic_discovery.selected_topic")
    if selected:
        state.topic = selected
    if info["run_mode"] == "topic_discovery":
        td = store.get_kv("web.topic_discovery", {}) or state.topic_discovery
        interest = td.get("interest") or (saved.get("data", {}) or {}).get("topic_discovery.interest") or state.topic
        result = run_topic_discovery(project_id, TopicDiscoveryRequest(interest=interest, domain=state.domain))
    else:
        result = run_project(project_id)
    if result.get("started") is False:
        return result
    return {**result, **info, "action": "started", "message": "已从保存的进度继续，最多推进到研究方案；需要确认时仍由你决定。"}


@app.post("/api/projects/{project_id}/run")
def run_project(project_id: str, req: Optional[RunProjectRequest] = None) -> dict:
    """启动/继续 pipeline（异步执行，立即返回）。

    网页不接受 force_writing；演示与真实模式均止于研究方案。
    """
    state = _require_project(project_id)
    if req and req.force_writing:
        raise HTTPException(status_code=422,detail=NOTICE)
    boundary=inspect_boundary(_CONFIG.paths,project_id,pending=_BRIDGE.get_pending(project_id),observed_status=state.status,observed_history=state.node_history)
    workflow=_workspace_workflow(state)
    info=workflow["continuation"]
    if boundary["restricted"] or boundary["reason"]=="design_generated" or info["action"] in ("plan_ready","review_record"):
        return {"project_id":project_id,**info,"message":info["hint"],"resumed":False,"force_writing":False,"started":False,"product_stage":workflow["product_stage"],"product_boundary":workflow["product_boundary"]}
    _public_domain(state.domain)
    if state.status == "running":
        raise HTTPException(status_code=409, detail="pipeline 正在运行中")
    if state.status == "pending_human":
        raise HTTPException(
            status_code=409,
            detail="当前等待人工响应，请先提交 human-response 或中止",
        )
    if not state.topic.strip():
        raise HTTPException(
            status_code=400,
            detail="项目主题为空（服务重启后恢复的项目不持久化 topic），请重新创建项目或补充主题",
        )
    store = KnowledgeStore(_CONFIG.paths.project_db(project_id))
    resume = state.status != "created" or bool(store.get_kv("pipeline.context.v1"))
    force_writing = (req.force_writing if req else False)
    with _LOCK:
        if state.status in ("running", "pending_human") or (state.thread is not None and state.thread.is_alive()):
            raise HTTPException(status_code=409, detail="已有任务正在运行或等待确认，不能重复启动")
        lease = RESOURCES.acquire()
        try:
            thread = threading.Thread(target=lease.worker(lambda: _run_pipeline_thread(
                project_id, state.topic, resume, force_writing)), daemon=True)
        except Exception:
            lease.close()
            raise HTTPException(503, "后台任务未能启动，请保留原输入并手动重试") from None
        state.thread = thread
        state.error = None
        state.status = "running"
        state.run_mode = "pipeline"
        try:
            thread.start()
        except Exception:
            lease.close()
            state.thread = None
            state.status = "failed"
            raise HTTPException(503, "后台任务未能启动，请保留原输入并手动重试") from None
    msg = "pipeline 已启动"
    if force_writing:
        msg = "pipeline 已启动（强制写作模式：绕过实验成败判断）"
    return {"project_id": project_id, "message": msg, "resumed": resume, "force_writing": force_writing,"product_stage":workflow["product_stage"],"product_boundary":workflow["product_boundary"]}




@app.post("/api/projects/{project_id}/run-topic-discovery")
def run_topic_discovery(project_id: str, req: TopicDiscoveryRequest) -> dict:
    """启动方向推荐（topic_discovery 子图）。

    在用户给定主题之前，主动分析领域趋势、推荐研究主题。
    异步执行，推荐结果通过 /recommendations 接口查询，
    用户选择通过 /human-response 接口提交。
    """
    state = _require_project(project_id)
    boundary=inspect_boundary(_CONFIG.paths,project_id,pending=_BRIDGE.get_pending(project_id),observed_status=state.status,observed_history=state.node_history)
    if boundary["restricted"] or boundary["reason"]=="design_generated":
        info=_continuation(state)
        return {"project_id":project_id,**info,"message":info["hint"],"started":False,"product_boundary":public_boundary(boundary)}
    interest = (req.interest or "").strip()
    if not interest:
        raise HTTPException(status_code=400, detail="interest 不能为空")
    if state.status == "running":
        raise HTTPException(status_code=409, detail="任务正在运行中")
    if state.status == "pending_human":
        raise HTTPException(
            status_code=409,
            detail="当前等待人工响应，请先提交 human-response 或中止",
        )
    store = KnowledgeStore(_CONFIG.paths.project_db(project_id))
    resume = state.status != "created" or bool(store.get_kv("pipeline.context.v1"))
    # 不允许通过该接口把历史领域（材料／物理等上一代系统的领域）静默改为另一领域。
    _public_domain(state.domain)
    domain = _public_domain((req.domain or "").strip() or state.domain)
    with _LOCK:
        if state.status in ("running", "pending_human") or (state.thread is not None and state.thread.is_alive()):
            raise HTTPException(status_code=409, detail="已有任务正在运行或等待确认，不能重复启动")
        lease = RESOURCES.acquire()
        try:
            thread = threading.Thread(target=lease.worker(lambda: _run_topic_discovery_thread(
                project_id, interest, resume)), daemon=True)
        except Exception:
            lease.close()
            raise HTTPException(503, "后台任务未能启动，请保留原输入并手动重试") from None
        state.thread = thread
        state.error = None
        state.topic = interest
        state.domain = domain
        state.status = "running"
        state.run_mode = "topic_discovery"
        try:
            thread.start()
        except Exception:
            lease.close()
            state.thread = None
            state.status = "failed"
            raise HTTPException(503, "后台任务未能启动，请保留原输入并手动重试") from None
    return {"project_id": project_id, "message": "topic_discovery 已启动", "interest": interest, "domain": domain}


@app.get("/api/projects/{project_id}/recommendations")
def get_recommendations(project_id: str) -> dict:
    """获取方向推荐产出（推荐主题列表 + 趋势分析摘要）。"""
    state = _require_project(project_id)
    return {
        "project_id": project_id,
        "topic_discovery_summary": state.topic_discovery,
        "run_mode": state.run_mode,
    }


@app.get("/api/projects/{project_id}/papers/{paper_id}/identity")
def paper_identity(project_id: str, paper_id: str):
    _require_project(project_id)
    from core.workspace.paper_identity import IdentityService
    try:
        data = IdentityService(_CONFIG.paths.project_db(project_id), paper_id).read()
        from core.workspace.channel_evaluation import evaluate
        data["channel_evaluation"] = evaluate(data)
        return data
    except StoreError:
        raise HTTPException(404, "论文不属于当前项目") from None


@app.get("/api/projects/{project_id}/papers/{paper_id}/channel-evaluation")
def paper_channel_evaluation(project_id: str, paper_id: str, year: int | None = None,
                             ccf_version: str | None = None, scie_version: str | None = None,
                             jcr_version: str | None = None, cas_version: str | None = None):
    _require_project(project_id)
    from core.workspace.paper_identity import IdentityService
    from core.workspace.channel_evaluation import evaluate
    try:
        if year is not None and not 1900 <= year <= 2200:
            raise ValueError("年份须在 1900–2200 范围")
        return evaluate(IdentityService(_CONFIG.paths.project_db(project_id), paper_id).read(),
                        year, ccf_version, {"SCIE": scie_version, "JCR_JIF": jcr_version, "CAS": cas_version})
    except StoreError:
        raise HTTPException(404, "论文不属于当前项目") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@app.post("/api/projects/{project_id}/papers/{paper_id}/identity/query")
def query_paper_identity(project_id: str, paper_id: str):
    _require_project(project_id)
    from core.workspace.paper_identity import IdentityService, submit_query
    service = IdentityService(_CONFIG.paths.project_db(project_id), paper_id)
    try:
        service.read()
    except StoreError:
        raise HTTPException(404, "论文不属于当前项目") from None
    try:
        submit_query(service)
    except ValueError as exc:
        raise HTTPException(429, str(exc)) from None
    return JSONResponse(status_code=202, content={"message": "已提交核验，可先阅读原材料"})


from core.workspace.paper_identity import Decision as PaperIdentityDecision
from core.knowledge.store import StoreError


@app.put("/api/projects/{project_id}/papers/{paper_id}/identity")
def decide_paper_identity(project_id: str, paper_id: str, body: PaperIdentityDecision):
    _require_project(project_id)
    from core.workspace.paper_identity import IdentityService
    try:
        return IdentityService(_CONFIG.paths.project_db(project_id), paper_id).decide(body)
    except StoreError:
        raise HTTPException(404, "论文不属于当前项目") from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


@app.get("/api/projects/{project_id}/papers")
def list_papers(project_id: str) -> dict:
    _require_project(project_id)
    try:
        store = KnowledgeStore(_CONFIG.paths.project_db(project_id),read_only=True)
        papers = store.list_papers()
    except Exception as e:  # noqa: BLE001
        return {"papers": [], "error": f"读取失败: {e}"}

    from core.workspace.channel_evaluation import evaluate, journal_rows, kind, summary
    annual = None
    result = []
    for p in papers:
        # 即时补充期刊质量字段（对旧数据兜底：入库时未填充的在此补上）
        # 注意：这里只做本地构造（arxiv_id → pdf、已有 doi → doi.org），
        # 不发起 OpenAlex/Crossref 网络请求（避免接口阻塞超时）。
        # DOI 反查 + OA PDF 查找由后台补全脚本（_backfill_pdf_quality.py）持久化写回 DB。
        meta = p.metadata or {}
        identity = store.get_kv("paper-identity:" + p.paper_id, {})
        adopted = identity.get("adopted") or {}
        if annual is None and adopted and kind(adopted) == "journal":
            annual = journal_rows()
        evaluation = evaluate(identity, rows=annual)

        if "impact_factor" not in meta:
            # 旧论文 metadata 里没有质量字段，即时补充
            tmp = {
                "title": p.title or "",
                "authors": p.authors or [],
                "year": p.year,
                "venue": p.venue or "",
                "arxiv_id": p.arxiv_id or "",
                "doi": p.doi or meta.get("doi", ""),
                "pdf_url": meta.get("pdf_url", ""),
            }
            try:
                enrich_paper_quality(tmp)
                # PDF 链接：已有直链 / arxiv_id 直接构造；有 DOI 用 doi.org 兜底
                # （读进程内缓存，命中则直接使用；未命中只做本地构造，不联网）
                if not (tmp.get("pdf_url") or "").strip():
                    tmp["pdf_url"] = build_pdf_url(tmp)
                    if not tmp["pdf_url"] and (tmp.get("doi") or "").strip():
                        tmp["pdf_url"] = f"https://doi.org/{tmp['doi']}"
            except Exception:  # noqa: BLE001
                pass
            meta = {**meta, "impact_factor": tmp.get("impact_factor", 0.0),
                    "cas_zone": tmp.get("cas_zone", ""),
                    "cas_subcategory": tmp.get("cas_subcategory", ""),
                    "is_top_journal": tmp.get("is_top_journal", False),
                    "pdf_url": tmp.get("pdf_url", ""),
                    "doi": tmp.get("doi", p.doi or "")}

        from core.knowledge.paper_text import preview_label
        result.append({
            "paper_id": p.paper_id,
            "title": adopted.get("title") or p.title,
            "authors": adopted.get("authors", []) if adopted else p.authors,
            "year": adopted.get("year") if adopted else p.year,
            "venue": adopted.get("venue", "") if adopted else (p.venue if p.venue != "OpenAlex" else ""),
            "identity_status": identity.get("status", "unqueried"),
            "identity_type": adopted.get("work_type", ""),
            "channel_evaluation_summary": summary(evaluation),
            "discovery_origins": meta.get("discovery_origins", []),
            "bibliographic_only": meta.get("bibliographic_only", False),
            "discovery_pdf_id": meta.get("discovery_pdf_id"),
            "discovery_link_revision": meta.get("discovery_link_revision", 0),

            "arxiv_id": p.arxiv_id,
            "abstract": p.abstract,
            "text_label": preview_label(p),
            "pages_without_text": meta.get("pages_without_text"),
            "url": p.url or (f"https://arxiv.org/abs/{p.arxiv_id}" if p.arxiv_id else None),
            "doi": p.doi or meta.get("doi", ""),
            "doi_url": (f"https://doi.org/{p.doi or meta.get('doi', '')}" if (p.doi or meta.get("doi", "")) else None),
            "pdf_path": p.pdf_path,
            "created_at": p.created_at.isoformat() if p.created_at else None,
            "source_stage": p.source_stage,
            "reading_scope": meta.get("reading_scope", ""),
            "parse_error": meta.get("parse_error"),
            # 检索证据链字段（审计溯源：来源 / doc_id / 证据分 / 命中子问题）
            "source": meta.get("source", ""),
            "source_subquery": meta.get("source_subquery", ""),
            "doc_id": meta.get("doc_id", ""),
            "offset": meta.get("offset", 0),
            "evidence_score": meta.get("evidence_score", 0.0),
            "relevance_score": meta.get("relevance_score", 0.0),
            "relevance_reason": meta.get("relevance_reason", ""),
            # 期刊质量指标（journal_quality 模块填充）
            "impact_factor": meta.get("impact_factor", 0.0),
            "cas_zone": meta.get("cas_zone", ""),
            "cas_subcategory": meta.get("cas_subcategory", ""),
            "is_top_journal": meta.get("is_top_journal", False),
            "pdf_url": meta.get("pdf_url", ""),
        })
    return {"papers": result}


@app.get("/api/projects/{project_id}/materials")
def list_materials(project_id: str) -> dict:
    """获取领域知识库（Task 2：研究对象-评价指标-方法条件三元组）。

    返回按研究对象聚合的知识：每个对象含其评价指标与方法条件，
    均带来源论文与证据片段（可溯源）。满足「知识抽取结构化」要求。

    数据标准化（core/knowledge/normalize.py）：
    - 性能指标统一映射（ZT/zT/figure_of_merit → 热电优值，带标准符号/单位/类别）
    - 合成方法归类（固相法/熔融法/烧结法/计算模拟…）
    - 研究对象分类（按领域自动归类，如材料体系 / 细胞系 / 模型类别…）
    """
    from core.knowledge.normalize import (
        categorize_material,
        classify_method,
        normalize_property,
    )

    _require_project(project_id)
    try:
        store = KnowledgeStore(_CONFIG.paths.project_db(project_id),read_only=True)
        materials = store.list_materials(limit=500)
        stats = store.material_stats()
        # 聚合：研究对象 → 评价指标列表 + 方法条件列表
        properties = store.list_material_properties()
        synthesis = store.list_material_synthesis()
        props_by_mat: dict[str, list[dict]] = {}
        for p in properties:
            norm = normalize_property(p.property_name, p.property_name_cn)
            props_by_mat.setdefault(p.material_id, []).append({
                "property_name": p.property_name,
                "property_name_cn": p.property_name_cn,
                # 标准化字段
                "norm_key": norm["key"],
                "norm_cn": norm["cn"],
                "symbol": norm["symbol"],
                "unit": norm["unit"],
                "category": norm["category"],
                "dimension": norm.get("dimension", "other"),
                "value": p.value,
                "value_num": p.value_num,
                "condition": p.condition,
                # 深度分析字段（机制/证据/数据类型）
                "mechanism": p.mechanism,
                "impact_on_target": p.impact_on_target,
                "evidence_level": p.evidence_level or "E",
                "evidence_count": p.evidence_count,
                "data_type": p.data_type,
                "test_temperature": p.test_temperature,
                "source_type": p.source_type,
                "paper_title": p.paper_title,
                "confidence": p.confidence,
                "source_snippet": p.source_snippet,
            })
        syn_by_mat: dict[str, list[dict]] = {}
        for s in synthesis:
            mth = classify_method(s.method)
            syn_by_mat.setdefault(s.material_id, []).append({
                "method": s.method,
                # 标准化字段
                "method_category": mth["category"],
                "method_label": mth["label"],
                "precursors": s.precursors,
                "temperature": s.temperature,
                "pressure": s.pressure,
                "atmosphere": s.atmosphere,
                "duration": s.duration,
                "steps": s.steps,
                # 深度分析字段（完整实验参数 + 分步流程 + 风险 + 可复现性 + 证据）
                "precursor_ratio": s.precursor_ratio,
                "solvent": s.solvent,
                "heating_rate": s.heating_rate,
                "ph": s.ph,
                "stirring": s.stirring,
                "aging_time": s.aging_time,
                "drying_temperature": s.drying_temperature,
                "calcination_temperature": s.calcination_temperature,
                "calcination_time": s.calcination_time,
                "cooling_method": s.cooling_method,
                "post_treatment": s.post_treatment,
                "equipment": s.equipment,
                "yield": s.yield_,
                "phase_purity": s.phase_purity,
                "particle_size": s.particle_size,
                "workflow_steps": s.workflow_steps,
                "risks": s.risks,
                "reproducibility_score": s.reproducibility_score,
                "evidence_level": s.evidence_level or "E",
                "evidence_count": s.evidence_count,
                "paper_title": s.paper_title,
                "confidence": s.confidence,
                "source_snippet": s.source_snippet,
            })
        items = []
        prop_cat_counter: dict[str, int] = {}
        method_cat_counter: dict[str, int] = {}
        material_cat_counter: dict[str, int] = {}
        for m in materials:
            mat_cat = categorize_material(m.name, m.formula)
            material_cat_counter[mat_cat] = material_cat_counter.get(mat_cat, 0) + 1
            props = props_by_mat.get(m.material_id, [])
            syns = syn_by_mat.get(m.material_id, [])
            for pr in props:
                prop_cat_counter[pr["category"]] = prop_cat_counter.get(pr["category"], 0) + 1
            for sy in syns:
                method_cat_counter[sy["method_category"]] = method_cat_counter.get(sy["method_category"], 0) + 1
            items.append({
                "material_id": m.material_id,
                "name": m.name,
                "formula": m.formula,
                "category": mat_cat,
                "crystal_structure": m.crystal_structure,
                "space_group": m.space_group,
                "lattice_parameters": m.lattice_parameters,
                "symmetry": m.symmetry,
                "composition": m.composition,
                "paper_id": m.paper_id,
                "paper_title": m.paper_title,
                "source_paper_ids": m.metadata.get("source_paper_ids", []),
                "confidence": m.confidence,
                "source_snippet": m.source_snippet,
                "properties": props,
                "synthesis": syns,
            })
        # ===== 研究对象间关联（同体系 / 共指标 / 共方法 / 同论文）=====
        # 关联规则（任一命中即关联，附带关联类型与理由）：
        #   1. same_system  ：对象类别相同（同体系 / 同类别）
        #   2. same_property：报告了相同的归一化性能指标（如都测热电优值）
        #   3. same_method  ：合成方法类别相同（如都用固相法）
        #   4. same_paper   ：出自同一篇论文
        # 每条关联含 {material_id, name, formula, relation, reason}，
        # 供前端知识卡片「关联对象」区块展示（点击跳转）。
        mat_index: dict[str, dict] = {}
        for it in items:
            mat_index[it["material_id"]] = it
        for it in items:
            rels: list[dict] = []
            seen_rel: set[str] = set()
            it_props = {p["norm_key"] for p in it.get("properties", [])}
            it_methods = {s["method_category"] for s in it.get("synthesis", [])}
            it_papers = set(it.get("source_paper_ids") or [])
            if it.get("paper_id"):
                it_papers.add(it["paper_id"])
            for other in items:
                if other["material_id"] == it["material_id"]:
                    continue
                oid = other["material_id"]
                relation, reason = "", ""
                if it.get("category") and other.get("category") and it["category"] == other["category"]:
                    relation, reason = "same_system", f"同属「{it['category']}」体系"
                elif it_props & {p["norm_key"] for p in other.get("properties", [])}:
                    shared = it_props & {p["norm_key"] for p in other.get("properties", [])}
                    relation, reason = "same_property", f"共报性能指标：{next(iter(shared))}"
                elif it_methods & {s["method_category"] for s in other.get("synthesis", [])}:
                    shared = it_methods & {s["method_category"] for s in other.get("synthesis", [])}
                    relation, reason = "same_method", f"共用合成方法：{next(iter(shared))}"
                elif it_papers & set(other.get("source_paper_ids") or []):
                    relation, reason = "same_paper", "出自同一篇论文"
                if relation and oid not in seen_rel:
                    seen_rel.add(oid)
                    rels.append({
                        "material_id": oid,
                        "name": other.get("name", ""),
                        "formula": other.get("formula", ""),
                        "relation": relation,
                        "reason": reason,
                    })
            # 按关联类型排序（体系 > 性能 > 方法 > 论文），最多展示 6 条
            rel_order = {"same_system": 0, "same_property": 1, "same_method": 2, "same_paper": 3}
            rels.sort(key=lambda r: rel_order.get(r["relation"], 9))
            it["related_materials"] = rels[:6]
    except Exception as e:  # noqa: BLE001
        return {"materials": [], "stats": {}, "error": f"读取失败: {e}"}
    return {
        "materials": items,
        "stats": stats,
        "aggregation": {
            "property_categories": prop_cat_counter,
            "method_categories": method_cat_counter,
            "material_categories": material_cat_counter,
        },
    }


@app.get("/api/projects/{project_id}/gaps")
def list_research_gaps(project_id: str) -> dict:
    """获取研究缺口清单（Task 3：Research Gap 识别）。

    由 ResearchGapIdentifyAgent 在 cross_validate 之后生成并落库，
    每条 Gap 含类型（矛盾结论/未被探索方向/缺失知识连接）、
    证据链（可溯源 paper_id + snippet）、可操作性、优先级，
    满足「文献溯源完整性」要求，供前端「研究缺口」页展示。
    """
    _require_project(project_id)
    try:
        store = KnowledgeStore(_CONFIG.paths.project_db(project_id),read_only=True)
        gaps = store.list_research_gaps(limit=200)
        stats = store.gap_stats()
    except Exception as e:  # noqa: BLE001
        return {"gaps": [], "stats": {"total": 0, "by_type": {}},
                "error": f"读取失败: {e}"}
    return {
        "gaps": [
            {
                "gap_id": g.gap_id,
                "gap_type": g.gap_type,
                "statement": g.statement,
                "detail": g.detail,
                "evidence": g.evidence,
                "db_evidence": g.db_evidence,
                "related_materials": g.related_materials,
                "actionability": g.actionability,
                "priority": g.priority,
                "source": g.source,
                "suggested_actions": g.suggested_actions,
                "subquery": g.subquery,
                "created_at": g.created_at.isoformat() if g.created_at else None,
            }
            for g in gaps
        ],
        "stats": stats,
    }


@app.get("/api/projects/{project_id}/conflicts")
def list_research_conflicts(project_id: str) -> dict:
    """获取文献冲突清单（交叉验证落库，供 Claim 冲突可视化与论文溯源）。

    每条冲突：冲突陈述 + 立场证据（support/refute 双方来源，可点击跳转
    论文页溯源）+ 处置建议 + 置信度 + 来源子问题。

    自动裁决建议（会议纪要要求「同一结论冲突时按期刊等级/文献新旧二次验证」）：
    对每条冲突的 support/refute 双方按「期刊等级（IF/分区）> 文献新度」加权打分，
    给出 auto_verdict 建议采纳方；若已有人工裁决（metadata.adjudication），
    返回人工裁决结果供前端标记。
    """
    _require_project(project_id)
    try:
        store = KnowledgeStore(_CONFIG.paths.project_db(project_id),read_only=True)
        conflicts = store.list_research_conflicts(limit=200)
        stats = store.conflict_stats()
    except Exception as e:  # noqa: BLE001
        return {"conflicts": [], "stats": {"total": 0, "papers": 0},
                "error": f"读取失败: {e}"}

    # 论文质量速查表（paper_id → {if, year, zone}），用于自动裁决打分
    quality_map: dict[str, dict] = {}
    try:
        for p in store.list_papers():
            md = p.metadata or {}
            quality_map[p.paper_id] = {
                "if": float(md.get("impact_factor") or 0.0),
                "year": p.year or 0,
                "zone": md.get("cas_zone") or "",
            }
    except Exception:  # noqa: BLE001
        pass

    def _side_score(sources: list[dict]) -> tuple[float, str]:
        """按「期刊等级(IF) 60% + 分区 20% + 文献新度 20%」给一方证据加权打分。"""
        if not sources:
            return 0.0, "无证据"
        total_if, total_year, n = 0.0, 0, 0
        zone_boost = 0.0
        for s in sources:
            pid = s.get("paper_id", "")
            q = quality_map.get(pid, {})
            total_if += float(q.get("if") or 0.0)
            total_year += int(q.get("year") or 0)
            zone = q.get("zone") or ""
            if zone in ("1",):
                zone_boost += 0.2
            elif zone in ("2",):
                zone_boost += 0.1
            n += 1
        if n == 0:
            return 0.0, "无证据"
        avg_if = total_if / n
        avg_year = total_year / n
        # IF 归一化（顶刊 ~30 计满分）；年份越新越加分（2025 计满分）
        if_score = min(avg_if / 30.0, 1.0) * 0.6
        year_score = min(max((avg_year - 2010) / 15.0, 0.0), 1.0) * 0.2
        zone_score = min(zone_boost / n, 1.0) * 0.2
        score = if_score + year_score + zone_score
        return round(score, 3), f"{avg_if:.1f} / {avg_year or '?'} 年 / {n} 篇"

    items = []
    for c in conflicts:
        sources = c.sources or []
        support = [s for s in sources if s.get("stance") == "support"]
        refute = [s for s in sources if s.get("stance") == "refute"]
        sup_score, sup_info = _side_score(support)
        ref_score, ref_info = _side_score(refute)
        md = c.metadata or {}
        adjudication = md.get("adjudication") or {}
        if adjudication.get("verdict"):
            auto_verdict = adjudication["verdict"]
            auto_reason = adjudication.get("reason") or "人工裁决"
            auto_by = adjudication.get("by") or "user"
        else:
            if sup_score > ref_score and sup_score > 0:
                auto_verdict = "adopt_support"
            elif ref_score > sup_score and ref_score > 0:
                auto_verdict = "adopt_refute"
            elif sup_score == 0 and ref_score == 0:
                auto_verdict = "unknown"
            else:
                auto_verdict = "suspect"
            auto_reason = (
                f"自动建议：support 方证据质量 {sup_score}（{sup_info}），"
                f"refute 方 {ref_score}（{ref_info}）"
            )
            auto_by = "auto"
        items.append({
            "conflict_id": c.conflict_id,
            "claim": c.claim,
            "sources": sources,
            "resolution": c.resolution,
            "confidence": c.confidence,
            "subquery": c.subquery,
            "created_at": c.created_at.isoformat() if c.created_at else None,
            # 自动/人工裁决
            "auto_verdict": auto_verdict,
            "auto_reason": auto_reason,
            "adjudicated": bool(adjudication.get("verdict")),
            "adjudication_by": auto_by,
            # 双方证据质量详情（前端展示打分依据）
            "support_score": sup_score,
            "support_info": sup_info,
            "refute_score": ref_score,
            "refute_info": ref_info,
        })
    return {"conflicts": items, "stats": stats}


class ConflictAdjudicateRequest(BaseModel):
    """冲突裁决请求。"""
    verdict: str = "suspect"  # adopt_support / adopt_refute / suspect
    note: str = ""


@app.post("/api/projects/{project_id}/conflicts/{conflict_id}/adjudicate")
def adjudicate_conflict(project_id: str, conflict_id: str, req: ConflictAdjudicateRequest) -> dict:
    """人工裁决文献冲突（会议纪要要求：冲突文献二选一/剔除，用户可覆盖自动建议）。

    裁决结果写回 conflict.metadata.adjudication：
    - adopt_support：采纳 support 方结论（refute 方标记低可信）
    - adopt_refute：采纳 refute 方结论
    - suspect：双方存疑，需进一步检索
    """
    _require_project(project_id)
    verdict = (req.verdict or "suspect").strip()
    if verdict not in ("adopt_support", "adopt_refute", "suspect"):
        raise HTTPException(status_code=400, detail=f"无效裁决: {verdict}")
    try:
        store = KnowledgeStore(_CONFIG.paths.project_db(project_id))
        conf = store.get_research_conflict(conflict_id)
        if conf is None:
            raise HTTPException(status_code=404, detail="冲突不存在")
        md = dict(conf.metadata or {})
        md["adjudication"] = {
            "verdict": verdict,
            "reason": (req.note or "").strip() or None,
            "by": "user",
            "at": datetime.utcnow().isoformat(),
        }
        from core.knowledge.schema import ResearchConflict
        updated = ResearchConflict(
            conflict_id=conf.conflict_id,
            claim=conf.claim,
            sources=conf.sources,
            resolution=conf.resolution,
            confidence=conf.confidence,
            subquery=conf.subquery,
            metadata=md,
            created_at=conf.created_at,
            source_stage=conf.source_stage,
        )
        store.save_research_conflict(updated)
        return {
            "conflict_id": conflict_id,
            "verdict": verdict,
            "message": f"裁决已保存：{'采纳 support 方' if verdict == 'adopt_support' else '采纳 refute 方' if verdict == 'adopt_refute' else '双方存疑待进一步检索'}",
        }
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"裁决保存失败: {e}") from e


@app.get("/api/projects/{project_id}/evidence")
def list_evidence(project_id: str, limit: int = Query(10, ge=1, le=30), offset: int = Query(0, ge=0)) -> dict:
    """获取检索证据链（审计轨迹：query → source → 命中 → paper 关联）。

    文献调研可溯源：Sciverse 调用记录天然构成证据链。
    每条记录：触发子问题、数据源、命中证据标题、外部 ID（doc_id/arxiv_id）、
    证据分、片段摘要，以及是否关联到已入库论文。
    """
    _require_project(project_id)
    if not _CONFIG.paths.project_db(project_id).is_file():
        raise HTTPException(status_code=404, detail="项目数据库不存在，未创建空白数据替代历史项目")
    from core.workspace.conversations import ConversationService
    from core.workspace.read_model import search_audits
    # Keep the old entries/stats contract while exposing the new task's own
    # source calls and server-authored coverage. No migration or model call.
    audit = search_audits(ConversationService(project_id, _CONFIG.paths.project_db(project_id)), limit=limit, offset=offset)
    try:
        store = KnowledgeStore(_CONFIG.paths.project_db(project_id),read_only=True)
        entries = store.list_evidence(limit=500)
        stats = store.evidence_stats()
    except Exception as e:  # noqa: BLE001
        return {
            "entries": [],
            "stats": {"total": 0, "by_source": {}, "linked": 0},
            "error": f"读取失败: {e}",
            "conversation_search": audit,
        }
    return {"entries": entries, "stats": stats, "conversation_search": audit}


@app.get("/api/projects/{project_id}/unlinked-papers")
def list_unlinked_papers(project_id: str) -> dict:
    """列出未入库论文候选（检索命中但未关联入库的证据，按 external_id/title 去重）。

    检索阶段每条子问题按固定配额抓取（Sciverse 10 + arXiv 3 + S2 2），
    其中被相关性筛选或去重剔除的候选保留在证据链（paper_id 为空）。
    前端可展示为「未入库论文」，支持用户手动补录入库。

    每篇候选附带未入库原因（reason）：
    - score_rejected: 相关性打分 < 0.5 被 filter 剔除（Sciverse 用语义检索分，
      arXiv/S2 用 LLM 评估分）
    - dedup_merged:   与已入库论文重复（同 external_id / 同 title），去重时合并
    """
    _require_project(project_id)
    try:
        store = KnowledgeStore(_CONFIG.paths.project_db(project_id),read_only=True)
        entries = store.list_unlinked_evidence(limit=500)
        papers_all = store.list_papers()
    except Exception as e:  # noqa: BLE001
        return {"papers": [], "error": f"读取失败: {e}"}

    # 已入库论文的 arxiv_id / title / doc_id(S2/Sciverse) / DOI 集合（用于判定去重合并）
    paper_ax: set[str] = set()
    paper_titles: set[str] = set()
    paper_doc_ids: set[str] = set()
    paper_dois: set[str] = set()
    paper_id_by_ax: dict[str, str] = {}
    paper_id_by_title: dict[str, str] = {}
    paper_id_by_doc: dict[str, str] = {}
    paper_id_by_doi: dict[str, str] = {}
    for p in papers_all:
        ax = (p.arxiv_id or "").strip()
        tl = (p.title or "").strip().lower()
        md = p.metadata or {}
        doc = (md.get("doc_id") or "").strip()
        doi = (p.doi or md.get("doi") or "").strip().lower()
        if ax:
            paper_ax.add(ax)
            paper_id_by_ax.setdefault(ax, p.paper_id)
        if tl:
            paper_titles.add(tl)
            paper_id_by_title.setdefault(tl, p.paper_id)
        if doc:
            paper_doc_ids.add(doc)
            paper_id_by_doc.setdefault(doc, p.paper_id)
        if doi:
            paper_dois.add(doi)
            paper_id_by_doi.setdefault(doi, p.paper_id)

    # 按 external_id（或 title）去重聚合：同一候选可能被多个子问题命中
    seen: dict[str, dict] = {}
    for e in entries:
        key = (e.get("external_id") or "").strip() or \
            (e.get("title") or "").strip().lower()
        if not key:
            continue
        if key not in seen:
            seen[key] = {
                "external_id": e.get("external_id", ""),
                "title": e.get("title", ""),
                "source": e.get("source", ""),
                "snippet": e.get("snippet", ""),
                "subquery": e.get("subquery", ""),
                "evidence_score": e.get("evidence_score", 0.0),
                "hit_count": 1,
                "log_ids": [e.get("log_id", "")],
                "reason": "",
                "reason_detail": "",
            }
        else:
            seen[key]["hit_count"] += 1
            if e.get("log_id"):
                seen[key]["log_ids"].append(e.get("log_id", ""))
            if not seen[key]["snippet"]:
                seen[key]["snippet"] = e.get("snippet", "")

    # 二次去重：同一论文被多源命中（arXiv ID ≠ S2 ID）会生成两个 key，
    # 按标题精确合并为一张候选卡，避免「未入库论文」列表出现重复项
    def _is_arxiv_id(v: str) -> bool:
        return bool(re.fullmatch(r"\d{4}\.\d{4,5}(v\d+)?", (v or "").strip()))

    by_title: dict[str, dict] = {}
    deduped: list[dict] = []
    for p in seen.values():
        tkey = (p["title"] or "").strip().casefold()
        hit = by_title.get(tkey) if tkey else None
        if hit is None:
            if tkey:
                by_title[tkey] = p
            deduped.append(p)
            continue
        # external_id 优先保留 arXiv ID（可直接还原 PDF 直链），S2/Sciverse ID 次之
        if not hit["external_id"] or (
            _is_arxiv_id(p["external_id"]) and not _is_arxiv_id(hit["external_id"])
        ):
            hit["external_id"] = p["external_id"]
            hit["source"] = p["source"] or hit["source"]
        hit["hit_count"] += p["hit_count"]
        hit["log_ids"].extend(p["log_ids"])
        hit["evidence_score"] = max(
            float(hit["evidence_score"] or 0), float(p["evidence_score"] or 0)
        )
        if not hit["snippet"]:
            hit["snippet"] = p["snippet"]

    # 判定每篇候选的未入库原因
    for p in deduped:
        ax = (p["external_id"] or "").strip()
        tl = (p["title"] or "").strip().lower()
        dup_pid = (
            paper_id_by_ax.get(ax)
            or paper_id_by_title.get(tl, "")
            or paper_id_by_doc.get(ax, "")
            or paper_id_by_doi.get(ax.lower(), "")
        )
        if dup_pid:
            dup_title = next(
                (pp.title for pp in papers_all if pp.paper_id == dup_pid),
                "",
            )
            p["reason"] = "dedup_merged"
            p["reason_detail"] = (
                f"与已入库论文《{dup_title[:60]}》重复，去重时合并"
            )
        elif p["source"] == "sciverse" and 0 < float(p["evidence_score"] or 0) < 0.5:
            p["reason"] = "score_rejected"
            p["reason_detail"] = "Sciverse 证据分低于 0.5，未进入论文库"
        else:
            p["reason"] = "unlinked_unknown"
            p["reason_detail"] = "检索命中尚未关联论文；可能仍在筛选、被去重，或筛选未完成，不能断言相关度低"

    papers = sorted(
        deduped,
        key=lambda p: (p["evidence_score"] or 0.0),
        reverse=True,
    )
    return {
        "papers": papers,
        "total": len(papers),
        "filter_threshold": 0.5,
        "filter_note": (
            "入库量化标准：filter 阶段相关性打分 ≥ 0.5 才入库。"
            "Sciverse 候选复用语义检索证据分；arXiv/S2 候选由 LLM 按主题相关性评估。"
            "低于 0.5 的候选保留在未入库列表，可人工复核后手动补录。"
        ),
    }


def _paper_identifiers_from_evidence(source: str, external_id: str) -> tuple[str, str, str, str]:
    """从可信来源类型的外部 ID 还原 DOI/arXiv 与原文、PDF 地址。"""
    source = (source or "").lower()
    raw = (external_id or "").strip()
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", raw, flags=re.I) if source == "crossref" else ""
    if doi and not re.fullmatch(r"10\.\d{4,9}/\S+", doi, flags=re.I):
        doi = ""
    arxiv_id = ""
    if source == "arxiv":
        arxiv_id = re.sub(r"^https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/", "", raw, flags=re.I)
        arxiv_id = re.sub(r"\.pdf$", "", arxiv_id, flags=re.I)
        arxiv_id = re.sub(r"v\d+$", "", arxiv_id, flags=re.I)
        if not re.fullmatch(r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})", arxiv_id, flags=re.I):
            arxiv_id = ""
    url = f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else (f"https://doi.org/{doi}" if doi else "")
    pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf" if arxiv_id else ""
    if not doi and re.fullmatch(r"10\.\d{4,9}/\S+", raw, flags=re.I):
        # 通用兜底：external_id 本身就是裸 DOI（如 openalex 等来源）
        doi = raw
        url = url or f"https://doi.org/{doi}"
    return doi, arxiv_id, url, pdf_url


@app.post("/api/projects/{project_id}/papers/import")
@heavy_operation
def import_unlinked_paper(project_id: str, body: dict) -> dict:
    """手动补录入库：将一条未关联证据候选正式入库为论文，并回填证据链关联。

    body:
      - external_id: 候选的外部 ID（sciverse doc_id / arxiv_id / s2 paperId）
      - title: 候选标题（external_id 缺失时的兜底定位）
      - snippet: 可选覆盖片段（否则用证据链中的 snippet 作为摘要）
    """
    _require_project(project_id)
    external_id = (body.get("external_id") or "").strip()
    title = (body.get("title") or "").strip()
    if not external_id and not title:
        raise HTTPException(status_code=400, detail="external_id 或 title 至少提供一个")

    try:
        store = KnowledgeStore(_CONFIG.paths.project_db(project_id))
        entries = store.list_unlinked_evidence(limit=500)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"读取证据链失败: {e}")

    # 定位候选：优先 external_id 精确匹配，其次 title 完全一致
    cand = None
    for e in entries:
        eid = (e.get("external_id") or "").strip()
        etitle = (e.get("title") or "").strip().lower()
        if external_id and eid and eid == external_id:
            cand = e
            break
        if not external_id and title and etitle == title.lower():
            cand = e
            break
    if cand is None:
        # 候选不在未关联列表：可能已入库 → 返回已存在的论文信息
        if external_id:
            existing = store.find_paper_by_external_id(external_id)
            if existing is not None:
                return {
                    "paper_id": existing.paper_id,
                    "created": False,
                    "message": f"该候选已入库：{existing.title}",
                }
        raise HTTPException(
            status_code=404,
            detail="未找到该未入库候选（可能已被入库或已不在证据链中）",
        )

    # 重复入库检查：external_id 已存在则直接关联，不新建论文
    existing = None
    if (cand.get("external_id") or "").strip():
        existing = store.find_paper_by_external_id(cand["external_id"].strip())
    if existing is None:
        existing = next(
            (p for p in store.list_papers()
             if (p.title or "").strip().casefold() == (cand.get("title") or "").strip().casefold()),
            None,
        )
    if existing is not None:
        linked_count = 0
        for e in entries:
            eid = (e.get("external_id") or "").strip()
            etitle = (e.get("title") or "").strip().casefold()
            if (eid and eid == (cand.get("external_id") or "").strip()
                    or etitle and etitle == (cand.get("title") or "").strip().casefold()) and e.get("log_id"):
                store.link_evidence_to_paper(e["log_id"], existing.paper_id)
                linked_count += 1
        return {
            "paper_id": existing.paper_id,
            "created": False,
            "message": f"该候选已存在同名论文，证据链已关联 {linked_count} 条到现有论文",
        }

    # 新建论文（保留可核验外部标识，供原文跳转与 PDF 下载使用）
    paper_id = KnowledgeStore.new_id()
    doi, arxiv_id, source_url, pdf_url = _paper_identifiers_from_evidence(
        cand.get("source", ""), cand.get("external_id", "")
    )
    # 证据链若携带可核验标识（新检索写入 extra_json 的 doi/arxiv_id/url/pdf_url），优先使用
    doi = (cand.get("doi") or "").strip() or doi
    arxiv_id = (cand.get("arxiv_id") or "").strip() or arxiv_id
    source_url = (cand.get("url") or "").strip() or source_url
    pdf_url = (cand.get("pdf_url") or "").strip() or pdf_url
    snippet = body.get("snippet") or (cand.get("snippet") or "")
    # 清理前端渲染残留的 HTML 标签（手动补录时候选标题/片段可能带 <span class=highlight>）
    clean_title = re.sub(r"<[^>]+>", "", (cand.get("title") or title or "Untitled")).strip()
    clean_snippet = re.sub(r"<[^>]+>", "", snippet).strip()
    from core.knowledge.schema import Paper
    paper = Paper(
        paper_id=paper_id,
        title=clean_title,
        abstract=clean_snippet or None,
        doi=doi or None,
        arxiv_id=arxiv_id or None,
        url=source_url or None,
        metadata={
            "source": cand.get("source", ""),
            "source_subquery": cand.get("subquery", ""),
            "doc_id": cand.get("external_id", ""),
            "doi": doi,
            "pdf_url": pdf_url,
            "evidence_score": cand.get("evidence_score", 0.0),
            "relevance_score": 0.0,
            "relevance_reason": "手动补录入库",
            "manually_imported": True,
            "text_origin": "imported_excerpt",
        },
        source_stage="research",
    )
    # 入库论文 + 切分 chunk
    from core.tools.text_split import split_into_chunks
    store.save_paper(paper)
    abstract = clean_snippet or ""
    chunks = split_into_chunks(abstract, max_tokens=500, overlap_tokens=50)
    from core.knowledge.schema import PaperChunk
    chunk_objs = [
        PaperChunk(
            chunk_id=KnowledgeStore.new_id(),
            paper_id=paper_id,
            chunk_index=i,
            text=c.text,
        )
        for i, c in enumerate(chunks)
    ]
    store.save_paper_chunks(chunk_objs)

    # 审计轨迹：手动补录也写一条 evidence_log（source=manual），
    # 使「审计轨迹」能覆盖所有论文来源，避免「已入库 0 条」观感矛盾。
    try:
        store.log_evidence({
            "subquery": cand.get("subquery") or "手动补录",
            "source": "manual",
            "paper_id": paper_id,
            "title": clean_title,
            "external_id": cand.get("external_id") or "",
            "evidence_score": cand.get("evidence_score", 0.0),
            "snippet": clean_snippet[:300],
            "match_type": "manual_import",
        })
    except Exception as e:  # noqa: BLE001
        logger.warning("手动补录证据链落库失败: %s", e)

    # 回填证据链关联：该候选可能被多个子问题命中，全部关联。
    # 匹配口径与上方"已存在论文"分支一致：external_id 精确 或 标题一致（忽略大小写），
    # 不再受请求参数是否携带限制（避免同论文不同 ID 命中的证据漏关联）。
    cand_eid = (cand.get("external_id") or "").strip()
    cand_title = (cand.get("title") or title or "").strip().casefold()
    linked_count = 0
    for e in entries:
        eid = (e.get("external_id") or "").strip()
        etitle = (e.get("title") or "").strip().casefold()
        if ((cand_eid and eid == cand_eid) or (cand_title and etitle == cand_title)) \
                and e.get("log_id"):
            store.link_evidence_to_paper(e["log_id"], paper_id)
            linked_count += 1

    return {
        "paper_id": paper_id,
        "created": True,
        "message": f"论文已入库：{paper.title}（关联 {linked_count} 条证据）",
    }


@app.get("/api/projects/{project_id}/papers/{paper_id}/pdf/preview")
def preview_paper_pdf(project_id: str, paper_id: str, version: str | None = None):
    """Inline access to the project-local original only."""
    _require_project(project_id)
    from hashlib import sha256
    from core.knowledge.store import StoreError
    from core.workspace.full_paper import local_original

    db = _CONFIG.paths.project_db(project_id)
    try:
        paper = KnowledgeStore(db, initialize=False).get_paper(paper_id)
    except StoreError:
        raise HTTPException(404, "尚无 PDF，可上传或关联") from None
    path = local_original(paper, db.parent)
    if path is None:
        raise HTTPException(404, "尚无 PDF，可上传或关联")
    # 这个接口内联渲染 PDF，只收 PDF 原件。Word/RTF 的原件用下载接口取，
    # 这里如果放行，pdf.js 会拿到一段 zip 数据然后报一个看不懂的解析错。
    if path.suffix.lower() != ".pdf":
        raise HTTPException(415, "这份文献的原件不是 PDF，无法内联预览；请用下载取回原文件。")
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        raise HTTPException(404, "尚无 PDF，可上传或关联") from None
    digest = sha256(content).hexdigest()
    if version and version != digest:
        raise HTTPException(409, "当前原件与回答生成时的版本不同，请查看文字快照")
    return Response(content, media_type="application/pdf",
                    headers={"Content-Disposition":"inline","Cache-Control":"private, no-store",
                             "X-PDF-Version":digest})


@app.get("/api/projects/{project_id}/papers/{paper_id}/pdf")
def download_paper_pdf(project_id: str, paper_id: str):
    """代理下载论文 PDF：后端拉取 PDF 存到本地，前端真正一键下载。

    流程：
    1. 读论文的 pdf_url（无则按 arxiv_id/doi 解析）
    2. 若 pdf_url 是 doi.org 兜底链接（会跳到 HTML 文章页），
       先尝试 Unpaywall/OpenAlex 找 OA PDF 直链，再解析落地页
       <meta name="citation_pdf_url"> 提取真实 PDF 地址
    3. 后端请求 PDF 内容，保存到 <project>/papers/<paper_id>.pdf
    4. 返回文件流（attachment 下载）
    """
    _require_project(project_id)
    try:
        store = KnowledgeStore(_CONFIG.paths.project_db(project_id), initialize=False)
        try:
            paper = store.get_paper(paper_id)
        except Exception:  # noqa: BLE001
            paper = None
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"读取论文失败: {e}") from e
    if paper is None:
        raise HTTPException(status_code=404, detail="论文不存在")

    # 1. 已有本地文件 → 直接返回
    from core.storage_paths import project_file
    local_pdf = project_file(paper.pdf_path, _CONFIG.paths.project_dir(project_id), data_root=_CONFIG.paths.root) if paper.pdf_path else None
    if local_pdf is not None and local_pdf.is_file():
        if _needs_login() and not local_pdf.is_relative_to(
            _CONFIG.paths.project_dir(project_id).resolve()
        ):
            raise HTTPException(404, "项目文件不存在")
        # 本地原件不一定是 PDF：上传的 Word/RTF 也会存下来。硬写
        # application/pdf 会让浏览器把 .docx 当 PDF 打开然后报错。
        suffix = local_pdf.suffix.lower()
        media = {".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                 ".rtf": "application/rtf", ".txt": "text/plain; charset=utf-8",
                 ".md": "text/markdown; charset=utf-8"}.get(suffix, "application/pdf")
        return FileResponse(
            str(local_pdf),
            media_type=media,
            filename=f"{paper.paper_id}{suffix or '.pdf'}",
        )

    return _fetch_paper_pdf(project_id, paper_id, paper, store)


@heavy_operation
def _fetch_paper_pdf(project_id, paper_id, paper, store):
    from web.bounded_uploads import read_remote_bounded, RemoteFileTooLarge
    # 2. 解析目标 PDF URL
    meta = paper.metadata or {}
    pdf_url = (meta.get("pdf_url") or "").strip()
    if not pdf_url and paper.arxiv_id:
        pdf_url = f"https://arxiv.org/pdf/{paper.arxiv_id}.pdf"
    doi = paper.doi or meta.get("doi") or ""
    if not pdf_url and doi:
        pdf_url = f"https://doi.org/{doi}"
    if not pdf_url:
        # 最后手段：OpenAlex 按标题反查 DOI + OA PDF（仅在用户主动点击下载时联网）
        try:
            from core.tools.doi_resolve import resolve_pdf_link
            meta_tmp = {
                "title": paper.title or "",
                "authors": paper.authors or [],
                "year": paper.year,
                "arxiv_id": paper.arxiv_id or "",
                "doi": paper.doi or "",
                "pdf_url": "",
            }
            pdf_url = resolve_pdf_link(meta_tmp)
            if pdf_url and meta_tmp.get("doi"):
                try:
                    from core.knowledge.schema import Paper as _Paper
                    store.save_paper(_Paper(
                        paper_id=paper.paper_id,
                        title=paper.title, authors=paper.authors, year=paper.year,
                        venue=paper.venue, arxiv_id=paper.arxiv_id,
                        abstract=paper.abstract, doi=meta_tmp["doi"], url=paper.url,
                        pdf_path=paper.pdf_path,
                        metadata={**meta, "pdf_url": pdf_url, "doi": meta_tmp["doi"]},
                        source_stage=paper.source_stage, created_at=paper.created_at,
                    ))
                except RemoteFileTooLarge:
                    raise
                except Exception:  # noqa: BLE001
                    pass
        except RemoteFileTooLarge:
            raise
        except Exception:  # noqa: BLE001
            pdf_url = ""
    if not pdf_url:
        raise HTTPException(status_code=404, detail="该论文暂无可下载的 PDF 链接")

    # 3. 后端下载 PDF（带 HTML 落地页解析，处理 doi.org 兜底链接）
    import re
    import requests as _req

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
        ),
        "Accept": "application/pdf,*/*;q=0.8,text/html;q=0.5",
        "Accept-Language": "en-US,en;q=0.9",
    }

    def _is_pdf(content: bytes) -> bool:
        return bool(content) and len(content) >= 1000 and b"%PDF" in content[:2000]

    def _download(url: str, timeout: int = 30) -> bytes:
        resp = _req.get(url, headers=headers, timeout=timeout, stream=True)
        return read_remote_bounded(resp)

    def _extract_pdf_from_html(html: bytes, base_url: str) -> str:
        """从出版商标注页解析真实 PDF 地址（citation_pdf_url / og:url 等）。"""
        text = html.decode("utf-8", errors="ignore")
        # 1. <meta name="citation_pdf_url" content="...">
        m = re.search(
            r'<meta[^>]+name=["\']citation_pdf_url["\'][^>]+content=["\']([^"\']+)["\']',
            text,
            re.I,
        )
        if not m:
            m = re.search(
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']citation_pdf_url["\']',
                text,
                re.I,
            )
        if m:
            url = m.group(1).strip()
            if url.startswith("//"):
                url = "https:" + url
            return url
        # 2. <link rel="citation_pdf_url" href="...">
        m = re.search(
            r'<link[^>]+rel=["\']citation_pdf_url["\'][^>]+href=["\']([^"\']+)["\']',
            text,
            re.I,
        )
        if m:
            url = m.group(1).strip()
            if url.startswith("//"):
                url = "https:" + url
            return url
        # 3. og:url（兜底，通常是文章页本身）
        return ""

    content = b""
    tried = []
    # 候选 URL 列表：优先真实 PDF 直链，其次 OA 解析，再次落地页
    candidates: list[str] = []
    candidates.append(pdf_url)
    # 若当前是 doi.org 兜底，先尝试 Unpaywall/OpenAlex 找 OA PDF 直链（force 绕过缓存）
    if "doi.org" in pdf_url and doi:
        try:
            oa = find_open_access_pdf(doi, title=paper.title or "", force=True)
            if oa and oa not in candidates:
                candidates.append(oa)
        except RemoteFileTooLarge:
            raise
        except Exception:  # noqa: BLE001
            pass

    for url in candidates:
        try:
            content = _download(url)
            if _is_pdf(content):
                break
            # 不是 PDF → 可能返回了 HTML 落地页，尝试解析 citation_pdf_url
            tried.append(url)
            pdf_href = _extract_pdf_from_html(content, url)
            if pdf_href:
                try:
                    content = _download(pdf_href)
                    if _is_pdf(content):
                        break
                except RemoteFileTooLarge:
                    raise
                except Exception:  # noqa: BLE001
                    pass
        except RemoteFileTooLarge:
            raise
        except Exception as e:  # noqa: BLE001
            tried.append(f"{url} ({e})")
            content = b""

    if not _is_pdf(content):
        # 最后兜底：用标题再解析一次（OpenAlex 标题反查 DOI + OA PDF）
        try:
            from core.tools.doi_resolve import resolve_pdf_link
            meta_tmp = {
                "title": paper.title or "",
                "authors": paper.authors or [],
                "year": paper.year,
                "arxiv_id": paper.arxiv_id or "",
                "doi": paper.doi or "",
                "pdf_url": "",
            }
            final_url = resolve_pdf_link(meta_tmp)
            if final_url and final_url not in tried:
                content = _download(final_url)
                if not _is_pdf(content):
                    pdf_href = _extract_pdf_from_html(content, final_url)
                    if pdf_href:
                        content = _download(pdf_href)
        except RemoteFileTooLarge:
            raise
        except Exception:  # noqa: BLE001
            content = b""

    if not _is_pdf(content):
        detail = (
            "该论文没有可直链下载的 PDF（doi.org 跳转的是 HTML 文章页，"
            "且 OpenAlex/Unpaywall 未找到开放获取版本）。"
            "通常意味着论文在付费墙内，请前往原文链接查看。"
        )
        raise HTTPException(status_code=502, detail=detail)

    # 4. 保存本地并返回
    try:
        proj_dir = _CONFIG.paths.project_dir(project_id)
        pdf_dir = os.path.join(proj_dir, "papers")
        if not Path(pdf_dir).resolve().is_relative_to(proj_dir.resolve()):
            raise HTTPException(404, "项目文件不存在")
        os.makedirs(pdf_dir, exist_ok=True)
        safe_id = paper_id if re.fullmatch(r"[A-Za-z0-9_-]{1,120}", paper_id) else hashlib.sha256(paper_id.encode()).hexdigest()
        local_path = os.path.join(pdf_dir, f"{safe_id}.pdf")
        with open(local_path, "wb") as f:
            f.write(content)
        # 回写 pdf_path（存 DB）
        try:
            from core.knowledge.schema import Paper as _Paper
            _paper = _Paper(
                paper_id=paper.paper_id,
                title=paper.title,
                authors=paper.authors,
                year=paper.year,
                venue=paper.venue,
                arxiv_id=paper.arxiv_id,
                abstract=paper.abstract,
                doi=paper.doi,
                url=paper.url,
                pdf_path=local_path,
                metadata=paper.metadata,
                source_stage=paper.source_stage,
                created_at=paper.created_at,
            )
            store.save_paper(_paper)
        except RemoteFileTooLarge:
            raise
        except Exception:  # noqa: BLE001
            pass  # 回写失败不影响本次下载
    except RemoteFileTooLarge:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"保存 PDF 失败: {e}") from e

    return FileResponse(
        local_path,
        media_type="application/pdf",
        filename=f"{paper.paper_id}.pdf",
    )


@app.get("/api/projects/{project_id}/claims")
def list_claims(project_id: str, status: Optional[str] = None) -> dict:
    _require_project(project_id)
    try:
        store = KnowledgeStore(_CONFIG.paths.project_db(project_id),read_only=True)
        claims = store.list_claims()
    except Exception as e:  # noqa: BLE001
        return {"claims": [], "error": f"读取失败: {e}"}
    items = []
    for c in claims:
        # 争议检测：claim 证据引用的论文与冲突 sources 有交集 → 争议中
        related_conflicts = []
        try:
            related_conflicts = store.conflicts_for_claim(c.evidence_refs)
        except Exception:  # noqa: BLE001
            related_conflicts = []
        item = {
            "claim_id": c.claim_id,
            "statement": c.statement,
            "status": c.status.value,
            "role": c.role,
            "evidence_count": len(c.evidence_refs),
            "evidence_refs": c.evidence_refs,
            "source_idea_id": c.source_idea_id,
            "source_stage": c.source_stage,
            "created_at": c.created_at.isoformat() if c.created_at else None,
            "verified_at": c.verified_at.isoformat() if c.verified_at else None,
            # 冲突可视化：相关文献冲突（非空 → 该 Claim 处于争议中）
            "conflicts": [
                {
                    "conflict_id": x.conflict_id,
                    "claim": x.claim,
                    "sources": x.sources,
                    "resolution": x.resolution,
                    "confidence": x.confidence,
                    "subquery": x.subquery,
                }
                for x in related_conflicts
            ],
        }
        items.append(item)
    if status:
        items = [it for it in items if it["status"] == status]
    return {"claims": items}


@app.get("/api/projects/{project_id}/experiments")
def list_experiments(project_id: str) -> dict:
    _require_project(project_id)
    try:
        store = KnowledgeStore(_CONFIG.paths.project_db(project_id),read_only=True)
        exps = store.list_experiments()
    except Exception as e:  # noqa: BLE001
        return {"experiments": [], "error": f"读取失败: {e}"}
    return {
        "experiments": [
            {
                "experiment_id": e.experiment_id,
                "name": e.name,
                "status": e.status.value,
                "verifies_claim_ids": e.verifies_claim_ids,
                "config": e.config,
                "metrics": e.metrics,
                "result_summary": e.result_summary,
                "anomaly_notes": e.anomaly_notes,
                "started_at": e.started_at.isoformat() if e.started_at else None,
                "completed_at": e.completed_at.isoformat() if e.completed_at else None,
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in exps
        ]
    }


class RegenerateMethodDocRequest(BaseModel):
    """重新生成方法文档请求（无必填参数）。"""

    extra_hint: str = ""


class ExperimentBackfillRequest(BaseModel):
    """实验结果回填请求。

    results_json：用户粘贴/上传的 results.json 内容（字符串），
    结构 {"experiments": [{"name": ..., "metrics": {...}, "status": "success|failed|inconclusive"}]}。
    """
    results_json: str = Field(min_length=1, max_length=250000)


_METHOD_REGEN_JOBS: dict[str, dict] = {}
_METHOD_REGEN_LOCK = threading.Lock()


@app.post("/api/projects/{project_id}/regenerate-method-doc")
def regenerate_method_doc(project_id: str, req: Optional[RegenerateMethodDocRequest] = None) -> dict:
    """重新生成方法文档（异步任务，立即返回）。

    16384-token 的长文档生成经网关需数分钟，同步 HTTP 会超时——
    因此改为后台线程生成，前端轮询 GET /method-doc-status 取结果。

    注意：这是**会真实调用模型**的入口。之前它没有判 ``dry_run``，
    是唯一绕过全局开关的路径；现在统一走 billing，余额不足直接拒绝。
    """
    state = _require_project(project_id)
    _public_domain(state.domain)
    if not _CONFIG.dry_run and _needs_login():
        # 先做一次可行性预检：余额明显不够就别启动后台线程，
        # 否则用户要等轮询几秒才看到失败。
        from core.llm import billing as _billing
        from core.llm.tokendance_catalog import estimated_credits, resolve

        _uid = _active_user()
        _spec = resolve(None)
        _need = estimated_credits(_spec, 8000, 16384)
        if not _ACCOUNT_STORE.user_key(_uid):
            _bal = _ACCOUNT_STORE.ensure_credits(_uid, _CONFIG.llm.initial_credits)
            if _bal < _need:
                raise HTTPException(402, f"科研点不足：本次生成约需 {_need} 点，当前剩余 {_bal} 点")
    with _METHOD_REGEN_LOCK:
        job = _METHOD_REGEN_JOBS.get(project_id)
        if job and job.get("status") == "running":
            return {"project_id": project_id, "status": "running",
                    "message": "已有重新生成任务进行中，请稍后用状态接口查询"}
        if state.thread is not None and state.thread.is_alive():
            raise HTTPException(status_code=409, detail="当前科研任务仍在运行，请在阶段结束后再生成方法修订稿")
        lease = RESOURCES.acquire()
        _METHOD_REGEN_JOBS[project_id] = {
            "status": "running", "content": "", "message": "", "error": "",
        }

    def _run() -> None:
        with _METHOD_REGEN_LOCK:
            _METHOD_REGEN_JOBS[project_id] = {
                "status": "running", "content": "", "message": "", "error": "",
            }
        try:
            content = _generate_method_doc(project_id, (req.extra_hint if req else "") or "",
                                          user_id=_active_user())
            from core.knowledge import ArtifactType
            am = _artifact_manager(project_id)
            store = KnowledgeStore(_CONFIG.paths.project_db(project_id))
            claims = store.list_claims()[:8]
            previous = am.list_artifacts(ArtifactType.METHOD_DOC)
            if previous:
                artifact = am.new_version(previous[-1].artifact_group, content=content,
                                          cites_claim_ids=[c.claim_id for c in claims], created_by="web_regenerate")
            else:
                artifact = am.create_artifact(artifact_type=ArtifactType.METHOD_DOC, title="方法文档",
                                             content=content, cites_claim_ids=[c.claim_id for c in claims],
                                             source_stage="design", created_by="web_regenerate")
            with _METHOD_REGEN_LOCK:
                _METHOD_REGEN_JOBS[project_id] = {
                    "status": "done", "content": content, "artifact_id": artifact.artifact_id,
                    "message": "方法修订稿已保存为新版本；请复核，未自动替换旧实验方案", "error": "",
                }
        except Exception as e:  # noqa: BLE001
            with _METHOD_REGEN_LOCK:
                _METHOD_REGEN_JOBS[project_id] = {
                    "status": "failed", "content": "", "message": "",
                    "error": str(e),
                }

    try:
        threading.Thread(target=lease.worker(_run), daemon=True).start()
    except BaseException:
        lease.close()
        with _METHOD_REGEN_LOCK:
            _METHOD_REGEN_JOBS[project_id] = {"status":"failed", "error":"后台生成任务未能启动"}
        raise HTTPException(status_code=503, detail="后台生成任务未能启动，请稍后重试")
    return {"project_id": project_id, "status": "running",
            "message": "重新生成已启动（约 3-6 分钟），请轮询状态接口"}


def _generate_method_doc(project_id: str, hint: str, user_id: str = "") -> str:
    """基于项目已有产物重建方法文档正文（供后台线程调用）。"""
    store = KnowledgeStore(_CONFIG.paths.project_db(project_id))
    state = _PROJECTS.get(project_id)
    topic = str(store.get_kv("research.topic") or (state.topic if state else "") or "")

    idea_texts = [i.text for i in store.list_ideas()[:3] if i.text]
    claims = store.list_claims()
    claim_lines = [f"- {c.statement}（状态：{c.status.value}）" for c in claims[:8]]
    report = store.get_kv("cross_validation_report") or {}
    consensus = [str(x) for x in (report.get("consensus") or [])[:5]]

    prompt = (
        f"研究主题：{topic}\n\n"
        f"候选思路：\n" + ("\n".join(f"- {t[:300]}" for t in idea_texts) or "（无）") + "\n\n"
        f"核心 Claim：\n" + ("\n".join(claim_lines) or "（无）") + "\n\n"
        f"调研共识：\n" + ("\n".join(f"- {c}" for c in consensus) or "（无）") + "\n\n"
        + (f"补充要求：{hint}\n\n" if hint else "")
        + "请基于以上素材输出完整的方法文档（Markdown），包含：问题定义与符号表、"
        "方法概述、与已有方法对比、核心公式设计（LaTeX）、算法伪代码、复杂度分析、"
        "实验设计建议。素材缺失的小节请基于研究主题合理构造，不要输出空章节。"
    )
    system_text = (
        "你是科研方法形式化助手。基于给定素材整合完整方法文档，"
        "输出 Markdown 格式，不得输出空内容或省略章节。" + MATH_DOCUMENT_GUIDE
    )
    # dry_run 或没有账号体系时走原路径（占位/本地场景不涉及计费）
    if _CONFIG.dry_run or not user_id:
        registry = LLMRegistry.from_config(_CONFIG)
        resp = None
        for attempt in range(2):
            resp = registry.complete(
                task_type="design_method_formalize",
                system=system_text,
                prompt=prompt,
                # 推理模型经网关时 reasoning 也计入 max_tokens，2048 默认值
                # 必然被思考耗尽（finish=length、content 空）——直接给足预算，
                # 免去 registry 里"空内容→升级重试"浪费的一整轮等待。
                max_tokens_override=16384,
            )
            if resp is not None and (resp.text or "").strip():
                break
        content = (resp.text if resp else "").strip()
        if not content:
            raise RuntimeError("模型连续返回空内容，请稍后重试")
        return content

    # 真实调用：统一走计费层，扣科研点、按实结算、失败退款都在里面完成
    from core.llm import billing

    text, charge = billing.invoke(
        store=_ACCOUNT_STORE, user_id=user_id, config=_CONFIG,
        model_id=None, system=system_text, prompt=prompt, max_tokens=16384,
    )
    content = (text or "").strip()
    if not content:
        raise RuntimeError("模型连续返回空内容，科研点已退回，请稍后重试")
    logger.info("方法文档生成完成 user=%s 扣点=%d 余额=%d", user_id, charge.credits, charge.balance)
    return content


@app.get("/api/projects/{project_id}/method-doc-status")
def get_method_doc_status(project_id: str) -> dict:
    """查询方法文档重新生成任务的状态（running/done/failed/idle）。"""
    _require_project(project_id)
    with _METHOD_REGEN_LOCK:
        job = dict(_METHOD_REGEN_JOBS.get(project_id) or {})
    job.setdefault("status", "idle")
    return job


@app.get("/api/projects/{project_id}/experiment-tasks")
def get_experiment_tasks(project_id: str) -> dict:
    """读取实验任务包（README 任务说明书 + 规划清单），供前端实验页展示。"""
    _require_project(project_id)
    exp_dir = _CONFIG.paths.project_dir(project_id) / "experiments"
    readme_path = exp_dir / "README.md"
    plan_path = exp_dir / "experiment_plan.json"
    readme = readme_path.read_text(encoding="utf-8") if readme_path.exists() else ""
    plan: dict = {}
    if plan_path.exists():
        try:
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
        except Exception:
            plan = {}
    return {
        "has_tasks": bool(readme),
        "readme": readme,
        "plan": plan,
        "export_dir": str(exp_dir),
    }


@app.post("/api/projects/{project_id}/experiments/backfill")
def backfill_experiment_results(project_id: str, req: ExperimentBackfillRequest) -> dict:
    _require_project(project_id)
    raise HTTPException(status_code=422,detail=NOTICE)


def _backfill_experiment_results_internal(project_id: str, req: ExperimentBackfillRequest) -> dict:
    """回填实验结果：解析 results.json 结构，按 name 匹配更新实验状态与指标。

    status 映射：success → completed，failed → failed，inconclusive → anomaly_detected。
    """
    state = _require_project(project_id)
    if state.thread is not None and state.thread.is_alive():
        raise HTTPException(status_code=409, detail="当前任务仍在运行或等待确认，请在实验规划结束后回填结果")
    raw = (req.results_json or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="results_json 不能为空")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise HTTPException(status_code=400, detail=f"JSON 解析失败: {e}")
    items = data.get("experiments") if isinstance(data, dict) else data
    if not isinstance(items, list) or not items:
        raise HTTPException(
            status_code=400,
            detail='格式应为 {"experiments": [{"name": ..., "metrics": {...}, "status": "success"}]}',
        )

    store = KnowledgeStore(_CONFIG.paths.project_db(project_id))
    existing = store.list_experiments()
    by_id = {e.experiment_id: e for e in existing}
    updated, pending, seen = [], [], set()
    status_map = {
        "success": ExperimentStatus.COMPLETED,
        "completed": ExperimentStatus.COMPLETED,
        "failed": ExperimentStatus.FAILED,
        "inconclusive": ExperimentStatus.ANOMALY_DETECTED,
    }
    if len(items) > 100:
        raise HTTPException(status_code=422, detail="单次最多回填 100 条实验结果")
    for index, item in enumerate(items, 1):
        try:
            submitted = SubmittedResult.model_validate(item)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=f"第 {index} 条结果无效：{exc.errors()[0]['msg']}；本批未保存") from exc
        matches = [e for e in existing if e.name == submitted.name.strip()]
        exp = by_id.get(submitted.experiment_id) if submitted.experiment_id else (matches[0] if len(matches) == 1 else None)
        if exp is None:
            reason = "名称重复，请指定 experiment_id" if len(matches) > 1 else "不存在对应实验"
            raise HTTPException(status_code=422, detail=f"第 {index} 条{reason}；本批未保存")
        if submitted.experiment_id and submitted.name and submitted.name.strip() != exp.name:
            raise HTTPException(status_code=422, detail=f"第 {index} 条任务编号与名称不一致；本批未保存")
        if exp.experiment_id in seen:
            raise HTTPException(status_code=422, detail="同一批不能重复提交同一个实验；本批未保存")
        seen.add(exp.experiment_id)
        if not set(submitted.claim_assessments) <= set(exp.verifies_claim_ids):
            raise HTTPException(status_code=422, detail="判断中包含本实验未关联的论断；本批未保存")
        exp = exp.model_copy(deep=True)
        exp.status = status_map[submitted.status]
        exp.metrics = submitted.metrics
        exp.completed_at = datetime.now()
        exp.config["user_claim_assessments"] = submitted.claim_assessments
        exp.anomaly_notes = submitted.summary if submitted.status in ("failed", "inconclusive") else None
        exp.result_summary = (
            f"用户提交，未经系统独立复现：status={submitted.status}，"
            f"metrics={json.dumps(exp.metrics, ensure_ascii=False)}\n{submitted.summary}"
        )
        pending.append(exp)
        updated.append(exp.name)

    with _LOCK:
        if state.thread is not None and state.thread.is_alive():
            raise HTTPException(status_code=409, detail="科研任务已启动，本次结果尚未保存，请等待任务结束后重试")
        store.save_experiments_batch(pending)
    state.summary = f"已保存 {len(updated)} 条用户实验结果。点击继续运行复核结果，不会重新生成实验任务。"
    if state.status == "completed":
        store.save_kv("writing.results_need_review", True)
        state.summary = "结果已更新，原稿件保留但需要核对修订；系统不会把旧稿自动当作新结果的结论。"

    return {
        "updated": updated,
        "unmatched": [],
        "message": state.summary,
    }


def _merged_project_notes(store: KnowledgeStore, state: ProjectState) -> list[dict]:
    """状态计数和笔记列表使用相同的持久化/内存去重口径，不修改存储。"""
    saved = store.get_kv("user.notes") or []
    known = {note["note_id"] for note in saved}
    return saved + [note for note in state.notes if note["note_id"] not in known]


@app.post("/api/projects/{project_id}/notes")
def add_note(project_id: str, req: NoteRequest) -> dict:
    state = _require_project(project_id)
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="text 不能为空")
    note = {
        "note_id": uuid.uuid4().hex,
        "text": text,
        "created_at": datetime.utcnow().isoformat(),
        "created_at": datetime.now().isoformat(),
    }
    store = KnowledgeStore(_CONFIG.paths.project_db(project_id))
    notes = _merged_project_notes(store, state)
    notes.append(note)
    store.save_kv("user.notes", notes)
    state.notes = notes
    return {"note": note}


@app.get("/api/projects/{project_id}/notes")
def list_notes(project_id: str) -> dict:
    state = _require_project(project_id)
    store = KnowledgeStore(_CONFIG.paths.project_db(project_id),read_only=True)
    state.notes = _merged_project_notes(store, state)
    return {"notes": list(state.notes)}


@app.post("/api/projects/{project_id}/human-response")
def submit_human_response(project_id: str, req: HumanResponseRequest) -> dict:
    state = _require_project(project_id)
    boundary=inspect_boundary(_CONFIG.paths,project_id,pending=_BRIDGE.get_pending(project_id),observed_status=state.status,observed_history=state.node_history)
    if boundary["restricted"]:
        raise HTTPException(status_code=422,detail=boundary["message"])
    action = req.action or "continue"
    if action not in ("continue", "abort", "rollback"):
        raise HTTPException(status_code=400, detail="action 必须为 continue/abort/rollback")
    pending = _BRIDGE.get_pending(project_id)
    if req.expected_node_id and (pending or {}).get("context", {}).get("node_id") != req.expected_node_id:
        raise HTTPException(status_code=409, detail="人工节点已变化，请刷新页面后重新确认")
    resp = HumanResponse(
        text=req.text,
        selected_option=req.selected_option,
        action=action,
    )
    # 检索偏好（年份/期刊）随人工响应透传给节点，并记录到项目状态
    if req.search_prefs:
        resp.context = {"search_prefs": req.search_prefs}
        state.search_prefs = dict(req.search_prefs)
        KnowledgeStore(_CONFIG.paths.project_db(project_id)).save_kv("web.search_prefs", state.search_prefs)
    ok = _BRIDGE.submit(project_id, resp)
    if not ok:
        # 没有等待中的人工请求：可能已提交、已超时、被清除，或多实例分裂
        raise HTTPException(
            status_code=409,
            detail=(
                "当前没有等待中的人工请求：可能已提交、已超时或被清除。"
                "请刷新页面查看最新状态。"
            ),
        )
    return {"project_id": project_id, "submitted": True, "action": action}


# ===== 调研报告接口 =====


@app.get("/api/projects/{project_id}/research-report")
def get_research_report(project_id: str) -> dict:
    """文献调研报告（research 阶段核心产出）。

    返回 cross_validation_report，含 Research Gaps / 共识 / 冲突 / 整体置信度。
    """
    _require_project(project_id)
    try:
        store = KnowledgeStore(_CONFIG.paths.project_db(project_id),read_only=True)
        cv_report = store.get_kv("cross_validation_report")
    except Exception as e:  # noqa: BLE001
        return {"report": None, "error": f"读取失败: {e}"}
    if not cv_report:
        return {
            "report": None,
            "message": "尚未生成调研报告，请先运行 research 阶段（启动 Pipeline）",
        }
    # 补充论文计数
    try:
        paper_count = len(store.list_papers())
    except Exception:  # noqa: BLE001
        paper_count = 0
    return {
        "project_id": project_id,
        "report": cv_report,
        "paper_count": paper_count,
    }


@app.get("/api/projects/{project_id}/dashboard")
def get_dashboard(project_id: str) -> dict:
    """首页 Dashboard 聚合数据。

    一次返回所有计数 + 调研报告摘要，让前端 Dashboard 单次拉取即可渲染。
    """
    state = _require_project(project_id)
    try:
        store = KnowledgeStore(_CONFIG.paths.project_db(project_id),read_only=True)
        counts = {
            "papers": len(store.list_papers()),
            "ideas": len(store.list_ideas()),
            "claims": len(store.list_claims()),
            "experiments": len(store.list_experiments()),
            "gaps": store.gap_stats()["total"],
        }
        cv_report = store.get_kv("cross_validation_report") or {}
    except Exception as e:  # noqa: BLE001
        return {"error": f"读取失败: {e}"}

    # 方法对齐摘要（公式数）
    # 论文写作摘要
    writing_summary = {"artifact_count": 0}
    try:
        writing_summary["artifact_count"] = _writing_artifact_count(store)
    except Exception:  # noqa: BLE001
        pass

    # 阶段状态
    stage_statuses: dict[str, str] = {}
    current_stage = ""
    boundary = inspect_boundary(_CONFIG.paths,project_id)
    current_stage = historical_stage(boundary)
    stage_statuses = {s.value:boundary["stage_statuses"].get(s.value,"not_started") for s in LifecycleStage.ordered()}

    workflow = _workspace_workflow(state,store,stage_statuses)
    counts["writing_artifacts"] = writing_summary["artifact_count"]
    return {
        "project_id": project_id,
        "topic": state.topic,
        "domain": state.domain,
        "status": state.status,
        "summary": state.summary,
        "recommendation": state.recommendation,
        "advice": state.advice,
        "current_stage": current_stage,
        "stage_statuses": stage_statuses,
        "counts": counts,
        "research_report_summary": {
            "gaps_count": len(cv_report.get("gaps", [])),
            "consensus_count": len(cv_report.get("consensus", [])),
            "conflicts_count": len(cv_report.get("conflicts", [])),
            "overall_confidence": cv_report.get("overall_confidence", 0),
        },
        "writing_summary": writing_summary,
        "pending_human": _BRIDGE.get_pending(project_id),
        "product_stage":workflow["product_stage"],
        "product_boundary":workflow["product_boundary"],
        "continuation": workflow["continuation"],
        "workflow": workflow,
        "run_mode": state.run_mode,
    }


# ===== 产出物下载 =====


@app.get("/api/projects/{project_id}/download/{artifact_type}")
def download_artifact(project_id: str, artifact_type: str, format: str = "md", preserve_status: bool = False):
    """下载关键产出物，支持 md / docx / pdf 三种格式。

    支持类型：
    - research-report：文献调研报告
    - discovery-report：关系发现报告
    - experiment-tasks：实验任务说明书（experiment-code 为兼容别名）
    - experiment-results：实验结果（含 metrics）
    - method-doc：方法文档
    - paper-draft：论文稿
    - claims-summary：Claim 汇总
    - ideas-summary：研究思路汇总
    - full-report：全流程综合报告
    """
    _require_project(project_id)
    store = KnowledgeStore(_CONFIG.paths.project_db(project_id),read_only=True)

    # 实验任务说明书（系统不交付代码，交付物为任务说明书）
    if artifact_type in ("experiment-tasks", "experiment-code"):
        exp_dir = _CONFIG.paths.project_dir(project_id) / "experiments"
        readme_path = exp_dir / "README.md"
        if _needs_login() and not readme_path.resolve().is_relative_to(_CONFIG.paths.project_dir(project_id).resolve()):
            raise HTTPException(404, "项目文件不存在")
        if readme_path.exists():
            md_content = readme_path.read_text(encoding="utf-8")
        else:
            md_content = (
                "# 实验任务说明书\n\n> 尚未导出实验任务包，请先运行 experiment 阶段"
                "并在人工审核节点确认导出。"
            )
        if preserve_status:
            md_content = _download_status_note(store, project_id, artifact_type) + md_content
        return _make_download(md_content, "experiment_tasks.md", "text/markdown", format)

    # 其余类型先统一生成 Markdown 内容
    md_content = ""
    base_filename = ""

    if artifact_type == "research-report":
        report = store.get_kv("cross_validation_report") or {}
        md_content = _build_research_report_md(report, store)
        base_filename = "research_report"

    elif artifact_type == "discovery-report":
        content = store.get_kv("discovery_report_content") or ""
        content = strip_think_tags(content)
        if not content:
            summary = store.get_kv("discovery_summary") or {}
            if summary:
                content = (
                    "# 关系发现报告\n\n"
                    f"- 候选假设数：{summary.get('hypotheses', 0)}\n"
                    f"- 验证发现数：{summary.get('relationships', 0)}\n"
                    f"- 其中新颖发现：{summary.get('novel', 0)}\n\n"
                    "> 报告正文尚未生成（LLM 生成失败或 discovery_report 节点未运行），"
                    "以上为结构化摘要。"
                )
            else:
                content = (
                    "# 关系发现报告\n\n"
                    "> 尚未生成发现报告，请先运行「关系发现」流程。"
                )
        md_content = content
        base_filename = "discovery_report"

    elif artifact_type == "method-doc":
        try:
            from core.artifacts import ArtifactManager
            from core.knowledge import ArtifactType
            am = _artifact_manager(project_id,read_only=True)
            arts = am.list_artifacts(artifact_type=ArtifactType.METHOD_DOC)
            if arts:
                md_content = am.read_content(arts[-1]) or ""
                if not md_content.strip():
                    md_content = (
                        "# 方法文档为空\n\n"
                        "> 生成时模型返回了空内容。请在项目主页点击「重新生成方法文档」，"
                        "系统会基于已有调研产物重建并保存新版本。"
                    )
            else:
                md_content = "# 暂无方法文档\n\n> 尚未生成方法设计文档，请先运行 design 阶段。"
        except Exception:
            md_content = "# 暂无方法文档\n\n> 尚未生成方法设计文档，请先运行 design 阶段。"
        base_filename = "method_doc"

    elif artifact_type == "paper-draft":
        try:
            from core.artifacts import ArtifactManager
            from core.knowledge import ArtifactType
            am = _artifact_manager(project_id,read_only=True)
            arts = am.list_artifacts(artifact_type=ArtifactType.PAPER_DRAFT)
            if arts:
                md_content = am.read_content(arts[-1]) or str(arts[-1].content or "")
            else:
                md_content = "# 暂无 论文稿\n\n> 尚未生成论文稿，请先运行 writing 阶段。"
        except Exception:
            md_content = "# 暂无 论文稿\n\n> 尚未生成论文稿，请先运行 writing 阶段。"
        base_filename = "paper_draft"

    elif artifact_type == "claims-summary":
        md_content = _build_claims_summary_md(store)
        base_filename = "claims_summary"

    elif artifact_type == "ideas-summary":
        md_content = _build_ideas_summary_md(store)
        base_filename = "ideas_summary"

    elif artifact_type == "experiment-results":
        md_content = _build_experiment_results_md(store, project_id)
        base_filename = "experiment_results"

    elif artifact_type == "full-report":
        md_content = _build_full_report_md(store, project_id)
        base_filename = "full_report"

    else:
        raise HTTPException(status_code=400, detail=f"不支持的下载类型: {artifact_type}")

    if preserve_status:
        md_content = _download_status_note(store, project_id, artifact_type) + md_content
    # 按格式转换
    fmt = (format or "md").lower()
    if fmt == "docx":
        return _md_to_docx_response(md_content, base_filename)
    elif fmt == "pdf":
        return _md_to_pdf_response(md_content, base_filename)
    else:
        return _make_download(md_content, f"{base_filename}.md", "text/markdown", "md")


def _download_status_note(store, project_id, kind):
    historical = kind in ("experiment-tasks", "experiment-code", "experiment-results", "paper-draft", "claims-summary", "discovery-report")
    note = f"# 导出说明\n\n项目：{project_id}\n\n状态：{'历史产物，非本轮新增成果' if historical else '已有研究材料，尚待审阅'}\n\n> 本轮止于研究方案，保存、汇总及下载不表示已执行实验或结论得到验证。\n\n"
    fields = ("mode", "status", "data_mode", "run_mode", "dry_run", "is_demo", "demo", "is_teaching", "case_id", "simulated", "needs_review", "result_origin", "provenance")
    sources = []
    if kind == "research-report":
        sources.append(store.get_kv("cross_validation_report") or {})
    if kind == "experiment-results":
        sources.extend(e.config for e in store.list_experiments())
    for source in sources:
        if isinstance(source, dict):
            markers = {key:source[key] for key in fields if key in source}
            if markers:
                note += "原始状态／来源标记（保持原值，不补造真实性）：\n\n```json\n" + json.dumps(markers, ensure_ascii=False, indent=2) + "\n```\n\n"
    return note + "---\n\n"


def _build_research_report_md(report: dict, store: Optional[KnowledgeStore] = None) -> str:
    """把 cross_validation_report 转为 Markdown 调研报告。

    报告结构（完整版，满足辅助科研的「完整性 + 用词准确」）：
    1. 研究缺口（类型 / 陈述 / 优先级 / 可操作性 / 建议行动）
    2. 共识
    3. 文献冲突（陈述 / 来源立场 / 处置 / 置信度）
    4. 文献引用链（引用文献清单 + 结论引用溯源）
    5. 证据链（检索溯源轨迹：子问题 → 数据源 → 命中 → 入库）

    store 提供结构化实体（Material / ResearchGap / ResearchConflict 等）；
    report dict 作为兜底。二者皆可为空，函数始终返回一个结构完整的报告骨架。
    """
    lines: list[str] = ["# 文献调研报告", ""]

    # 主题与总体置信度
    topic = ""
    if store is not None:
        try:
            topic = store.get_kv("research_topic") or ""
        except Exception:
            topic = ""
    topic = topic or report.get("topic", "") or report.get("title", "")
    if topic:
        lines.append(f"> **研究主题**：{topic}")

    overall = report.get("overall_confidence")
    try:
        overall_str = f"{float(overall):.2f}" if overall is not None else "—"
    except (TypeError, ValueError):
        overall_str = str(overall)
    lines.append(f"> **综合置信度**：{overall_str}")
    lines.append(f"> **生成时间**：{datetime.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append("")

    # ===== 0. 领域脉络（写作方法论 M2：已有研究版图 3-5 句）=====
    landscape = str(report.get("landscape") or "").strip() if isinstance(report, dict) else ""
    if landscape:
        lines.append("## 领域脉络")
        lines.append("")
        for seg in landscape.split("\n"):
            seg = seg.strip()
            if seg:
                lines.append(seg)
        lines.append("")

    # ===== 统一拉取数据（供各章节复用）=====
    papers: list = []
    gaps_entities: list = []
    conflicts_entities: list = []
    evidence_entries: list = []
    evidence_summary: dict = {}
    if store is not None:
        try:
            papers = store.list_papers() or []
        except Exception:
            papers = []
        try:
            gaps_entities = store.list_research_gaps() or []
        except Exception:
            gaps_entities = []
        try:
            conflicts_entities = store.list_research_conflicts() or []
        except Exception:
            conflicts_entities = []
        try:
            evidence_entries = store.list_evidence(limit=500) or []
        except Exception:
            evidence_entries = []
        try:
            evidence_summary = store.evidence_stats() or {}
        except Exception:
            evidence_summary = {}
    paper_by_id: dict[str, Any] = {p.paper_id: p for p in papers}

    # ===== 1. 研究缺口 =====
    report_gaps = report.get("gaps", []) if isinstance(report, dict) else []
    if gaps_entities or report_gaps:
        lines.append("## 1. 研究缺口（Research Gaps）")
        lines.append("")
        if gaps_entities:
            for i, g in enumerate(gaps_entities, 1):
                actions = "；".join(g.suggested_actions) if g.suggested_actions else "—"
                mats = ", ".join(g.related_materials) if g.related_materials else "—"
                tag = (
                    f"{_cn(_GAP_TYPE_CN, g.gap_type)} · 优先级 {g.priority} · "
                    f"可操作 {_cn(_GAP_ACTIONABILITY_CN, g.actionability)}"
                )
                lines.append(f"{i}. **[{tag}]** {g.statement or '—'}")
                lines.append(f"   - 关联材料：{mats}")
                lines.append(f"   - 建议行动：{actions}")
                if g.detail:
                    lines.append(f"   - 说明：{g.detail}")
            lines.append("")
        else:
            for i, g in enumerate(report_gaps, 1):
                if isinstance(g, dict):
                    lines.append(f"{i}. {g.get('statement') or g.get('gap') or g}")
                else:
                    lines.append(f"{i}. {g}")
            lines.append("")

    # ===== 2. 共识 =====
    consensus = report.get("consensus", []) if isinstance(report, dict) else []
    if consensus:
        lines.append("## 2. 共识")
        lines.append("")
        for i, c in enumerate(consensus, 1):
            lines.append(f"{i}. {c}")
        lines.append("")

    # ===== 3. 文献冲突 =====
    report_conflicts = report.get("conflicts", []) if isinstance(report, dict) else []
    if conflicts_entities or report_conflicts:
        lines.append("## 3. 文献冲突")
        lines.append("")
        if conflicts_entities:
            for i, c in enumerate(conflicts_entities, 1):
                lines.append(f"### 冲突 {i}：{c.claim or '(未命名冲突)'}")
                lines.append("")
                try:
                    lines.append(f"- **置信度**：{float(c.confidence):.2f}")
                except (TypeError, ValueError):
                    lines.append(f"- **置信度**：{c.confidence}")
                for src in c.sources or []:
                    stance = src.get("stance", "?") if isinstance(src, dict) else "?"
                    pid = src.get("paper_id", src.get("title", "?")) if isinstance(src, dict) else str(src)
                    lines.append(f"- **来源立场**：`{_cn(_STANCE_CN, stance)}` — {pid}")
                if c.subquery:
                    lines.append(f"- **关联子问题**：{c.subquery}")
                if c.resolution:
                    lines.append(f"- **处置建议**：{c.resolution}")
                lines.append("")
        else:
            for i, c in enumerate(report_conflicts, 1):
                if isinstance(c, dict):
                    claim = c.get("claim") or c.get("topic") or c.get("description") or "(未命名冲突)"
                    lines.append(f"{i}. **{claim}**")
                    conf_val = c.get("confidence")
                    if conf_val is not None:
                        try:
                            lines.append(f"   - 置信度: {float(conf_val):.2f}")
                        except (TypeError, ValueError):
                            pass
                    for src in c.get("sources") or c.get("positions") or []:
                        lines.append(f"   - 观点/来源: {src}")
                    for pid in c.get("source_paper_ids") or []:
                        lines.append(f"   - 关联论文: {pid}")
                    if c.get("subquery"):
                        lines.append(f"   - 关联子问题: {c['subquery']}")
                    if c.get("resolution"):
                        lines.append(f"   - 处置: {c['resolution']}")
                else:
                    lines.append(f"{i}. {c}")
            lines.append("")

    # ===== 4. 文献引用链（Reference Chain）=====
    if papers:
        lines.append("## 4. 文献引用链（Reference Chain）")
        lines.append("")
        lines.append(
            "> 调研涉及的全部文献及其可溯源元数据，并汇总研究结论（缺口 / 冲突）"
            "对文献的引用，实现「结论 → 文献」双向溯源。"
        )
        lines.append("")
        lines.append("### 4.1 引用文献清单")
        lines.append("")
        lines.append("| # | 标题 | 作者（年份） | 期刊 · arXiv/DOI |")
        lines.append("|---|---|---|---|")
        for i, p in enumerate(papers, 1):
            authors = ", ".join(p.authors[:2]) if p.authors else "—"
            if len(p.authors) > 2:
                authors += " 等"
            year = p.year if p.year is not None else "—"
            ext_id = p.arxiv_id or p.doi or "—"
            title = re.sub(r"<[^>]+>", "", p.title or "").replace("\n", " ").strip() or "—"
            title = title[:60] + ("…" if len(title) > 60 else "")
            title = title.replace("|", "\\|")
            venue = re.sub(r"<[^>]+>", "", p.venue or "").replace("\n", " ").strip() or "—"
            venue = venue[:30] + ("…" if len(venue) > 30 else "")
            venue = venue.replace("|", "\\|")
            lines.append(
                f"| {i} | {title} | {authors}（{year}） | {venue} · {ext_id} |"
            )
        lines.append("")

        # 4.2 结论 → 文献引用溯源（缺口 / 冲突）
        cite_by_paper: dict[str, set[str]] = {}

        def _inc_cite(pid: Any, kind: str) -> None:
            if not pid:
                return
            cite_by_paper.setdefault(str(pid), set()).add(kind)

        for g in gaps_entities:
            for ev in (g.evidence or []):
                _inc_cite(ev.get("paper_id") if isinstance(ev, dict) else None, "研究缺口")
        for c in conflicts_entities:
            for src in (c.sources or []):
                _inc_cite(src.get("paper_id") if isinstance(src, dict) else None, "文献冲突")

        if cite_by_paper:
            lines.append("### 4.2 结论引用溯源")
            lines.append("")
            lines.append("| 标题 | 支撑的结论类型 |")
            lines.append("|---|---|")
            for pid, kinds in sorted(cite_by_paper.items()):
                detail = "、".join(sorted(kinds))
                pp = paper_by_id.get(pid)
                title = re.sub(r"<[^>]+>", "", (pp.title if pp is not None and pp.title else "")).replace("|", "\\|").strip() or "—"
                lines.append(f"| {title} | {detail} |")
            lines.append("")

    # ===== 5. 证据链（Evidence Chain / 检索溯源轨迹）=====
    if evidence_entries:
        lines.append("## 5. 证据链（检索溯源轨迹）")
        lines.append("")
        total_ev = evidence_summary.get("total") or len(evidence_entries)
        linked_ev = evidence_summary.get("linked", 0)
        by_source = evidence_summary.get("by_source") or {}
        src_str = "、".join(f"{k}×{v}" for k, v in by_source.items()) if by_source else "—"
        lines.append(f"- **证据条目总数**：{total_ev}（其中已关联入库：{linked_ev}）")
        lines.append(f"- **数据源分布**：{src_str}")
        lines.append("")
        lines.append("| # | 子问题 | 数据源 | 命中文献 | 证据分 | 入库 |")
        lines.append("|---|---|---|---|---|---|")
        shown = 0
        for e in evidence_entries:
            if shown >= 200:
                lines.append(
                    f"| … | 其余 {len(evidence_entries) - shown} 条从略（详见「证据链」面板） | | | | |"
                )
                break
            linked = "✓" if e.get("paper_id") else "—"
            title = (e.get("title") or "—")[:50].replace("|", "\\|").replace("\n", " ")
            score = e.get("evidence_score") or 0.0
            try:
                score_str = f"{float(score):.2f}"
            except (TypeError, ValueError):
                score_str = str(score)
            subq = (e.get("subquery") or "—")[:30].replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| {shown + 1} | {subq} | {e.get('source') or '—'} | {title} | "
                f"{score_str} | {linked} |"
            )
            shown += 1
        lines.append("")

    # 空报告兜底
    if len(lines) <= 4:  # 仅标题 + 概览
        lines.append("> 暂无调研产出。请先运行 research 阶段（启动 Pipeline）。")
        lines.append("")

    return "\n".join(lines)


def _make_download(content: str, filename: str, media_type: str, fmt: str = "md") -> Response:
    """构造文件下载响应。"""
    return Response(
        content=content.encode("utf-8"),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ===== 状态 / 术语中文映射（统一报告用词）=====

_CLAIM_STATUS_CN = {
    "draft": "草稿",
    "evidence_linked": "已关联证据",
    "verified": "已验证",
    "refuted": "已被反驳",
    "superseded": "已被取代",
}
_CLAIM_ROLE_CN = {
    "contribution": "核心贡献",
    "method": "方法",
    "assumption": "假设",
    "result": "结果",
}
_IDEA_STATUS_CN = {
    "draft": "草稿",
    "validated": "已验证",
    "rejected": "已否决",
    "adopted": "已采纳",
}
_EXPERIMENT_STATUS_CN = {
    "planned": "已规划",
    "running": "运行中",
    "completed": "已完成",
    "failed": "失败",
    "anomaly_detected": "检测到异常",
}
_GAP_TYPE_CN = {
    "contradiction": "矛盾结论",
    "unexplored": "未探索方向",
    "underexplored": "探索不足方向",
    "missing_link": "缺失知识连接",
    "missing_connection": "缺失知识连接",
    "data_gap": "数据缺口",
    "method_gap": "方法缺口",
}
_GAP_ACTIONABILITY_CN = {
    "high": "高",
    "medium": "中",
    "low": "低",
}
_STANCE_CN = {
    "support": "支持",
    "refute": "反驳",
}


def _cn(mapping: dict, key: Any) -> str:
    """英文枚举值 → 中文术语，未知或空则返回原值/占位。"""
    if key is None:
        return "—"
    s = str(key)
    return mapping.get(s, s)


def _build_claims_summary_md(store: KnowledgeStore) -> str:
    """构建 Claim 汇总 Markdown（中文术语 + 状态/角色映射）。"""
    claims = store.list_claims()
    md = "# Claim 汇总\n\n"
    md += f"共 **{len(claims)}** 条 Claim\n\n---\n\n"
    if not claims:
        md += "> 暂无 Claim，请先运行 design 阶段。\n\n"
        return md
    for c in claims:
        md += f"## {c.claim_id}\n\n"
        md += f"**陈述**：{c.statement}\n\n"
        md += f"**状态**：{_cn(_CLAIM_STATUS_CN, c.status.value if hasattr(c.status, 'value') else c.status)}\n\n"
        md += f"**角色**：{_cn(_CLAIM_ROLE_CN, c.role)}\n\n"
        if getattr(c, "created_at", None):
            md += f"**创建时间**：{c.created_at.strftime('%Y-%m-%d %H:%M')}\n\n"
        if getattr(c, "verified_at", None):
            md += f"**验证时间**：{c.verified_at.strftime('%Y-%m-%d %H:%M')}\n\n"
        if c.evidence_refs:
            md += "**证据链**：\n"
            for ref in c.evidence_refs:
                ev_type = _cn({"paper": "文献", "experiment": "实验"}, ref.get("type", "?"))
                md += f"- {ev_type}：{ref.get('id', '?')}"
                if ref.get("chunk_id"):
                    md += f"（chunk: {ref['chunk_id']}）"
                md += "\n"
        md += "\n---\n\n"
    return md


def _build_ideas_summary_md(store: KnowledgeStore) -> str:
    """构建研究思路汇总 Markdown（中文术语 + 结构化验证记录）。"""
    ideas = store.list_ideas()
    md = "# 研究思路汇总\n\n"
    md += f"共 **{len(ideas)}** 个思路\n\n---\n\n"
    if not ideas:
        md += "> 暂无研究思路，请先运行 ideation 阶段。\n\n"
        return md
    for idea in ideas:
        md += f"## {idea.idea_id}\n\n"
        md += f"**状态**：{_cn(_IDEA_STATUS_CN, idea.status)}\n\n"
        md += f"**思路**：{idea.text}\n\n"
        if idea.constraints:
            md += f"**约束条件**：{'；'.join(idea.constraints)}\n\n"
        if idea.source_paper_ids:
            md += f"**来源论文**：{', '.join(idea.source_paper_ids)}\n\n"
        if getattr(idea, "created_by", None):
            md += f"**提出者**：{idea.created_by}\n\n"
        if idea.validation_notes:
            md += "**验证记录**：\n"
            if isinstance(idea.validation_notes, dict):
                for k, v in idea.validation_notes.items():
                    md += f"- **{k}**：{v}\n"
            else:
                md += f"- {idea.validation_notes}\n"
            md += "\n"
        md += "---\n\n"
    return md


def _build_experiment_results_md(store: KnowledgeStore, project_id: str) -> str:
    """构建实验结果 Markdown（含 metrics，中文术语）。"""
    experiments = store.list_experiments()
    md = "# 实验结果汇总\n\n"
    md += f"共 **{len(experiments)}** 个实验\n\n---\n\n"
    if not experiments:
        md += "> 暂无实验记录，请先运行 experiment 阶段。\n\n"
        return md
    for exp in experiments:
        md += f"## {exp.name or exp.experiment_id}\n\n"
        md += f"**状态**：{_cn(_EXPERIMENT_STATUS_CN, exp.status.value if hasattr(exp.status, 'value') else exp.status)}\n\n"
        if hasattr(exp, 'metrics') and exp.metrics:
            md += "**评估指标**：\n"
            if isinstance(exp.metrics, dict):
                for k, v in exp.metrics.items():
                    md += f"- **{k}**：{v}\n"
            else:
                md += f"```\n{json.dumps(exp.metrics, ensure_ascii=False, indent=2)}\n```\n"
            md += "\n"
        if exp.result_summary:
            md += f"**结果摘要**：\n```\n{exp.result_summary[:3000]}\n```\n\n"
        if getattr(exp, 'anomaly_notes', None):
            md += f"**异常说明**：{exp.anomaly_notes[:1000]}\n\n"
        if exp.verifies_claim_ids:
            md += f"**验证的 Claim**：{', '.join(exp.verifies_claim_ids)}\n\n"
        md += "---\n\n"
    return md


def _build_full_report_md(store: KnowledgeStore, project_id: str) -> str:
    """构建全流程综合报告 Markdown。"""
    parts: list[str] = []

    # 标题
    topic = store.get_kv("research_topic") or "(未设置主题)"
    parts.append(f"# 科研项目全流程报告\n\n**研究主题**：{topic}\n\n**生成时间**：{datetime.now().strftime('%Y-%m-%d %H:%M')}\n\n---\n\n")

    # 1. 调研报告
    report = store.get_kv("cross_validation_report") or {}
    if report:
        parts.append("---\n\n# 第一部分：文献调研\n\n")
        parts.append(_build_research_report_md(report, store))

    # 2. 研究思路
    ideas = store.list_ideas()
    if ideas:
        parts.append("\n\n---\n\n# 第二部分：研究思路\n\n")
        parts.append(_build_ideas_summary_md(store))

    # 3. Claim 汇总
    claims = store.list_claims()
    if claims:
        parts.append("\n\n---\n\n# 第三部分：Claim 汇总\n\n")
        parts.append(_build_claims_summary_md(store))

    # 4. 方法文档
    try:
        from core.artifacts import ArtifactManager
        from core.knowledge import ArtifactType
        am = _artifact_manager(project_id,read_only=True)
        arts = am.list_artifacts(artifact_type=ArtifactType.METHOD_DOC)
        if arts:
            content = am.read_content(arts[-1]) or str(arts[-1].content or "")
            parts.append("\n\n---\n\n# 第四部分：方法设计\n\n")
            parts.append(content)
    except Exception:
        pass

    # 5. 实验结果
    experiments = store.list_experiments()
    if experiments:
        parts.append("\n\n---\n\n# 第五部分：实验结果\n\n")
        parts.append(_build_experiment_results_md(store, project_id))

    # 6. 论文稿
    try:
        from core.artifacts import ArtifactManager
        from core.knowledge import ArtifactType
        am = _artifact_manager(project_id,read_only=True)
        arts = am.list_artifacts(artifact_type=ArtifactType.PAPER_DRAFT)
        if arts:
            content = am.read_content(arts[-1]) or str(arts[-1].content or "")
            parts.append("\n\n---\n\n# 第六部分：论文稿\n\n")
            parts.append(content)
    except Exception:
        pass

    # 7. 关系发现（可选子流程：MCTS + LLM 引导搜索）
    discovery_content = strip_think_tags(store.get_kv("discovery_report_content") or "")
    if not discovery_content:
        summary = store.get_kv("discovery_summary") or {}
        if summary:
            discovery_content = (
                "# 关系发现\n\n"
                f"- 候选假设数：{summary.get('hypotheses', 0)}\n"
                f"- 验证发现数：{summary.get('relationships', 0)}\n"
                f"- 其中新颖发现：{summary.get('novel', 0)}\n"
            )
    if discovery_content:
        parts.append("\n\n---\n\n# 第七部分：关系发现\n\n")
        parts.append(discovery_content)

    from core.workspace.service import WorkspaceService
    workspace = WorkspaceService(project_id,_CONFIG.paths.project_db(project_id),initialize_store=False)
    if workspace.load().items:
        parts.append("\n\n---\n\n# 第八部分：当前研究主线与用户记录\n\n")
        parts.append("以下含计划、骨架及可能的演示假设；以各记录标记为准，不将预期数据算作真实实验结果。\n\n")
        parts.append(workspace.export_markdown())

    return "".join(parts) if parts else "# 全流程报告\n\n（暂无产出）"


# ===== 格式转换：Markdown → DOCX / PDF =====


# ===== Markdown 解析辅助（表格 + 行内标记）=====


def _md_strip_inline(text: str) -> str:
    """去除行内 Markdown 标记（加粗/斜体/行内代码），供 DOCX/PDF 纯文本渲染。"""
    # 行内代码 `x`
    text = re.sub(r"`([^`]*)`", r"\1", text)
    # 加粗 **x** / __x__
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"__([^_]+)__", r"\1", text)
    # 斜体 *x*（避免误伤 ** 已处理后的残留）
    text = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"\1", text)
    return text.strip()


def _md_is_table_separator(line: str) -> bool:
    """判断是否为 Markdown 表格分隔行（如 |---|:--:|---|）。"""
    stripped = line.strip().replace(" ", "")
    if not stripped.startswith("|") or not stripped.endswith("|"):
        return False
    inner = stripped[1:-1]
    if not inner:
        return False
    cells = inner.split("|")
    return all(c and set(c) <= {"-", ":"} for c in cells)


def _md_split_table_row(line: str) -> list[str]:
    """Split Markdown columns without breaking TeX cardinality/norm expressions."""
    return [_md_strip_inline(cell) for cell in split_table_row(line)]

@heavy_operation
def _md_to_docx_response(md_content: str, base_filename: str) -> Response:
    """将 Markdown 转为 DOCX 并返回下载响应。

    支持：标题（#/##/###）、引用（>）、列表（-/*/数字）、代码块（```）、
    分隔线（---）、以及 Markdown 表格（| a | b |，含 |---| 分隔行）。
    """
    import io
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.shared import Pt

    doc = Document()
    # 设置默认字体
    style = doc.styles["Normal"]
    style.font.size = Pt(11)

    lines = md_content.split("\n")
    in_code_block = False
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        # 代码块
        if stripped.startswith("```"):
            in_code_block = not in_code_block
            i += 1
            continue
        if in_code_block:
            p = doc.add_paragraph(line)
            p.style = doc.styles["Normal"]
            run = p.runs[0] if p.runs else p.add_run("")
            run.font.name = "Consolas"
            run.font.size = Pt(9)
            i += 1
            continue

        # Markdown 表格：| ... | 且下一行为 |---| 分隔行
        if stripped.startswith("|") and i + 1 < len(lines) and _md_is_table_separator(lines[i + 1]):
            header = _md_split_table_row(stripped)
            i += 2  # 跳过分隔行
            rows: list[list[str]] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_md_split_table_row(lines[i]))
                i += 1
            ncols = len(header)
            table = doc.add_table(rows=1, cols=ncols)
            table.style = "Table Grid"
            table.alignment = WD_TABLE_ALIGNMENT.CENTER
            # 表头加粗
            hdr_cells = table.rows[0].cells
            for j in range(ncols):
                hdr_cells[j].text = header[j] if j < len(header) else ""
                for para in hdr_cells[j].paragraphs:
                    for run in para.runs:
                        run.bold = True
            # 数据行
            for row in rows:
                cells = table.add_row().cells
                for j in range(ncols):
                    cells[j].text = row[j] if j < len(row) else ""
            doc.add_paragraph("")  # 表格后空行，避免与后续段落粘连
            continue

        # 标题
        if stripped.startswith("### "):
            doc.add_heading(_md_strip_inline(stripped[4:]), level=3)
        elif stripped.startswith("## "):
            doc.add_heading(_md_strip_inline(stripped[3:]), level=2)
        elif stripped.startswith("# "):
            doc.add_heading(_md_strip_inline(stripped[2:]), level=1)
        elif stripped.startswith("---"):
            doc.add_paragraph("─" * 40)
        elif stripped.startswith("> "):
            doc.add_paragraph(_md_strip_inline(stripped[2:]))
        elif stripped.startswith("- ") or stripped.startswith("* "):
            doc.add_paragraph(_md_strip_inline(stripped[2:]), style="List Bullet")
        elif stripped and stripped[0].isdigit() and ". " in stripped[:5]:
            idx = stripped.index(". ")
            doc.add_paragraph(_md_strip_inline(stripped[idx + 2:]), style="List Number")
        elif stripped:
            doc.add_paragraph(_md_strip_inline(stripped))
        # 空行跳过
        i += 1

    buf = io.BytesIO()
    doc.save(buf)
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{base_filename}.docx"'},
    )


# 中文字体（SimHei/微软雅黑）缺失的符号字形 → 安全 ASCII/中文表示。
# 避免 PDF 里出现「方块/乱码」。注意：这些映射仅用于 PDF 纯文本渲染，
# 不影响 Markdown / DOCX 原文。
_PDF_GLYPH_MAP = {
    "\u2713": "[通过]",   # ✓ CHECK MARK
    "\u2714": "[通过]",   # ✔ HEAVY CHECK MARK
    "\u2717": "[未通过]",  # ✗ BALLOT X
    "\u2718": "[未通过]",  # ✘ HEAVY BALLOT X
    "\u26a0": "[!]",      # ⚠ WARNING SIGN
    "\u2605": "[*]",      # ★ BLACK STAR
    "\u2606": "[*]",      # ☆ WHITE STAR
    "\u2192": "->",       # → RIGHTWARDS ARROW
    "\u21d2": "=>",       # ⇒ RIGHTWARDS DOUBLE ARROW
    "\u2b06": "[上]",      # ⬆ UP ARROW
    "\u2b07": "[下]",      # ⬇ DOWN ARROW
    "\u2026": "...",      # … HORIZONTAL ELLIPSIS
    "\ufe0f": "",         # emoji 变体选择符（⚠️ → ⚠）
}


def _pdf_safe_text(text: str, max_chars: int = 100) -> str:
    """pdf 文本安全化：去除不可打印控制符，替换中文字体缺失的符号字形，
    超长行按字符截断；连续无空格长串（URL / 代码）按 40 字符插空格，
    防止 fpdf2 抛 'Not enough horizontal space to render a single character'。"""
    if text is None:
        return ""
    # 替换缺失字形（先做，避免 emoji 变体选择符干扰）
    for src, dst in _PDF_GLYPH_MAP.items():
        if src in text:
            text = text.replace(src, dst)
    # 保留常见标点与中文，剥离控制字符（\x00-\x1f 等）
    safe = "".join(ch for ch in text if ch >= " " or ch in "\n\r\t")
    # 给超过 40 字符的无空格连续串插入空格，便于 word wrap
    out = []
    span = 0
    for ch in safe:
        if ch.isspace():
            span = 0
            out.append(ch)
            continue
        span += 1
        if span > 40:
            out.append(" ")
            span = 1
        out.append(ch)
    safe = "".join(out)
    if len(safe) > max_chars:
        safe = safe[:max_chars] + "..."
    return safe


@heavy_operation
def _md_to_pdf_response(md_content: str, base_filename: str) -> Response:
    """将 Markdown 转为 PDF 并返回下载响应。

    使用 fpdf2 + Windows 系统中文字体（Microsoft YaHei / SimHei）。
    支持：标题（#/##/###）、引用（>）、列表（-/*）、代码块（```）、
    分隔线（---）、以及 Markdown 表格（| a | b |，含 |---| 分隔行）。
    """
    import io
    from fpdf import FPDF
    from fpdf.enums import XPos, YPos

    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=20)
    pdf.add_page()

    # 注册中文字体（Windows 系统字体）。
    # 注意：fpdf2 >= 2.7 已弃用 uni=True 参数，传入反而触发 TTC 中文渲染 bug
    # （multi_cell 抛 "Not enough horizontal space to render a single character"），
    # 故一律不传 uni；优先 simhei.ttf（单 TTF，最稳），再试 msyh.ttc / simsun.ttc。
    font_name = "chinese"
    font_paths = [
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simsun.ttc",
    ]
    font_loaded = False
    for fp in font_paths:
        if os.path.exists(fp):
            try:
                pdf.add_font(font_name, "", fp)
                # 注册粗体（fpdf2 table 表头默认加粗，需 B 样式字体）
                pdf.add_font(font_name, "B", fp)
                font_loaded = True
                break
            except Exception:
                continue
    if not font_loaded:
        # 兜底：用内置字体（不支持中文，但不会崩溃）
        font_name = "Helvetica"

    pdf.set_font(font_name, size=11)

    lines = md_content.split("\n")
    in_code_block = False
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if stripped.startswith("```"):
            in_code_block = not in_code_block
            i += 1
            continue
        if in_code_block:
            pdf.set_font(font_name, size=8)
            # 代码块：超长行按 80 字符截断 + 字符换行（wrapmode=CHAR），
            # 防止 fpdf2 遇到超宽单词抛 "Not enough horizontal space"
            pdf.multi_cell(0, 5, _pdf_safe_text(stripped, 80), wrapmode="CHAR", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_font(font_name, size=11)
            i += 1
            continue

        # Markdown 表格：| ... | 且下一行为 |---| 分隔行
        if stripped.startswith("|") and i + 1 < len(lines) and _md_is_table_separator(lines[i + 1]):
            header = _md_split_table_row(stripped)
            i += 2  # 跳过分隔行
            rows: list[list[str]] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_md_split_table_row(lines[i]))
                i += 1
            _draw_pdf_table(pdf, font_name, header, rows)
            pdf.ln(2)
            continue

        if stripped.startswith("### "):
            pdf.set_font(font_name, size=13)
            pdf.ln(3)
            pdf.multi_cell(0, 7, _pdf_safe_text(_md_strip_inline(stripped[4:])), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_font(font_name, size=11)
        elif stripped.startswith("## "):
            pdf.set_font(font_name, size=15)
            pdf.ln(5)
            pdf.multi_cell(0, 8, _pdf_safe_text(_md_strip_inline(stripped[3:])), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_font(font_name, size=11)
        elif stripped.startswith("# "):
            pdf.set_font(font_name, size=18)
            pdf.ln(8)
            pdf.multi_cell(0, 10, _pdf_safe_text(_md_strip_inline(stripped[2:])), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_font(font_name, size=11)
        elif stripped.startswith("---"):
            pdf.ln(3)
            pdf.multi_cell(0, 5, "=" * 60, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.ln(2)
        elif stripped.startswith("> "):
            pdf.set_font(font_name, size=10)
            pdf.multi_cell(0, 6, _pdf_safe_text(_md_strip_inline(stripped[2:])), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_font(font_name, size=11)
        elif stripped.startswith("- ") or stripped.startswith("* "):
            pdf.multi_cell(0, 6, f"  \u2013 {_pdf_safe_text(_md_strip_inline(stripped[2:]))}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        elif stripped:
            pdf.multi_cell(0, 6, _pdf_safe_text(_md_strip_inline(stripped)), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        else:
            pdf.ln(3)
        i += 1

    buf = io.BytesIO()
    pdf.output(buf)
    return Response(
        content=buf.getvalue(),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{base_filename}.pdf"'},
    )


def _draw_pdf_table(pdf: Any, font_name: str, header: list[str], rows: list[list[str]]) -> None:
    """用 fpdf2 table API 绘制 Markdown 表格。

    列宽按页面有效宽度均分；单元格文本过 _pdf_safe_text 防超宽字符抛异常；
    表头自动加粗（fpdf2 默认 heading 行为）。
    """
    from fpdf import FPDF  # noqa: F401

    ncols = max(len(header), 1)
    # 有效页面宽度均分到各列
    usable = pdf.epw  # effective page width (mm)
    col_widths = tuple(usable / ncols for _ in range(ncols))

    pdf.set_font(font_name, size=9)
    with pdf.table(col_widths=col_widths, text_align="LEFT") as table:
        # 表头行
        head_row = table.row()
        for j in range(ncols):
            head_row.cell(_pdf_safe_text(header[j] if j < len(header) else "", 200))
        # 数据行
        for row in rows:
            data_row = table.row()
            for j in range(ncols):
                cell_text = row[j] if j < len(row) else ""
                data_row.cell(_pdf_safe_text(cell_text, 400))
    pdf.set_font(font_name, size=11)


# ===== 文件上传 =====


@app.post("/api/projects/{project_id}/upload-paper", openapi_extra={"requestBody": {
    "required": True, "content": {"multipart/form-data": {"schema": {
        "type": "object", "required": ["file"], "properties": {
            "file": {"type": "string", "format": "binary"},
            "title": {"type": "string"}, "request_id": {"type": "string", "maxLength": 128}
        }}}}}})
async def upload_paper(project_id: str, request: Request):
    """上传一个或多个文献。

    旧版只接受 1 个文件；现在前端是多选，所以这里按文件循环处理。
    每个文件独立入库、独立失败：第 3 个文件解析失败不会让前 2 个回滚，
    返回值里逐项列出成功与失败，前端据此提示。

    zip 压缩包在这一层展开成成员，每个成员走和直接上传完全相同的链路——
    这样论文身份、幂等指纹、解析失败处理都不用为压缩包写第二套。
    """
    from core.workspace.uploads import UploadService, UploadError
    from starlette.concurrency import run_in_threadpool
    from web.bounded_uploads import receive_upload, read_bounded
    from core.workspace.doc_extract import ExtractError, archive_members
    _require_project(project_id)
    async with receive_upload(request) as (form, files):
        title = form.get("title")
        base_rid = form.get("request_id") or uuid.uuid4().hex
        # 先把所有入参摊平成 (文件名, 字节, 来源说明)，zip 在这里解开。
        jobs, failures = [], []
        for file in files:
            filename = file.filename or "uploaded.txt"
            try:
                raw = await read_bounded(file)
            except HTTPException as exc:
                failures.append({"filename": filename, "detail": exc.detail})
                continue
            if Path(filename).suffix.lower() == ".zip":
                try:
                    members, skipped = archive_members(raw, filename)
                except ExtractError as exc:
                    failures.append({"filename": filename, "detail": str(exc)})
                    continue
                if skipped:
                    logger.info("压缩包 %s 跳过 %d 个条目", filename, len(skipped))
                for member_name, member_raw in members:
                    jobs.append((member_name, member_raw, f"{filename}/{member_name}"))
            else:
                jobs.append((filename, raw, filename))
        if not jobs:
            first = failures[0]["detail"] if failures else "压缩包里没有可导入的文献"
            # 单文件沿用既有约定 400：前端与回执逻辑按 400 判断「这个文件不能用」。
            # 多文件才用 422 表示「整批都没成」——两者的处理分支不同，别混用。
            raise HTTPException(400 if len(failures) <= 1 else 422, first)
        results = []
        for index, (filename, raw, origin) in enumerate(jobs):
            try:
                # 多文件共用一个 base_rid 时，每个文件必须派生独立编号，
                # 否则第二个文件会被当成「同一 request_id 用于不同文件」而拒绝。
                rid = base_rid if len(jobs) == 1 else f"{base_rid}-{index}"
                service = UploadService(_CONFIG.paths.project_db(project_id), project_id)
                result = await run_in_threadpool(
                    service.process, rid, filename, raw, title,
                    lambda capture, paper_id, _raw=raw, _name=filename:
                        _prepare_upload(project_id, _raw, _name, title, capture, paper_id))
                results.append({**result, "origin": origin})
            except (UploadError, HTTPException) as exc:
                detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
                failures.append({"filename": origin, "detail": detail})
        if not results:
            first = failures[0]["detail"] if failures else "上传未成功"
            # 同上：单文件失败是 400（「这个文件不能用」），整批失败才是 422。
            # 多文件重构时这里一度统一成了 422，导致既有前端与测试全部错判。
            raise HTTPException(400 if len(failures) == 1 else 422, first)
        payload = {
            "papers": results,
            "failures": failures,
            "message": _upload_message(results, failures),
        }
        if len(results) == 1 and not failures:
            # 单文件保持与旧版完全一致的响应结构，避免前端/回执逻辑分叉。
            single = {**results[0], **payload}
            single["papers"] = results
            return JSONResponse(status_code=202 if results[0].get("status") == "processing" else 200,
                                content=single)
        return JSONResponse(status_code=207, content=payload)


def _upload_message(results, failures):
    """一句能直接给用户看的汇总，不暴露内部异常类型。"""
    done = len(results)
    if not failures:
        return f"已导入 {done} 个文献。"
    names = "、".join(item["filename"] for item in failures[:3])
    more = f" 等 {len(failures)} 个" if len(failures) > 3 else ""
    return f"成功 {done} 个，{names}{more}未导入。"


@app.get("/api/projects/{project_id}/upload-requests/{request_id}")
def upload_request_state(project_id: str,request_id: str):
    from core.workspace.uploads import UploadService,UploadError
    _require_project(project_id)
    try:
        return UploadService(_CONFIG.paths.project_db(project_id),project_id).status(request_id)
    except UploadError as exc:
        raise HTTPException(exc.code,detail=str(exc)) from exc


def _prepare_upload(project_id, raw, filename, title, store, paper_id):
    try:
        return _prepare_upload_content(project_id, raw, filename, title, store, paper_id)
    except BaseException as exc:
        if re.fullmatch(r"paper_[a-f0-9]{12}", paper_id) and Path(filename).name == filename:
            project_root = _CONFIG.paths.project_dir(project_id).resolve()
            root = (project_root / "uploads").resolve()
            output = root / (paper_id + "_" + filename)
            if root.is_relative_to(project_root):
                for owned in (output.with_suffix(output.suffix + ".part"), output):
                    if owned.resolve().parent == root and owned.is_file():
                        owned.unlink()
        if isinstance(exc, HTTPException):
            from core.workspace.uploads import UploadError
            raise UploadError(str(exc.detail), exc.status_code) from None
        raise


def _prepare_upload_content(project_id,raw,filename,title,store,paper_id):
    """上传一个文献文件，入库为 Paper 实体。

    支持 PDF / Word(.docx) / TXT / Markdown / CSV / RTF。
    PDF 交给 MinerU（无 key 时降级 pypdf）提取结构化内容；其余格式统一走
    doc_extract 转成纯文本再入库。无论哪种，开头节选都不是论文摘要或全文
    核验，reading_scope 会如实说明实际可读范围。
    """
    _require_project(project_id)
    db = _CONFIG.paths.project_db(project_id)
    if not db.is_file():
        raise HTTPException(404, detail="项目数据库不存在，未创建空白数据替代历史项目")
    if filename != Path(filename).name or any(c in filename for c in ("/", "\\", ":")):
        raise HTTPException(400, detail="文件不能包含目录或路径，请重命名后上传")
    ext = Path(filename).suffix.lower()
    from core.workspace.uploads import UPLOAD_SUFFIXES
    if ext not in UPLOAD_SUFFIXES:
        raise HTTPException(400, detail=f"不支持的文件类型: {ext or '无扩展名'}")
    if not raw:
        raise HTTPException(400, detail="文件为空，请选择包含正文的文件")
    text_content = ""
    if ext in (".txt", ".md", ".csv", ".docx", ".rtf"):
        # 这些格式都能直接抽成纯文本；抽不出来就明确报错，不落一个空论文。
        from core.workspace.doc_extract import ExtractError, extract_text
        try:
            text_content = extract_text(raw, filename)
        except ExtractError as exc:
            raise HTTPException(exc.code, detail=str(exc)) from exc
    elif ext == ".doc":
        # 老 .doc 是 OLE 二进制，没有可靠的纯 Python 解析器，猜出来的多是乱码。
        from core.workspace.doc_extract import ExtractError, extract_text
        try:
            text_content = extract_text(raw, filename)
        except ExtractError as exc:
            raise HTTPException(exc.code, detail=str(exc)) from exc
    abstract = ""
    pdf_path = None
    parse_mode = "none"
    sections_count = 0
    figures_count = 0
    mineru_doc = None
    parse_error = None

    if ext == ".pdf":
        # PDF：保存到项目目录，调用 MinerU 解析结构化内容（推荐工具）
        project_root = _CONFIG.paths.project_dir(project_id).resolve()
        upload_dir = project_root / "uploads"
        if not upload_dir.resolve().is_relative_to(project_root):
            raise HTTPException(400, "上传目录不在当前项目内，未保存文件")
        upload_dir.mkdir(parents=True, exist_ok=True)
        # A new upload must not overwrite the file backing an older paper.
        pdf_path = upload_dir / (paper_id + "_" + filename)
        pending_path = pdf_path.with_suffix(pdf_path.suffix+".part")
        with pending_path.open("wb") as pending_file:
            pending_file.write(raw)
            pending_file.flush()
            os.fsync(pending_file.fileno())
        os.replace(pending_path,pdf_path)

        # MinerU 解析（无 API key 时降级到 pypdf fallback）
        from core.tools import parse_pdf_with_mineru, mineru_is_available
        from core.tools.mineru_parse import parse_pdf_locally
        try:
            parse = parse_pdf_with_mineru if mineru_is_available() else parse_pdf_locally
            mineru_doc = parse(pdf_path)
            parse_mode = mineru_doc.mode
            sections_count = len(mineru_doc.sections)
            figures_count = len(mineru_doc.figures)
            abstract = (mineru_doc.full_text or "").lstrip()[:2000]
            store.save_kv(f"mineru_{paper_id}", {
                "title": mineru_doc.title,
                "sections_count": sections_count,
                "figures_count": figures_count,
                "tables_count": len(mineru_doc.tables),
                "equations_count": len(mineru_doc.equations),
                "references_count": len(mineru_doc.references),
                "mode": parse_mode,
                "sections": [
                    {"heading": s.heading, "level": s.level, "page": s.page}
                    for s in mineru_doc.sections[:30]
                ],
            })
            if mineru_doc.title and not title:
                title = mineru_doc.title
        except Exception:
            parse_error = "PDF 未能解析为可用正文"

    elif text_content:
        # Word / 纯文本 / RTF：正文已经抽好，开头节选只用于身份识别。
        parse_mode = "text" if ext in (".txt", ".md", ".csv") else "docx"
        abstract = text_content[:5000]
        # 把 Word/RTF 原件也存下来。不存的话 pdf_path 为空，「打开原文」
        # 和「通读这篇论文」对这个文献就整个不可用——用户看不出为什么
        # 别的论文能通读、Word 的不行。原件在，至少能下载回原文核对。
        if ext in (".docx", ".rtf"):
            project_root = _CONFIG.paths.project_dir(project_id).resolve()
            upload_dir = project_root / "uploads"
            if upload_dir.resolve().is_relative_to(project_root):
                upload_dir.mkdir(parents=True, exist_ok=True)
                original_path = upload_dir / (paper_id + "_" + filename)
                pending = original_path.with_suffix(original_path.suffix + ".part")
                with pending.open("wb") as handle:
                    handle.write(raw)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(pending, original_path)
                pdf_path = original_path

    if ext == ".pdf" and (parse_error or not abstract.strip()):
        from io import BytesIO
        from pypdf import PdfReader
        try:
            valid_pdf = PdfReader(BytesIO(raw))
            if not valid_pdf.pages:
                raise ValueError("empty PDF")
        except Exception:
            raise HTTPException(422, "文件不是可打开的 PDF，未入库。") from None
        parse_mode = "unreadable"
        parse_error = "原 PDF 已保存，尚未取得可读正文；可查看原文并手动补录身份，正文问答需要可读文本。"
        abstract = ""
        mineru_doc = None

    from core.knowledge import Paper
    # 清理文件名/标题中可能残留的前端 HTML 标签
    clean_title = re.sub(r"<[^>]+>", "", (title or filename or "untitled")).strip()
    paper = Paper(
        paper_id=paper_id,
        title=clean_title,
        authors=[],
        abstract=abstract,
        url=None,
        pdf_path=str(pdf_path) if pdf_path else None,
        source_stage="upload",
        metadata={
            "original_filename": filename,
            "parse_mode": parse_mode,
            "parse_error": parse_error,
            "text_origin": "body_opening",
            "chunk_origin": "body",
            "pages_without_text": getattr(mineru_doc, "parse_meta", {}).get("pages_without_text"),
            "reading_scope": (
                "用户上传文本：已保存正文片段，展示为开头节选，不等于论文摘要或已核验全文"
                if text_content and ext in (".txt", ".md", ".csv") else
                "用户上传 Word/RTF：已抽出正文并按段落切片，表格按行拼接；未做版式还原"
                if text_content else
                "PDF 提取片段：未确认全文完整性" if abstract else "仅元信息；未读取正文"
            ),
        },
    )
    store.save_paper(paper)

    # 审计轨迹：上传文献也写一条 evidence_log（source=manual），
    # 使「审计轨迹」能覆盖所有论文来源（上传/补录/检索），避免统计口径误解。
    try:
        store.log_evidence({
            "subquery": "文献上传",
            "source": "manual",
            "paper_id": paper_id,
            "title": clean_title,
            "external_id": "",
            "evidence_score": 0.0,
            "snippet": (abstract or "")[:300],
            "match_type": "manual_upload",
        })
    except Exception as e:  # noqa: BLE001
        logger.warning("上传证据链落库失败: %s", e)

    from core.knowledge import PaperChunk
    from core.knowledge.paper_text import section_chunks, text_windows

    # 结构化切块优先。MinerU 已经把正文按「标题 / 段落 / 表格 / 公式」的
    # 顺序解析出来了（``mineru_doc.blocks``），按结构切才能让章节标题落在
    # 片段首行、让表格整块不被切开——这两件事直接决定「论文的方法怎样
    # 工作」「表 2 比 BM25 高多少」这类问题能不能检索到东西。
    #
    # 没有块流时（纯文本上传、以及任何只返回 sections 的旧解析器/测试替身）
    # 退回等长窗口，行为与改动前完全一致。
    blocks = getattr(mineru_doc, "blocks", None) or []
    paper_chunks = []
    if blocks:
        total_chars = sum(
            len(block.get("text") or "") for block in blocks if isinstance(block, dict)
        )
        if ext == ".pdf" and total_chars > 2_000_000:
            raise HTTPException(422, "PDF 提取正文超过 200 万字符，未入库，请分文件后重试。")
        for piece, page, _heading in section_chunks(blocks):
            # 章节名已经写进 piece 的首行（见 section_chunks），这里不再
            # 单独存 —— PaperChunk 没有 section 字段，而检索侧读的就是首行。
            index = len(paper_chunks)
            paper_chunks.append(PaperChunk(
                chunk_id=f"{paper_id}_c{index}", paper_id=paper_id,
                chunk_index=index, text=piece, page=page))
    else:
        if text_content:
            segments = [(text_content, None)]
        elif mineru_doc and mineru_doc.sections and parse_mode != "local":
            # Local text-layer fallback gives one physical PDF page per section.
            segments = [(sec.text, sec.page if parse_mode=="fallback" else None)
                        for sec in mineru_doc.sections if sec.text and sec.text.strip()]
        else:
            segments = [(mineru_doc.full_text, None)] if mineru_doc else []
        if not segments and mineru_doc and mineru_doc.full_text:
            segments = [(mineru_doc.full_text, None)] if mineru_doc else []
        if ext == ".pdf" and sum(len(part) for part,_ in segments)>2_000_000:
            raise HTTPException(422, "PDF 提取正文超过 200 万字符，未入库，请分文件后重试。")
        for part,page in segments:
            for start,end in text_windows(part,1600,180):
                index=len(paper_chunks)
                paper_chunks.append(PaperChunk(chunk_id=f"{paper_id}_c{index}",paper_id=paper_id,
                                               chunk_index=index,text=part[start:end],page=page))
    store.save_paper_chunks(paper_chunks)

    return {
        "paper_id": paper_id,
        "title": paper.title,
        "filename": filename,
        "chunks": len(paper_chunks),
        "parse_mode": parse_mode,
        "sections_count": sections_count,
        "figures_count": figures_count,
        "reading_scope": paper.metadata["reading_scope"],
        "parse_error": parse_error,
        "message": parse_error or "文献上传成功，可基于已保存片段讨论",
    }


@app.post("/api/projects/{project_id}/upload-topic", openapi_extra={"requestBody": {
    "required": True, "content": {"multipart/form-data": {"schema": {
        "type": "object", "required": ["file"],
        "properties": {"file": {"type": "string", "format": "binary"}}
    }}}}})
async def upload_topic(project_id: str, request: Request):
    from web.bounded_uploads import receive_upload, read_bounded
    state = _require_project(project_id)
    async with receive_upload(request) as (form, files):
        # 主题描述是一个整体，多份会互相覆盖，所以这里只接受一个文件。
        if len(files) != 1:
            raise HTTPException(400, "主题描述请只选择一个文件；多份主题会互相覆盖。")
        file = files[0]
        with RESOURCES.acquire():
            if Path(file.filename or "").suffix.lower() not in (".txt", ".md"):
                raise HTTPException(400, "主题文件仅支持 .txt 或 .md")
            raw = await read_bounded(file)
            try:
                text = raw.decode("utf-8-sig").strip()
            except UnicodeDecodeError:
                raise HTTPException(400, "主题文件不是有效 UTF-8，请转换编码后重试") from None
            if not text:
                raise HTTPException(400, "文件内容为空")
            state.topic = text
            return {"project_id": project_id, "topic": text, "message": "主题已更新"}


# ===== 辅助 =====


def _artifact_manager(project_id: str, *, read_only=False):
    """构造项目级 ArtifactManager（元数据 store + 内容文件 store）。

    此前多处 ArtifactManager(db_path) 少传 content_store，一调用就 TypeError
    被 except 吞掉，导致方法文档/论文稿永远显示「暂无」。
    """
    from core.artifacts import ArtifactContentStore, ArtifactManager
    store = KnowledgeStore(_CONFIG.paths.project_db(project_id),read_only=read_only)
    content_store = ArtifactContentStore(_CONFIG.paths.project_artifacts(project_id), read_only=read_only)
    return ArtifactManager(store, content_store)


def _require_project(project_id: str) -> ProjectState:
    _check_owner(project_id)
    with _LOCK:
        if project_id not in _PROJECTS and re.fullmatch(r"[A-Za-z0-9_-]{1,120}", project_id):
            if _CONFIG.paths.project_db(project_id).is_file():
                _scan_existing_projects()
        state = _PROJECTS.get(project_id)
    if state is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"项目不存在: {project_id}"
                "。请核对项目编号及当前服务的数据目录；不要通过新建项目覆盖原项目。"
            ),
        )
    if not _CONFIG.paths.project_db(project_id).is_file():
        raise HTTPException(404,"项目数据库不存在，未创建空白数据替代历史项目")
    return state


# ===== 静态资源 =====


from web.workspace_api import build_workspace_router  # noqa: E402
from web.conversation_home_api import build_home_router  # noqa: E402
from web.project_exports_api import build_exports_router  # noqa: E402


def _register_conversation_project(pid, topic, domain, created_at):
    if _needs_login():
        _ACCOUNT_STORE.claim_new(pid, _active_user())
        cloud_sync.record_project(pid, _active_user(), topic)
    with _LOCK:
        if pid not in _PROJECTS:
            store = KnowledgeStore(_CONFIG.paths.project_db(pid),read_only=True)
            _PROJECTS[pid] = ProjectState(project_id=pid,topic=store.get_kv("research.topic",topic),domain=store.get_kv("project.domain",domain),created_at=created_at,
                                          display_name=store.get_kv("project.display_name",topic))


app.include_router(build_home_router(lambda:_CONFIG,_require_project,_register_conversation_project,
                                     owner_id=lambda: _active_user() if _needs_login() else None))
app.include_router(build_exports_router(lambda:_CONFIG, _require_project,
    lambda state:_workspace_workflow(state,include_materials=True), download_artifact,
    _make_download, _md_to_docx_response, _md_to_pdf_response))

def _chat_billing_meter(project_id: str):
    """给某个项目的聊天链路构造一个「整轮结算」回调。

    为什么在 web 层接线而不是让 conversations.py 自己去记账：
    ``ConversationService`` 是纯业务对象，测试、批处理、离线工具都在构造它；
    让它去碰账号库和用户身份，那些地方全得跟着准备一套假的账号环境。
    这里返回 None 时（本机免登录 / 公开模式）整条计费链路自动不生效。

    每次调用都重新读余额、重新判断计费模式，而不是把状态缓存起来：
    用户可能在对话中途换了模型接口或移除了密钥，缓存会让计数口径过期。
    """
    if not _needs_login():
        # local / public 模式没有账号体系，也就没有科研点可扣。
        return None

    # 用户身份在这里（请求线程内）就取出来钉住，而不是在 meter 里再调
    # _active_user()。聊天生成会转到后台线程执行，虽然那里复制了 context、
    # ContextVar 多半还在，但依赖「线程上下文有没有被正确传递」这件事太脆：
    # 一旦哪次改动换了执行方式，记账就会静默记到别人头上或记不上。
    user_id = _active_user()
    if not user_id:
        return None
    model_id = _current_request_model() or None

    def meter(conversation_id: str, request_id: str):
        from core.llm import billing

        return billing.meter_turn(
            store=_ACCOUNT_STORE,
            user_id=user_id,
            config=_CONFIG,
            db_path=_CONFIG.paths.project_db(project_id),
            project_id=project_id,
            # operation_id 与 conversations._complete_attempt 里 AuditScope 的
            # 命名保持一致，否则汇总不到这一轮的调用记录。
            operation_id=f"chat:{conversation_id}:{request_id}",
            model_id=model_id,
        )

    return meter


def _current_request_model() -> str:
    """本次 HTTP 请求里用户选的模型（中间件已写进 ContextVar）。"""
    try:
        from core.llm.registry import REQUEST_MODEL

        return (REQUEST_MODEL.get() or "").strip()
    except Exception:  # noqa: BLE001 - 拿不到就按默认模型算
        return ""


app.include_router(build_workspace_router(
    _CONFIG, _require_project,
    workflow_provider=lambda state: _workspace_workflow(state, include_materials=True),
    billing_meter=_chat_billing_meter,
))
from web.conversation_move_api import build_move_router
app.include_router(build_move_router(lambda:_CONFIG,_require_project,_check_owner,_active_user,_LOCK))

class _LoginBody(BaseModel):
    email: str = AuthField(min_length=3, max_length=254)
    password: str = AuthField(min_length=1, max_length=256)


class _LocalRegisterBody(BaseModel):
    """本机注册（accounts 模式）：只设密码，不涉及验证码。

    名字必须和 cloud 版 ``_RegisterBody`` 分开。这两个类原先同名，
    后定义的带 verification_id / code 的版本把前一个覆盖了，于是
    /api/auth/register-local 也要求验证码——而 accounts 模式根本没有
    发码通道，本机注册等于彻底不可用。
    """

    model_config = {"extra": "forbid"}
    email: str = AuthField(min_length=3, max_length=254)
    password: str = AuthField(min_length=8, max_length=256)
    confirm_password: str = AuthField(min_length=8, max_length=256)


def _registration_allowed(request: Request) -> bool:
    return (_AUTH_MODE == "accounts" and os.environ.get("SRA_ALLOW_LOCAL_REGISTRATION") == "1"
            and request.client is not None and request.client.host in {"127.0.0.1","::1","testclient"}
            and request.url.hostname in {"127.0.0.1","::1","localhost","testserver"})


@app.get("/api/auth/options")
def auth_options(request: Request):
    return {"mode":_AUTH_MODE,"registration_enabled":_registration_allowed(request),
            "min_password_length":MIN_PASSWORD_LENGTH,"max_password_length":MAX_PASSWORD_LENGTH,
            "email_verification_required":False,
            # cloud 模式用邮箱验证码登录，前端据此显示「获取验证码」入口
            "email_code_login": _AUTH_MODE == "cloud" and cloud_auth.configured()}


# ===== cloud 模式：邮箱验证码登录 =====

class _SendCodeBody(BaseModel):
    model_config = {"extra": "forbid"}
    email: str = AuthField(min_length=3, max_length=254)
    # login：注册/验证码登录；reset：忘记密码。云端按用途区分邮件与校验口径。
    purpose: str = AuthField(default="login", max_length=16)


class _PasswordLoginBody(BaseModel):
    """登录：邮箱 + 密码。"""

    model_config = {"extra": "forbid"}
    email: str = AuthField(min_length=3, max_length=254)
    password: str = AuthField(min_length=1, max_length=256)


class _RegisterBody(BaseModel):
    """注册：验证码证明邮箱归属，同时设置密码，成功后直接登录。"""

    model_config = {"extra": "forbid"}
    email: str = AuthField(min_length=3, max_length=254)
    verification_id: str = AuthField(min_length=8, max_length=4096)
    code: str = AuthField(min_length=4, max_length=12)
    password: str = AuthField(min_length=1, max_length=256)
    confirm_password: str = AuthField(min_length=1, max_length=256)


class _ResetBody(BaseModel):
    """忘记密码：验证码换新密码，成功后自动登录。"""

    model_config = {"extra": "forbid"}
    email: str = AuthField(min_length=3, max_length=254)
    verification_id: str = AuthField(min_length=8, max_length=4096)
    code: str = AuthField(min_length=4, max_length=12)
    password: str = AuthField(min_length=1, max_length=256)
    confirm_password: str = AuthField(min_length=1, max_length=256)


class _CloudLoginBody(BaseModel):
    """旧版「验证码即登录」的请求体。

    这个类定义曾经丢失，只剩下面那个路由还在引用它：FastAPI 到注册路由时
    才去解析注解，注解里的名字不存在 → 整个应用在导入阶段就抛
    ``PydanticUserError``，所有测试和线上启动都会挂。补回定义是必须的。
    """

    model_config = {"extra": "forbid"}
    email: str = AuthField(min_length=3, max_length=254)
    verification_id: str = AuthField(min_length=8, max_length=4096)
    code: str = AuthField(min_length=4, max_length=12)
    password: str = AuthField(min_length=1, max_length=256)
    confirm_password: str = AuthField(min_length=1, max_length=256)
    # 兼容旧客户端：True 表示老用户、False 表示新用户、None 表示让服务端判定
    existing_user: bool | None = None


def _cloud_gate() -> None:
    if _AUTH_MODE != "cloud":
        raise HTTPException(404, "Not Found")
    if not cloud_auth.configured():
        raise HTTPException(503, "云端登录尚未配置完成，请稍后重试")


def _same_origin(request: Request) -> bool:
    """同源校验。

    部署在反向代理后面时情况比本地复杂得多：
    - ``Host`` 可能被代理改写成内网名（如 127.0.0.1:3000），拿它跟浏览器的
      Origin 比一定对不上，会把正常用户挡在门外；
    - 代理通常会用 ``X-Forwarded-Host`` 保留原始域名，这才是可信依据。

    因此依次比对 Host、X-Forwarded-Host 与显式配置的
    ``SRA_PUBLIC_ORIGIN``，任一命中即视为同站。
    端口不参与比较：代理可能改写甚至删掉端口，域名相同才是关键。
    """
    origin = request.headers.get("origin")
    if not origin:
        return True  # 非浏览器发起（如健康检查），交给后续会话校验
    from urllib.parse import urlsplit

    try:
        origin_host = (urlsplit(origin).hostname or "").strip().lower()
    except ValueError:
        return False
    if not origin_host:
        return False

    candidates: list[str] = []
    for raw in (
        request.headers.get("x-forwarded-host", ""),
        request.headers.get("host", ""),
        os.environ.get("SRA_PUBLIC_ORIGIN", ""),
    ):
        if not raw:
            continue
        # x-forwarded-host 可能是 "a.com, b.com" 或带协议的整条 URL
        for part in raw.split(","):
            part = part.strip()
            if not part:
                continue
            if "://" in part:
                try:
                    part = urlsplit(part).hostname or ""
                except ValueError:
                    continue
            candidates.append(part.split(":", 1)[0].strip().lower())

    return origin_host in {c for c in candidates if c}


@app.post("/api/auth/send-code")
def auth_send_code(body: _SendCodeBody, request: Request):
    """发送邮箱验证码。返回是否需要新密码注册。

    两种环境合流到这一个端点：cloud 走云端发真邮件，accounts（本机）没有
    邮件通道，改为把码**直接回给前端显示**。

    为什么本机也要走验证码这一步，而不是像原先那样整行隐藏、提交空字段：
    隐藏掉等于本机永远走不到「发码 → 错码 → 过期 → 重发」这些分支，注册
    流程只有等真上线才会被验证。合流之后两边跑的是同一套校验代码，区别
    只在码的来源；本机改注册逻辑时不会因为「少走了一条路」而漏测。
    """
    if _AUTH_MODE == "accounts":
        return _send_local_code(body, request)
    _cloud_gate()
    if not _same_origin(request):
        raise HTTPException(403, "跨站请求已拒绝")
    try:
        email = normalize_email(body.email)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    remote = request.client.host if request.client else "unknown"
    if not _ACCOUNT_STORE.allow_code_attempt(remote):
        raise HTTPException(429, "验证码发送过于频繁，请 1 分钟后再试",
                            headers={"Retry-After": "60"})
    if not _ACCOUNT_STORE.allow_code_for_email(email):
        raise HTTPException(429, "该邮箱刚刚发过验证码，请 1 分钟后再试",
                            headers={"Retry-After": "60"})
    try:
        verification_id, existing = cloud_auth.send_code(email)
    except cloud_auth.CloudAuthError as exc:
        raise HTTPException(exc.status, exc.message) from None
    return {"verification_id": verification_id, "existing_user": existing,
            "message": "验证码已发送，请查收邮箱。" if not existing
                       else "验证码已发送。该邮箱已注册，登录即可。"}


def _send_local_code(body, request: Request):
    """本机（accounts 模式）签发验证码：不投递，直接回给前端。

    三个安全前提，缺一不可：
      1. 只在 accounts 模式生效——cloud 模式必须走真邮件，否则线上会出现
         「验证码直接显示在页面上」这种任何人都能注册的洞。
      2. 必须允许本机注册（SRA_ALLOW_LOCAL_REGISTRATION=1 且来源在回环）,
         否则等于把发码能力开给整个内网。
      3. 同邮箱/同来源限流照旧，避免被当成枚举邮箱的工具。
    """
    if _AUTH_MODE != "accounts":
        raise HTTPException(404, "Not Found")
    if not _registration_allowed(request):
        raise HTTPException(403, "当前环境未开放自助注册，请让管理员开通账号。")
    if not _same_origin(request):
        raise HTTPException(403, "跨站请求已拒绝")
    try:
        email = normalize_email(body.email)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    remote = request.client.host if request.client else "unknown"
    if not _ACCOUNT_STORE.allow_code_attempt(remote):
        raise HTTPException(429, "验证码发送过于频繁，请 1 分钟后再试",
                            headers={"Retry-After": "60"})
    if not _ACCOUNT_STORE.allow_code_for_email(email):
        raise HTTPException(429, "该邮箱刚刚发过验证码，请 1 分钟后再试",
                            headers={"Retry-After": "60"})
    # 邮箱已经存在时提前告知，和云端「也发码但提示已注册」的口径一致：
    # 本机没有账号枚举顾虑，直接说清楚能省用户一整趟流程。
    existing = _ACCOUNT_STORE.cloud_user(email) is not None
    verification_id, code = _ACCOUNT_STORE.issue_local_code(email, "login")
    logger.info("本机验证码已签发 email=%s id=%s", email, verification_id)
    return {"verification_id": verification_id, "existing_user": existing,
            # 明文 code 只在这一条响应里出现。前端必须显示它——本机没有邮件，
            # 不显示就没人知道这串数字是什么。
            "code": code,
            "message": "该邮箱已注册，可切回上一栏直接添加。" if existing
                       else "本机验证码已生成，请填入下方输入框。"}


@app.post("/api/auth/send-reset-code")
def auth_send_reset_code(body: _SendCodeBody, request: Request):
    """忘记密码：发一封用途为 PASSWORD_RESET 的验证码。"""
    _cloud_gate()
    if not _same_origin(request):
        raise HTTPException(403, "跨站请求已拒绝")
    try:
        email = normalize_email(body.email)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    remote = request.client.host if request.client else "unknown"
    if not _ACCOUNT_STORE.allow_code_attempt(remote):
        raise HTTPException(429, "验证码发送过于频繁，请 1 分钟后再试",
                            headers={"Retry-After": "60"})
    if not _ACCOUNT_STORE.allow_code_for_email(email):
        raise HTTPException(429, "该邮箱刚刚发过验证码，请 1 分钟后再试",
                            headers={"Retry-After": "60"})
    try:
        verification_id, existing = cloud_auth.send_reset_code(email)
    except cloud_auth.CloudAuthError as exc:
        raise HTTPException(exc.status, exc.message) from None
    if not existing:
        # send_reset_code 只在成功拿到 verification_id 时才走到这里，
        # existing=False 说明上游收下了请求但这个邮箱没注册过。
        return {"verification_id": verification_id, "existing_user": False,
                "message": "该邮箱还没有注册，请切换到「立即注册」。"}
    return {"verification_id": verification_id, "existing_user": True,
            "message": "验证码已发送，请查收邮箱后设置新密码。"}


def _cloud_account(session, email: str) -> dict:
    """把云端会话落成本地账号、发放初始科研点、镜像到云数据库。

    只做「账号数据」这一层，**不碰 cookie**——下发会话有三种收尾方式
    （登录页登录、登录页注册、设置内注册），cookie 那一步各不相同：
    后两种还要把原来的账号压进切换列表，混在一起写会让这个函数
    同时关心数据和多账号状态。
    """
    try:
        local_user = _ACCOUNT_STORE.upsert_cloud_user(session.user.user_id, email)
    except ValueError as exc:
        raise HTTPException(403, str(exc)) from None
    if local_user["disabled"]:
        raise HTTPException(403, "该账号已被停用")
    # 管理员引导：云端模式下本地账号库是空的，谁都没有 is_admin，
    # 管理后台就永远进不去。这里按配置的邮箱补一次，幂等——
    # 已经是的不会重复写，取消授权的也只在下次登录时按配置重授，
    # 所以线上要撤权应当改 SRA_ADMIN_EMAILS 而不是只点按钮。
    try:
        _apply_admin_emails(local_user["id"], local_user["email"])
    except Exception:  # noqa: BLE001 - 授管理员失败不该阻断登录
        logger.warning("管理员引导失败 user=%s", local_user["id"], exc_info=True)
    # 新用户在这里就拿到初始科研点，进站即可用，不必等第一次调用才发放。
    try:
        _ACCOUNT_STORE.ensure_credits(local_user["id"], _CONFIG.llm.initial_credits)
    except Exception:  # noqa: BLE001 - 发点失败不该阻断登录
        logger.warning("初始科研点发放失败 user=%s", local_user["id"], exc_info=True)
    # 账号镜像到云数据库；失败只记日志，不影响本次登录。
    cloud_sync.upsert_account(local_user["id"], local_user["email"])
    return local_user


def _establish_cloud_session(session, email: str, response: Response) -> dict:
    """把云端会话落到本地并下发 cookie。登录/注册/重置三处共用。"""
    local_user = _cloud_account(session, email)
    local_token, csrf = _ACCOUNT_STORE.open_session(local_user["id"])
    response.set_cookie("sra_session", local_token, max_age=SESSION_SECONDS,
                        httponly=True, secure=True, samesite="lax", path="/")
    return {"user": {"id": local_user["id"], "email": local_user["email"],
                     "email_verified": True},
            "csrf_token": csrf}


@app.post("/api/auth/login-password")
def auth_login_password(body: _PasswordLoginBody, request: Request, response: Response):
    """登录页：邮箱 + 密码。密码校验完全交给云端，本地不接触密码材料。"""
    _cloud_gate()
    if not _same_origin(request):
        raise HTTPException(403, "跨站请求已拒绝")
    try:
        email = normalize_email(body.email)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    remote = request.client.host if request.client else "unknown"
    if not _ACCOUNT_STORE.allow_login_attempt(remote, email):
        raise HTTPException(429, "登录尝试过于频繁，请 15 分钟后再试",
                            headers={"Retry-After": "900"})
    try:
        session = cloud_auth.sign_in_with_password(email, body.password)
    except cloud_auth.CloudAuthError as exc:
        raise HTTPException(exc.status, exc.message) from None
    return _establish_cloud_session(session, email, response)


@app.post("/api/auth/register", status_code=201)
async def auth_register_cloud(request: Request, response: Response):
    """注册。两种模式共用一个 URL，按模式决定体字段与校验方式。

    - cloud：验证码证明邮箱归属 + 设置密码，建号后直接登录。
    - accounts：本机注册，只有邮箱和密码（本地没有发码通道）。
      **不能要求验证码**——本地压根发不出码，等于把注册入口焊死。
      注册完不自动建会话，按原契约让用户用刚设的密码登录。

    为什么合并成一个端点：早期只有 accounts 模式时 ``/api/auth/register``
    就是本机注册；接入云端后它被改成 cloud 专用，本机注册另起名
    ``/api/auth/register-local``，但前端和既有测试都还在打 ``/register``。
    结果是本地注册整条链路 404/422。URL 是外部契约，这里按模式分流，
    而不是让调用方去猜该打哪个地址。
    """
    # 两种模式字段不同，所以不用 FastAPI 的自动 body 绑定（union 会解析错），
    # 这里自己取 JSON 再按模式选模型校验。
    try:
        raw = await request.json()
    except Exception:  # noqa: BLE001 - 非法 JSON 与空体都按参数错误处理
        raise HTTPException(422, "请求体格式不正确") from None
    if not isinstance(raw, dict):
        raise HTTPException(422, "请求体格式不正确")
    if _AUTH_MODE == "accounts":
        try:
            local_body = _LocalRegisterBody.model_validate(raw)
        except ValidationError as exc:
            raise HTTPException(422, _register_error(exc)) from None
        return _register_local_account(local_body, request)
    _cloud_gate()
    try:
        body = _RegisterBody.model_validate(raw)
    except ValidationError as exc:
        raise HTTPException(422, _register_error(exc)) from None
    if not _same_origin(request):
        raise HTTPException(403, "跨站请求已拒绝")
    try:
        email = normalize_email(body.email)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    if body.password != body.confirm_password:
        raise HTTPException(422, "两次密码不一致，请重新核对")
    try:
        validate_password(body.password)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    try:
        token = cloud_auth.verify_code(body.verification_id, body.code)
        session = cloud_auth.sign_up(email, token, body.password)
    except cloud_auth.CloudAuthError as exc:
        raise HTTPException(exc.status, exc.message) from None
    return _establish_cloud_session(session, email, response)


@app.post("/api/auth/reset-password")
def auth_reset_password(body: _ResetBody, request: Request, response: Response):
    """忘记密码：验证码换新密码，改完直接登录。"""
    _cloud_gate()
    if not _same_origin(request):
        raise HTTPException(403, "跨站请求已拒绝")
    try:
        email = normalize_email(body.email)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    if body.password != body.confirm_password:
        raise HTTPException(422, "两次密码不一致，请重新核对")
    try:
        validate_password(body.password)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    try:
        token = cloud_auth.verify_code(body.verification_id, body.code)
        session = cloud_auth.reset_password(email, token, body.password)
    except cloud_auth.CloudAuthError as exc:
        raise HTTPException(exc.status, exc.message) from None
    return _establish_cloud_session(session, email, response)


@app.post("/api/auth/cloud-login")
def auth_cloud_login(body: _CloudLoginBody, request: Request, response: Response):
    """旧版"验证码即登录"入口，保留兼容；新前端走 login-password / register。

    cloud 模式下它等价于"验证码登录"，供已登录过、只是忘了密码前的过渡使用。
    """
    _cloud_gate()
    if not _same_origin(request):
        raise HTTPException(403, "跨站请求已拒绝")
    try:
        email = normalize_email(body.email)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    if body.password != body.confirm_password:
        raise HTTPException(422, "两次密码不一致，请重新核对")
    try:
        token = cloud_auth.verify_code(body.verification_id, body.code)
        existing = body.existing_user
        if existing:
            session = cloud_auth.sign_in(email, token)
        elif existing is False:
            validate_password(body.password)
            session = cloud_auth.sign_up(email, token, body.password)
        else:
            local = _ACCOUNT_STORE.cloud_user(email)
            if local is not None and not local["disabled"]:
                session = cloud_auth.sign_in(email, token)
            else:
                validate_password(body.password)
                session = cloud_auth.sign_up(email, token, body.password)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except cloud_auth.CloudAuthError as exc:
        raise HTTPException(exc.status, exc.message) from None
    return _establish_cloud_session(session, email, response)


def _register_error(exc: ValidationError) -> str:
    """把 pydantic 校验错误压成一句人话。

    绝不回显输入值：注册请求体里有明文密码，Pydantic 默认错误结构
    会把 input 原样带出来，直接透传到前端等于把密码打在响应里。
    既有测试也明确断言过「响应里不能出现密码」。
    """
    errors = exc.errors()
    if not errors:
        return "提交的信息不完整"
    first = errors[0]
    field = ".".join(str(p) for p in first.get("loc", ()) if p != "body") or "字段"
    kind = first.get("type", "")
    if kind == "missing":
        return f"缺少必填项：{field}"
    if kind in {"string_too_short", "too_short"}:
        return f"{field} 太短，请检查后重试"
    if kind in {"string_too_long", "too_long"}:
        return f"{field} 太长，请检查后重试"
    if kind == "extra_forbidden":
        return f"不支持的字段：{field}"
    return f"{field} 格式不正确"


def _register_local_account(body, request: Request):
    """accounts 模式的本机注册实现，供 /register 与 /register-local 共用。"""
    if not _registration_allowed(request):
        raise HTTPException(404,"Not Found")
    remote = request.client.host if request.client else "unknown"
    if not _ACCOUNT_STORE.allow_registration_attempt(remote):
        raise HTTPException(429,"注册尝试过于频繁，请 15 分钟后再试",headers={"Retry-After":"900"})
    # 两种模式共用端点后，body 可能是 cloud 版（带 verification_id / code）。
    # 本机注册不碰验证码，只取需要的三个字段。
    email = getattr(body, "email", "")
    password = getattr(body, "password", "")
    confirm = getattr(body, "confirm_password", "")
    if password != confirm:
        raise HTTPException(422,"两次密码不一致，请重新核对")
    try:
        _ACCOUNT_STORE.create_user(email, password)
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from None
    except sqlite3.IntegrityError:
        raise HTTPException(409,"该邮箱暂时无法注册，请核对或使用已有账号登录") from None
    return {"created":True,"email_verified":False,"message":"注册成功，邮箱尚未验证。请使用刚设置的密码登录。"}


@app.post("/api/auth/register-local", status_code=201)
def auth_register_local(body: _LocalRegisterBody, request: Request):
    """accounts 模式本机注册的历史别名。

    新前端统一打 /api/auth/register，这个地址保留是因为已发出的页面
    （以及离线校验过的旧版本）可能还在用它，删掉会让那些标签页突然报错。
    """
    return _register_local_account(body, request)


def _auth_view(row):
    return {"user": {"id": row["id"], "email": row["email"],
                     "email_verified": bool(row["email_verified"]),
                     # 前端据此决定是否显示管理入口。真正的权限判定在服务端，
                     # 这里只是别让普通用户看到点不动的按钮。
                     "is_admin": _ACCOUNT_STORE.is_admin(row["id"])},
            "csrf_token": row["csrf_token"]}


@app.get("/api/auth/me")
def auth_me(request: Request):
    if _AUTH_MODE in {"local", "public"}:
        return {"mode": _AUTH_MODE}
    row = _ACCOUNT_STORE.session(request.cookies.get("sra_session"))
    if row is None:
        raise HTTPException(401, "请登录")
    return _auth_view(row)


# ===== 科研点与模型 =====

class _ChatBody(BaseModel):
    """一次带计费的模型对话。"""

    model_config = {"extra": "forbid"}
    prompt: str = AuthField(min_length=1, max_length=200_000)
    model: str = AuthField(default="", max_length=120)
    system: str = AuthField(default="", max_length=20_000)
    max_tokens: int = Field(default=2048, ge=64, le=32768)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    # TokenDance 会话粘滞标识：同一会话多轮带同一个值，命中 prompt cache 时
    # 输入按更低价格计费，直接延长用户那 20000 点。前端生成一次、整个会话复用；
    # 格式不合法就当没传（少省一点钱，但不会让对话失败）。
    session_id: str = AuthField(default="", max_length=128)


class _UserKeyBody(BaseModel):
    """用户粘贴自己的 TokenDance key。"""

    model_config = {"extra": "forbid"}
    key: str = AuthField(min_length=16, max_length=512)
    label: str = AuthField(default="", max_length=60)


def _billing_user() -> str:
    """取当前登录用户；本地/公开模式没有账号体系，直接拒绝计费接口。"""
    if not _needs_login():
        raise HTTPException(404, "Not Found")
    return _active_user()


def _credit_summary(user_id: str) -> dict:
    from core.llm.tokendance_catalog import credits_to_cny, micro_to_credits

    balance = _ACCOUNT_STORE.ensure_credits(user_id, _CONFIG.llm.initial_credits)
    record = _ACCOUNT_STORE.user_key(user_id)
    has_own_key = bool(record and record.get("provider") == "tokendance")
    endpoint = _ACCOUNT_STORE.user_endpoint(user_id)

    # 计费模式是三态而不是布尔。自定义端点的优先级最高（见 billing.build_registry），
    # 所以判断顺序也照它来——否则用户在界面上看到「TokenDance 自带密钥」，
    # 实际调用却走了他的第三方端点，两处说法对不上。
    if endpoint:
        billing_mode = "own_endpoint"
    elif has_own_key:
        billing_mode = "own_key"
    else:
        billing_mode = "site"

    return {
        "balance": balance,
        "initial": _CONFIG.llm.initial_credits,
        # 从流水累计，而不是用初始值减余额：中间可能有补发、退款、人工加点，
        # 用减法算出来的「已用」会把这些也算成消耗，数字对不上。
        "used": _ACCOUNT_STORE.credits_spent(user_id),
        # 折算成元，让「还剩多少点」有个真实价格感（不是虚数分数）
        "balance_cny": credits_to_cny(balance),
        "initial_cny": credits_to_cny(_CONFIG.llm.initial_credits),
        "micro_per_credit": 100,
        # 自带 key / 自带端点时消耗走用户自己的账户，本站点数不再减少
        "billing_mode": billing_mode,
        "own_key": ({"label": record.get("label") or "",
                     "created_at": int(record.get("created_at") or 0)}
                    if has_own_key else None),
        # 端点的完整配置（含 masked）不给这里：它有自己的接口 /api/models/endpoint。
        # credits 只需要知道「有没有」，据此决定文案。
        "own_endpoint": ({"label": endpoint.get("label") or "",
                          "model": endpoint.get("model") or "",
                          "base_url": endpoint.get("base_url") or "",
                          "created_at": int(endpoint.get("created_at") or 0)}
                         if endpoint else None),
    }


@app.get("/api/credits")
def get_credits():
    """当前用户的科研点余额与计费模式。"""
    return _credit_summary(_billing_user())


@app.get("/api/credits/usage")
def get_credit_usage(limit: int = 30):
    """近期的科研点流水，供用户自查消耗去向。"""
    user_id = _billing_user()
    rows = _ACCOUNT_STORE.credit_usage(user_id, min(max(int(limit), 1), 100))
    return {"items": rows}


@app.get("/api/models")
def get_models():
    """可选模型清单。未配置任何模型凭据时 ``available`` 为 False。

    ``auto`` 是前端列表里的置顶项，不是一个真实模型：用户选中它时后端
    会按「上下文装得下 + 本次最便宜」现挑一个（见 ``resolve_auto``）。
    这里把它的展示信息一并发给前端，免得前端硬编码一份文案。
    """
    from core.llm import tokendance_catalog

    has_site_key = bool(os.environ.get(_CONFIG.llm.tokendance_api_key_env)
                        or os.environ.get(_CONFIG.llm.deepseek_api_key_env)
                        or os.environ.get(_CONFIG.llm.openai_api_key_env))
    return {
        "models": tokendance_catalog.as_public_list(),
        "default": tokendance_catalog.DEFAULT_MODEL_ID,
        "tiers": tokendance_catalog.TIER_LABELS,
        "available": has_site_key,
        # 「自动」项的元信息。label/note 放后端是因为文案要和选择策略
        # 保持一致——策略改了文案却没改，用户会被一句过时的说明误导。
        #
        # 说明里刻意**不提具体模型名**：用户不需要知道后端锁的是哪两个，
        # 只需要知道「不会给你最便宜的小模型」。写死名字的话，以后换候选池
        # 就得同步改文案，而漏改的代价是用户按一段过时的话做判断。
        "auto": {
            "id": tokendance_catalog.AUTO_MODEL_ID,
            "label": "自动",
            "note": "基于任务调用最适配模型",
            "falls_back_to": tokendance_catalog.DEFAULT_MODEL_ID,
        },
    }


@app.post("/api/chat")
def post_chat(body: _ChatBody):
    """带科研点计费的模型对话。

    这是「用户自己点一下就要花一次钱」的入口，所以三件事必须成立：
    预检余额、按实结算、失败退款——都在 ``core.llm.billing`` 里完成。
    """
    from core.llm import billing
    from core.llm.base import LLMGatewayError

    user_id = _billing_user()
    try:
        text, charge = billing.invoke(
            store=_ACCOUNT_STORE, user_id=user_id, config=_CONFIG,
            model_id=body.model or None,
            prompt=body.prompt,
            system=body.system or None,
            max_tokens=body.max_tokens,
            temperature=body.temperature,
            session_id=body.session_id or None,
        )
    except billing.InsufficientCredits as exc:
        raise HTTPException(402, str(exc),
                            headers={"X-SRA-Credits-Balance": str(exc.balance),
                                     "X-SRA-Credits-Needed": str(exc.needed)}) from None
    except billing.ModelUnavailable as exc:
        raise HTTPException(503, str(exc)) from None
    except LLMGatewayError as exc:
        # 网关明确说了失败原因（余额不足 / 密钥失效 / 周期额度用尽），
        # 这三种都要用户动手才能恢复，跟"服务临时抽风"分开告知。
        # 头部把动作代号带出去，前端据此渲染充值 / 重新授权按钮，而不是"稍后重试"。
        logger.warning("网关拒绝调用 user=%s action=%s", user_id, exc.recovery_action)
        raise HTTPException(
            502, str(exc),
            headers={"X-SRA-Recovery-Action": exc.recovery_action or ""},
        ) from None
    except Exception as exc:  # noqa: BLE001 - 上游错误统一转成可读提示
        logger.warning("模型调用失败 user=%s", user_id, exc_info=True)
        raise HTTPException(502, "模型调用失败，科研点已退回，请稍后重试") from None
    return {
        "text": text,
        "model": charge.model,
        "credits": charge.credits,
        "balance": charge.balance,
        # 三态：site（扣本站科研点）/ own_key（走用户自己的 TokenDance 额度）
        # / own_endpoint（走用户自己的第三方端点）。前端据此决定是显示
        # 「消耗 N 点」还是「未扣本站科研点」。
        "billing_mode": charge.billing_mode,
        "usage": {"prompt_tokens": charge.prompt_tokens,
                  "completion_tokens": charge.completion_tokens},
    }


@app.post("/api/credits/key")
def put_user_key(body: _UserKeyBody):
    """保存用户自带的 TokenDance key（加密存储，不回显明文）。"""
    from core import user_secrets

    user_id = _billing_user()
    key = body.key.strip()
    if not key.startswith("sk-"):
        raise HTTPException(422, "这看起来不是 TokenDance 的 API Key（应以 sk- 开头）")
    try:
        sealed = user_secrets.seal(key)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    _ACCOUNT_STORE.save_user_key(user_id, "tokendance", sealed, body.label.strip())
    return {"ok": True, "own_key": {"label": body.label.strip(), "masked": user_secrets.mask(key)},
            "billing_mode": "own_key"}


@app.delete("/api/credits/key")
def delete_user_key():
    """移除自带 key，回退到站点共享额度。"""
    user_id = _billing_user()
    _ACCOUNT_STORE.delete_user_key(user_id)
    return {"ok": True, "billing_mode": "site"}


@app.post("/api/credits/key/verify")
def verify_user_key():
    """用已保存的 key 查一次 TokenDance 余额，确认它还有效。"""
    from core.llm import billing, tokendance_client

    user_id = _billing_user()
    secret = billing._user_key_secret(_ACCOUNT_STORE, user_id)
    if not secret:
        raise HTTPException(404, "尚未保存自带的 key")
    try:
        info = tokendance_client.fetch_balance(_CONFIG.llm.tokendance_portal_base, secret)
    except tokendance_client.TokenDanceError as exc:
        raise HTTPException(400 if (exc.status == 401 or exc.status == 403) else 502,
                            str(exc)) from None
    return {"ok": True,
            "balance_cny": round(info["balance_cny"], 2),
            "used_cny": round(info["used_cny"], 2)}


# ===== 用户自带的模型接口（任意 OpenAI 兼容端点） =====
# 与上面的 TokenDance key 并列但独立：一个人可以既填官方 key，又配一个第三方
# 端点，两条路各自可用。落库前 api_key 加密，读出来只给后端构造 provider 用，
# 接口层永远只回 masked。

class _EndpointBody(BaseModel):
    """用户填的自定义接口配置。

    字段与前端设置面板一一对应：地址、密钥、模型名、三个能力开关、协议。
    ``extra="forbid"`` 是有意的——前端多传一个字段说明前后端版本对不上，
    与其静默忽略不如直接报错，省得用户以为设置生效了。
    """

    model_config = {"extra": "forbid"}
    # 这里刻意**不设** min_length：空值是用户最容易犯的错（漏填某一项），
    # 而 Pydantic 的长度校验会先于业务校验触发，返回的是一句英文的
    # "String should have at least 1 character"——用户看不出该改哪一项。
    # 交给 user_endpoint.validate 统一给出「接口地址不能为空」这种中文提示。
    # 上限仍然留着，用于挡住超长输入。
    base_url: str = AuthField(default="", max_length=500)
    api_key: str = AuthField(default="", max_length=512)
    model: str = AuthField(default="", max_length=200)
    label: str = AuthField(default="", max_length=60)
    tools: bool = False
    vision: bool = False
    reasoning: bool = False
    protocol: str = AuthField(default="chat", max_length=20)


def _endpoint_view(record: dict | None) -> dict | None:
    """把库里的记录转成前端能看的形式。密钥只给后四位。"""
    if not record:
        return None
    from core import user_secrets

    masked = "****"
    try:
        masked = user_secrets.mask(user_secrets.unseal(record["sealed"]))
    except ValueError:
        # 解不开说明主密钥换过了。不在这里报错：列表接口应该照常返回，
        # 让用户在界面上看到「已保存但需要重新填密钥」，而不是整页 500。
        masked = "（无法解密的旧密钥）"
    return {
        "base_url": record["base_url"],
        "model": record["model"],
        "label": record.get("label") or "",
        "masked": masked,
        "tools": bool(record.get("tools")),
        "vision": bool(record.get("vision")),
        "reasoning": bool(record.get("reasoning")),
        "protocol": record.get("protocol") or "chat",
        "created_at": int(record.get("created_at") or 0),
    }


@app.get("/api/models/endpoint")
def get_model_endpoint():
    """读取已保存的自定义接口配置；没有则 ``endpoint`` 为 None。"""
    user_id = _billing_user()
    return {"endpoint": _endpoint_view(_ACCOUNT_STORE.user_endpoint(user_id)),
            "protocols": [{"id": k, "label": v}
                          for k, v in _endpoint_protocols().items()],
            "billing_mode": _credit_summary(user_id)["billing_mode"]}


def _endpoint_protocols() -> dict:
    from core.llm.user_endpoint import PROTOCOLS

    return PROTOCOLS


@app.post("/api/models/endpoint")
def put_model_endpoint(body: _EndpointBody):
    """保存自定义接口配置。

    先规范化 + 校验（地址补 /v1、协议是否支持），再实测一次连通性，
    通了才落库。这个顺序是刻意的：让用户填完立刻知道地址/模型名/key
    有没有问题，而不是等到下一次对话才报一个含糊的 502。
    """
    from core import user_secrets
    from core.llm import user_endpoint

    user_id = _billing_user()
    try:
        cfg = user_endpoint.validate(user_endpoint.EndpointConfig(
            base_url=body.base_url, model=body.model, api_key=body.api_key,
            tools=body.tools, vision=body.vision, reasoning=body.reasoning,
            protocol=body.protocol, label=body.label,
        ))
    except user_endpoint.EndpointError as exc:
        raise HTTPException(422, str(exc)) from None

    result = user_endpoint.probe(cfg)
    if not result["ok"]:
        # 502 而不是 422：配置格式本身合法，是上游拒绝了。把上游原文带回去，
        # 用户才能分清是 key 错、地址错还是模型名错。
        raise HTTPException(502, f"接口连通性测试未通过：{result['detail']}")

    try:
        sealed = user_secrets.seal(cfg.api_key)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None

    _ACCOUNT_STORE.save_user_endpoint(
        user_id, base_url=cfg.base_url, model=cfg.model, sealed=sealed,
        label=cfg.label, tools=cfg.tools, vision=cfg.vision,
        reasoning=cfg.reasoning, protocol=cfg.protocol,
    )
    return {"ok": True,
            "endpoint": _endpoint_view(_ACCOUNT_STORE.user_endpoint(user_id)),
            "probe": result,
            # 保存成功后计费模式立刻变成 own_endpoint：前端据此刷新标识
            "billing_mode": "own_endpoint"}


@app.delete("/api/models/endpoint")
def delete_model_endpoint():
    """移除自定义接口，回退到 TokenDance key 或站点共享额度。"""
    user_id = _billing_user()

    _ACCOUNT_STORE.delete_user_endpoint(user_id)
    mode = _credit_summary(user_id)["billing_mode"]
    return {"ok": True, "billing_mode": mode}


@app.post("/api/models/endpoint/probe")
def probe_model_endpoint(body: _EndpointBody):
    """只测连通性，不保存。

    单独开一个接口而不是让前端「先保存再测」：用户可能只是想确认某个地址
    能不能用，还不打算换掉当前配置。测完不落库，也不影响现有对话。
    """
    from core.llm import user_endpoint

    _billing_user()  # 走登录校验，未登录直接 404
    try:
        cfg = user_endpoint.validate(user_endpoint.EndpointConfig(
            base_url=body.base_url, model=body.model, api_key=body.api_key,
            tools=body.tools, vision=body.vision, reasoning=body.reasoning,
            protocol=body.protocol, label=body.label,
        ))
    except user_endpoint.EndpointError as exc:
        raise HTTPException(422, str(exc)) from None

    result = user_endpoint.probe(cfg)
    return {"ok": result["ok"], "detail": result["detail"],
            "latency_ms": result["latency_ms"],
            # 把规范化后的地址回给前端，用户填的是 /v1/chat/completions
            # 时能直接看到系统实际会请求哪个 base
            "normalized_base_url": cfg.base_url}


# ===== TokenDance 深度接入：OAuth 授权 / 密钥状态 / 用量对账 / 站内充值 =====


def _own_key_or_404() -> str:
    """取当前用户已保存的明文 key；没有就 404。

    这些接口都要求「用户已经接入自己的 key」——它们查的是**用户自己账户**
    的余额和限额，站点共享 key 的余额跟这几位用户没关系。
    """
    from core.llm import billing

    secret = billing._user_key_secret(_ACCOUNT_STORE, _billing_user())
    if not secret:
        raise HTTPException(404, "尚未保存自带的 TokenDance 密钥")
    return secret


def _callback_base(request: Request | None = None) -> str:
    """OAuth 回调地址的站点根。

    优先用显式配置（``SRA_PUBLIC_BASE_URL``），因为反向代理后面
    ``request.base_url`` 可能拿到内网地址，用户在浏览器里根本回不来。
    没配就依次回落到代理转发头、再回落到请求自身的 origin——
    本地开发、直连部署、反代部署三种情况都能拿到对外的地址。
    """
    configured = (os.environ.get("SRA_PUBLIC_BASE_URL") or "").strip()
    if configured:
        return configured.rstrip("/")
    if request is None:
        return ""
    # 反代场景：X-Forwarded-* 才是浏览器实际访问的协议和域名
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
    if host:
        return f"{proto or request.url.scheme}://{host}".rstrip("/")
    return str(request.base_url).rstrip("/")


class _OAuthStartBody(BaseModel):
    """发起 OAuth 授权。"""

    model_config = {"extra": "forbid"}
    # 密钥名字，会显示在用户的 TokenDance「API 密钥」页，也是授权页上的应用名
    key_name: str = AuthField(default="", max_length=60)
    # 有效期：1-hour / 1-day / 7-days / 30-days / 90-days / 180-days / 1-year / never
    expiration: str = AuthField(default="never", max_length=20)


class _OAuthExchangeBody(BaseModel):
    """用授权码换 key。headless 模式下用户手动粘贴授权码。"""

    model_config = {"extra": "forbid"}
    code: str = AuthField(min_length=8, max_length=1024)
    state: str = AuthField(default="", max_length=128)
    key_name: str = AuthField(default="", max_length=60)


@app.post("/api/credits/oauth/start")
def start_oauth(body: _OAuthStartBody, request: Request):
    """第一步：生成 PKCE 参数并返回授权页地址。

    ``code_verifier`` 只存服务端（按 state 索引），**绝不回给前端**——
    否则前端 JS 就能自己完成交换，等于把用户的钱包交给浏览器。
    """
    from core.llm import tokendance_client

    user_id = _billing_user()
    verifier = tokendance_client.new_verifier()
    challenge = tokendance_client.challenge_for(verifier)
    state = secrets.token_urlsafe(18)
    _ACCOUNT_STORE.stash_pkce(
        state, user_id, verifier,
        tokendance_client.now_ts() + tokendance_client.PKCE_TTL_SECONDS,
    )

    expiration = body.expiration if body.expiration in {
        "1-hour", "1-day", "7-days", "30-days", "90-days", "180-days", "1-year", "never",
    } else "never"
    callback = f"{_callback_base(request) or str(request.base_url).rstrip('/')}/oauth/callback"
    # 本地回环地址允许 http，线上必须 https——和网关的要求一致，
    # 这里不做强制跳转，交给用户在浏览器里看到网关的提示。
    url = tokendance_client.build_authorize_url(
        auth_url=_CONFIG.llm.tokendance_auth_url,
        callback_url=callback,
        challenge=challenge,
        key_name=body.key_name or "Traily 研迹",
        state=state,
        expiration=expiration,
    )
    return {"authorize_url": url, "state": state, "callback_url": callback,
            "expires_in": tokendance_client.PKCE_TTL_SECONDS}


@app.post("/api/credits/oauth/exchange")
def exchange_oauth(body: _OAuthExchangeBody):
    """第二步：用授权码 + 服务端保存的 verifier 换 key，加密落库。

    前端只拿到「成功 / 失败」，拿不到明文 key。授权码 10 分钟有效、
    且只能交换一次，所以这里不缓存、失败就要求重新发起授权。
    """
    from core import user_secrets
    from core.llm import tokendance_client

    user_id = _billing_user()
    if not body.state:
        raise HTTPException(422, "缺少 state，请从授权页重新发起")
    verifier = _ACCOUNT_STORE.take_pkce(body.state, user_id)
    if not verifier:
        raise HTTPException(422, "授权会话已过期或已使用，请重新发起授权")

    try:
        key = tokendance_client.exchange_code(
            _CONFIG.llm.tokendance_portal_base, code=body.code, verifier=verifier,
        )
    except tokendance_client.TokenDanceError as exc:
        # 403 = 授权码无效/过期/已用过，或 verifier 不匹配。都要重新授权。
        raise HTTPException(400 if exc.status in (400, 401, 403) else 502, str(exc)) from None

    try:
        sealed = user_secrets.seal(key)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    label = body.key_name.strip() or "OAuth 授权"
    _ACCOUNT_STORE.save_user_key(user_id, "tokendance", sealed, label)
    return {"ok": True, "masked": user_secrets.mask(key), "billing_mode": "own_key"}


@app.get("/api/credits/key/info")
def get_key_info():
    """当前密钥的名称、消费限额、有效期与实际 RPM 上限。

    余额接口看不出「这把 key 自己的周期限额」，只有这个接口能回答
    「我这把 key 是不是快到期了 / 本周还剩多少额度」。
    """
    from core.llm import tokendance_client

    secret = _own_key_or_404()
    try:
        return tokendance_client.fetch_key_info(_CONFIG.llm.tokendance_portal_base, secret)
    except tokendance_client.TokenDanceError as exc:
        raise HTTPException(400 if exc.status in (401, 403) else 502, str(exc)) from None


@app.get("/api/credits/key/balance")
def get_key_balance():
    """TokenDance 账户余额（元），供抽屉里展示真实钱包状态。"""
    from core.llm import tokendance_client

    secret = _own_key_or_404()
    try:
        return tokendance_client.fetch_balance(_CONFIG.llm.tokendance_portal_base, secret)
    except tokendance_client.TokenDanceError as exc:
        raise HTTPException(400 if exc.status in (401, 403) else 502, str(exc)) from None


@app.get("/api/credits/key/usage")
def get_key_usage(limit: int = 20, window: str = "7d"):
    """TokenDance 侧的真实调用记录，用来和本站科研点流水对账。

    刻意不在每次对话后自动回查：这个接口同一用户 **1 秒 1 次** 限流，
    连着翻页必定 429。所以只在用户点「对账」时拉一页，单次拉满，
    不做自动分页。
    """
    from core.llm import tokendance_client

    secret = _own_key_or_404()
    try:
        items = tokendance_client.fetch_usage(
            _CONFIG.llm.tokendance_portal_base, secret,
            limit=min(max(int(limit), 1), 100), window=window,
        )
    except tokendance_client.TokenDanceError as exc:
        raise HTTPException(429 if exc.status == 429 else
                            (400 if exc.status in (401, 403) else 502), str(exc)) from None
    total = sum(item["cost_cny"] for item in items)
    return {"items": items, "total_cny": round(total, 6),
            "window": window, "count": len(items)}


class _TopUpBody(BaseModel):
    """发起充值。``amount`` 是整数元。"""

    model_config = {"extra": "forbid"}
    amount: int = AuthField(ge=1, le=100_000)


@app.post("/api/credits/topup")
def create_topup(body: _TopUpBody):
    """创建 TokenDance 充值会话。

    钱进的是**用户自己的 TokenDance 账户**，本站不经手资金——
    这一点必须让用户看清楚，否则会以为是在给本站充值。
    """
    from core.llm import tokendance_client

    secret = _own_key_or_404()
    try:
        session = tokendance_client.create_payment_session(
            _CONFIG.llm.tokendance_portal_base, secret, body.amount,
        )
    except tokendance_client.TokenDanceError as exc:
        raise HTTPException(400 if exc.status in (400, 401, 403) else 502, str(exc)) from None
    return {"session": session, "notice": "充值进入你自己的 TokenDance 账户，本站不经手资金"}


@app.get("/api/credits/topup/{session_id}")
def poll_topup(session_id: str, status_url: str = ""):
    """查询支付状态。状态变为 ``paid`` 才算真的到账。

    唤起支付宝、用户返回页面都不代表支付成功——必须靠这个接口确认。
    ``status_url`` 由前端从创建响应里带回来；服务端会校验它必须指向
    TokenDance 开放平台，避免被当成任意 URL 的代理。
    """
    from core.llm import tokendance_client

    secret = _own_key_or_404()
    if not status_url:
        status_url = f"{_CONFIG.llm.tokendance_portal_base}/payment/sessions/{session_id}"
    try:
        return tokendance_client.fetch_payment_status(
            _CONFIG.llm.tokendance_portal_base, secret, status_url,
        )
    except tokendance_client.TokenDanceError as exc:
        raise HTTPException(400 if exc.status in (400, 401, 403) else 502, str(exc)) from None



# ===== 多账号快速切换 =====
#
# 设计前提：**令牌不经过 JavaScript**。
#
# 备选方案是在 localStorage 里存每个账号的 session token，切换时由前端
# 塞进请求头。那个方案被否掉了：localStorage 一旦有 XSS 就是明文可读，
# 等于把用户所有登录过的账号拱手让人。这里改用一组 httpOnly cookie——
# 浏览器自动携带，JS 读不到，XSS 也偷不走。
#
# 结构：
#   sra_session  = 当前生效的会话（沿用既有名字，中间件只认它）
#   sra_switch   = 备用账号的令牌列表，"token|token|..."（最多 3 个）
#
# 切换 = 把 sra_session 压进 sra_switch、把要切的那个取出来当 sra_session。
# 整个过程中危险的动作只有一步（换 cookie），不需要客户端碰任何令牌。
_SWITCH_COOKIE = "sra_switch"
_SWITCH_MAX = 3   # 含当前账号最多 4 个；再多就超出「顺手切一下」的用途了


def _switch_cookie_kwargs() -> dict:
    """备用账号 cookie 的属性。必须和 sra_session 完全一致，
    否则会出现「当前账号被清掉了、备用账号还留着」这种半截状态。"""
    secure = os.environ.get("SRA_AUTH_INSECURE_HTTP") != "1"
    return {"max_age": SESSION_SECONDS, "httponly": True,
            "secure": secure, "samesite": "lax", "path": "/"}


def _read_switch_tokens(request: Request) -> list[str]:
    raw = request.cookies.get(_SWITCH_COOKIE, "")
    return [t for t in raw.split("|") if t]


def _write_switch_tokens(response: Response, tokens: list[str]) -> None:
    tokens = tokens[:_SWITCH_MAX]
    if not tokens:
        response.delete_cookie(_SWITCH_COOKIE, path="/", samesite="lax")
        return
    response.set_cookie(_SWITCH_COOKIE, "|".join(tokens), **_switch_cookie_kwargs())


def _clear_switch_cookie(response: Response) -> None:
    response.delete_cookie(_SWITCH_COOKIE, path="/", samesite="lax")


def _switch_candidates(request: Request) -> list[dict]:
    """备用账号的对外视图（只给邮箱，不给任何令牌）。"""
    out = []
    for token in _read_switch_tokens(request):
        row = _ACCOUNT_STORE.session(token)
        if row is None:
            continue   # 已过期或被撤销：静默跳过，切回来时会自然少一个
        out.append({"email": row["email"],
                    "is_admin": _ACCOUNT_STORE.is_admin(row["id"])})
    return out


@app.get("/api/auth/accounts")
def auth_accounts(request: Request):
    """当前账号 + 可一键切回去的其它账号。

    只返回邮箱，不返回任何令牌——前端拿不到令牌也就不可能泄露它们。
    """
    if _AUTH_MODE not in {"accounts", "cloud"}:
        raise HTTPException(404, "Not Found")
    row = _ACCOUNT_STORE.session(request.cookies.get("sra_session"))
    if row is None:
        raise HTTPException(401, "请登录")
    return {"current": {"email": row["email"],
                        "is_admin": _ACCOUNT_STORE.is_admin(row["id"])},
            # 认证模式：前端据此决定注册弹窗要不要显示「邮箱验证码」那一行。
            "mode": _AUTH_MODE,
            # 注册要不要过验证码，以及码从哪来：
            #   cloud   → 云端发邮件，用户去邮箱抄
            #   accounts→ 本机签发，码直接显示在弹窗上（没有邮件通道）
            # 两种环境都要验证码，差别只在「码怎么拿到」。前端按这个值决定
            # 提示文案，不再靠 mode 猜——猜错会让用户对着一个不存在的邮箱等码。
            "code_channel": "email" if _AUTH_MODE == "cloud" else "inline",
            # 前端据此决定「还没有账号？去注册」那行显示与否。
            "can_register": _registration_allowed(request),
            "others": _switch_candidates(request)}


class _AddAccountBody(BaseModel):
    model_config = {"extra": "forbid"}
    email: str = AuthField(min_length=3, max_length=254)
    password: str = AuthField(min_length=1, max_length=256)


@app.post("/api/auth/accounts/add")
def auth_accounts_add(body: _AddAccountBody, request: Request, response: Response):
    """在当前账号之外再加一个账号，加完自动切过去。

    语义上等价于「登录另一个账号，但把当前这个记下来」。所以这里：
    1. 先校验新账号的密码（走与正常登录完全相同的限流和校验）；
    2. 把当前 sra_session 压进备用列表；
    3. 新会话设为 sra_session。

    两种认证模式都要能走这一段。原先这里写的是 ``!= "accounts"`` → 404，
    于是线上（cloud）设置面板里「＋ 添加账号」一提交就弹 "Not Found"：
    按钮本身不按模式隐藏（它和切换/移除同属一个动作组），所以这不是
    「藏起来的死代码」，而是每个用户都点得到的坏功能。

    cloud 模式下的差别只有「密码去哪验」：本地账号库在 cloud 环境里几乎
    为空，password_hash 是 ``!cloud-no-password`` 占位符，拿它验必然失败。
    所以密码必须交给 cloud_auth，本地只负责把云端回来的身份落成账号、
    再开出本地会话——与从登录页进来走的是同一条路。
    """
    if _AUTH_MODE not in {"accounts", "cloud"}:
        raise HTTPException(404, "Not Found")
    current = _ACCOUNT_STORE.session(request.cookies.get("sra_session"))
    if current is None:
        raise HTTPException(401, "请先登录")
    remote = request.client.host if request.client else "unknown"

    if _AUTH_MODE == "cloud":
        _cloud_gate()
        if not _same_origin(request):
            raise HTTPException(403, "跨站请求已拒绝")
        try:
            email = normalize_email(body.email)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        # 与登录页共用同一份限流桶。accounts 分支的限流藏在
        # _ACCOUNT_STORE.login 内部，而 sign_in_with_password 没有这一层：
        # 这里不补，「从设置面板试密码」就成了绕过「15 分钟 10 次」的侧门。
        if not _ACCOUNT_STORE.allow_login_attempt(remote, email):
            raise HTTPException(429, "登录尝试过于频繁，请 15 分钟后再试",
                                headers={"Retry-After": "900"})
        try:
            session = cloud_auth.sign_in_with_password(email, body.password)
        except cloud_auth.CloudAuthError as exc:
            raise HTTPException(exc.status, exc.message) from None
        # _cloud_account 负责建本地镜像、发初始科研点、镜像到云数据库，
        # 与登录页登录完全同一条路径——两个入口不能有行为差。
        local_user = _cloud_account(session, email)
        view = {"id": local_user["id"], "email": local_user["email"],
                "email_verified": True,
                "is_admin": _ACCOUNT_STORE.is_admin(local_user["id"])}
        if local_user["id"] == current["id"]:
            # 重复添加同一个账号：不往备用列表里塞自己，也不重开会话。
            # 这里**不能**照抄下面 accounts 分支的「logout 再重开」——
            # 云端身份已经验过了，重开一个 token 只会让同一账号在列表里
            # 出现两次（旧 token 进 keep、新 token 进 sra_session）。
            return {"user": view, "csrf_token": current["csrf_token"]}
        _, csrf = _finish_switch_to_account(request, response, local_user["id"])
        return {"user": view, "csrf_token": csrf}

    try:
        result = _ACCOUNT_STORE.login(body.email, body.password, remote)
    except LoginThrottled as exc:
        raise HTTPException(429, "登录暂时受限",
                            headers={"Retry-After": str(exc.retry_after)}) from None
    if result is None:
        raise HTTPException(401, "账号或密码不正确。")
    token, csrf, user = result
    if user["id"] == current["id"]:
        # 同一个账号重复添加：没必要留两份，直接把新会话设为当前即可
        _ACCOUNT_STORE.logout(request.cookies.get("sra_session"))
    else:
        # 把当前会话存进备用列表（去重、限长）
        old = request.cookies.get("sra_session", "")
        keep = [t for t in _read_switch_tokens(request) if t != old]
        if old:
            keep.insert(0, old)
        _write_switch_tokens(response, keep)
    response.set_cookie("sra_session", token, max_age=SESSION_SECONDS,
                        httponly=True,
                        secure=os.environ.get("SRA_AUTH_INSECURE_HTTP") != "1",
                        samesite="lax", path="/")
    return {"user": user, "csrf_token": csrf}


class _AddAccountRegisterBody(BaseModel):
    """在设置面板里新建一个账号（不是登录已有账号）。

    和 ``_AddAccountBody`` 分开而不是加一个 ``create: bool`` 开关：
    两条路的错误语义完全不同（一个错是「密码不对」，一个错是「邮箱被占了」），
    合成一个端点会让前端拿到笼统的 401/422 去猜到底哪一步出了问题。
    """

    model_config = {"extra": "forbid"}
    email: str = AuthField(min_length=3, max_length=254)
    password: str = AuthField(min_length=1, max_length=256)
    confirm_password: str = AuthField(min_length=1, max_length=256)
    # 两种模式都要验证码，只是码的来源不同：cloud 由云端发邮件，accounts
    # 由本机签发并直接显示在页面上。字段名保持一致，前端只改「码从哪来」，
    # 不必记两套 payload 形状。
    verification_id: str = AuthField(default="", max_length=4096)
    code: str = AuthField(default="", max_length=12)


def _finish_switch_to_account(request: Request, response: Response,
                              user_id: str) -> tuple[str, str]:
    """把新会话设为当前、把旧账号压进切换列表，返回 (token, csrf)。

    「添加已有账号」「设置内注册」两条路共用这一段收尾。单独抽出来是因为
    顺序一旦写错就会丢掉用户原来的账号入口——那是不可撤销的损失。
    """
    token, csrf = _ACCOUNT_STORE.open_session(user_id)
    old = request.cookies.get("sra_session", "")
    keep = [t for t in _read_switch_tokens(request) if t != old]
    if old:
        keep.insert(0, old)
    _write_switch_tokens(response, keep)
    response.set_cookie("sra_session", token, max_age=SESSION_SECONDS,
                        httponly=True,
                        secure=os.environ.get("SRA_AUTH_INSECURE_HTTP") != "1",
                        samesite="lax", path="/")
    return token, csrf


@app.post("/api/auth/accounts/register", status_code=201)
def auth_accounts_register(body: _AddAccountRegisterBody, request: Request,
                           response: Response):
    """新建一个账号并直接切过去，当前账号留在切换列表里。

    为什么不复用 ``/api/auth/register``：那个是「登录页的注册」，语义是
    「我现在没有账号，注册完开始用」，它不处理「把原来那个记下来」。
    这里是从已登录状态出发的，注册完必须能一键盘切回去，否则用户在设置里
    点注册就等于把自己当前账号挤掉了。

    两种认证模式在这里合流，**且都要过验证码**：cloud 验云端发到邮箱的码，
    accounts 验本机签发、直接显示在弹窗上的码。之所以不干脆让本机跳过验证码，
    是因为那样本机永远走不到「错码 / 过期 / 已用过 / 超次」这些分支，注册
    流程只能等真上线才被验证；两条路共用同一段校验之后，本机改注册逻辑
    不会因为少测一条路而漏。
    """
    if _AUTH_MODE not in {"accounts", "cloud"}:
        raise HTTPException(404, "Not Found")
    current = _ACCOUNT_STORE.session(request.cookies.get("sra_session"))
    if current is None:
        raise HTTPException(401, "请先登录")
    if body.password != body.confirm_password:
        raise HTTPException(422, "两次密码不一致，请重新核对")
    remote = request.client.host if request.client else "unknown"

    if _AUTH_MODE == "cloud":
        _cloud_gate()
        if not _same_origin(request):
            raise HTTPException(403, "跨站请求已拒绝")
        try:
            email = normalize_email(body.email)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        # 和登录页注册共用同一份「发码 / 验码」限流与校验口径，
        # 不另设一套——否则从设置面板走就成了绕过限流的侧门。
        if not body.verification_id or not body.code.strip():
            raise HTTPException(422, "请先获取并填写邮箱验证码")
        try:
            validate_password(body.password)
            token = cloud_auth.verify_code(body.verification_id, body.code.strip())
            session = cloud_auth.sign_up(email, token, body.password)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except cloud_auth.CloudAuthError as exc:
            raise HTTPException(exc.status, exc.message) from None
        local_user = _cloud_account(session, email)
        _, csrf = _finish_switch_to_account(request, response, local_user["id"])
        return {"user": {"id": local_user["id"], "email": local_user["email"],
                         "email_verified": True,
                         "is_admin": _ACCOUNT_STORE.is_admin(local_user["id"])},
                "csrf_token": csrf}

    # ===== accounts 模式：本机账号库 =====
    # 线上部署把 SRA_ALLOW_LOCAL_REGISTRATION 设成 0，这里必须挡住：
    # 前端虽然会隐藏入口，但直接打接口是挡不住的。用 403 而不是 404，
    # 因为「环境不允许」和「这接口不存在」对用户是两种不同的信息。
    if not _registration_allowed(request):
        raise HTTPException(403, "当前环境未开放自助注册，请让管理员开通账号。")
    if not _same_origin(request):
        raise HTTPException(403, "跨站请求已拒绝")
    try:
        email = normalize_email(body.email)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    # 本机验证码同样必填。这个分支以前是跳过的，结果是两条注册路只有一条
    # 被真实验证过；现在两边都要求验证码，本机就是线上流程的完整演练。
    if not body.verification_id or not body.code.strip():
        raise HTTPException(422, "请先获取并填写验证码")
    try:
        validated = _ACCOUNT_STORE.verify_local_code(body.verification_id, body.code.strip())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    if validated != email:
        # 拿 A 邮箱的码去注册 B 邮箱：验证码只证明「你拿到了发给 A 的码」，
        # 不校验邮箱一致性就等于验证码可以被挪用到任意邮箱上。
        raise HTTPException(422, "验证码与邮箱不匹配，请重新获取")
    # 与登录页注册共用同一份限流计数：不然从设置面板走就成了绕过限流的侧门
    if not _ACCOUNT_STORE.allow_registration_attempt(remote):
        raise HTTPException(429, "注册尝试过于频繁，请 15 分钟后再试",
                            headers={"Retry-After": "900"})
    try:
        user_id = _ACCOUNT_STORE.create_user(email, body.password)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except sqlite3.IntegrityError:
        # 邮箱已存在是可预期的高频情况（用户以为自己没注册过），
        # 给一句能自我纠正的话，而不是「无法注册」这种死胡同。
        raise HTTPException(409, "这个邮箱已经注册过了，直接在上一栏输入密码添加即可。") from None
    # 和登录页注册一致：建完号立刻发初始科研点，进站就能用
    try:
        _ACCOUNT_STORE.ensure_credits(user_id, _CONFIG.llm.initial_credits)
    except Exception:  # noqa: BLE001 - 发点失败不该阻断注册
        logger.warning("初始科研点发放失败 user=%s", user_id, exc_info=True)
    _, csrf = _finish_switch_to_account(request, response, user_id)
    return {"user": {"id": user_id, "email": email,
                     # 本机验证码验过了邮箱，和云端注册的语义一致。
                     # 原先这里是 False，因为那时本机根本没有验证这条路。
                     "email_verified": True,
                     "is_admin": False},
            "csrf_token": csrf}


class _SwitchBody(BaseModel):
    model_config = {"extra": "forbid"}
    # 用邮箱而不是下标：列表是活的（有的会过期消失），下标会指错人
    email: str = AuthField(min_length=3, max_length=254)


@app.post("/api/auth/accounts/switch")
def auth_accounts_switch(body: _SwitchBody, request: Request, response: Response):
    """切到备用列表里的某个账号。当前账号会被压进列表，所以切过去还能切回来。"""
    if _AUTH_MODE not in {"accounts", "cloud"}:
        raise HTTPException(404, "Not Found")
    target_email = normalize_email(body.email)
    tokens = _read_switch_tokens(request)
    hit_index, hit_row = None, None
    for index, token in enumerate(tokens):
        row = _ACCOUNT_STORE.session(token)
        if row and row["email"] == target_email:
            hit_index, hit_row = index, row
            break
    if hit_row is None:
        raise HTTPException(404, "该账号的登录状态已失效，请重新添加。")
    current_token = request.cookies.get("sra_session", "")
    remaining = tokens[:hit_index] + tokens[hit_index + 1:]
    if current_token:
        remaining.insert(0, current_token)
    _write_switch_tokens(response, remaining)
    # 重新处理一次 cookie：httponly 已在 _write_switch_tokens 里设好
    response.set_cookie("sra_session", tokens[hit_index], max_age=SESSION_SECONDS,
                        httponly=True,
                        secure=os.environ.get("SRA_AUTH_INSECURE_HTTP") != "1",
                        samesite="lax", path="/")
    return {"user": {"id": hit_row["id"], "email": hit_row["email"],
                     "email_verified": bool(hit_row["email_verified"]),
                     "is_admin": _ACCOUNT_STORE.is_admin(hit_row["id"])},
            "csrf_token": hit_row["csrf_token"]}


@app.post("/api/auth/accounts/forget")
def auth_accounts_forget(body: _SwitchBody, request: Request, response: Response):
    """从列表里移除一个备用账号（不是当前账号）。"""
    if _AUTH_MODE not in {"accounts", "cloud"}:
        raise HTTPException(404, "Not Found")
    target_email = normalize_email(body.email)
    tokens = _read_switch_tokens(request)
    keep = []
    for token in tokens:
        row = _ACCOUNT_STORE.session(token)
        if row and row["email"] == target_email:
            # 顺手吊销掉，不然这个 token 会一直活到自然过期
            _ACCOUNT_STORE.logout(token)
            continue
        keep.append(token)
    _write_switch_tokens(response, keep)
    return {"ok": True}


@app.post("/api/auth/login")
def auth_login(body: _LoginBody, request: Request, response: Response):
    if _AUTH_MODE != "accounts":
        raise HTTPException(404, "Not Found")
    remote = request.client.host if request.client else "unknown"
    try:
        result = _ACCOUNT_STORE.login(body.email, body.password, remote)
    except LoginThrottled as exc:
        raise HTTPException(429, "登录暂时受限", headers={"Retry-After": str(exc.retry_after)}) from None
    if result is None:
        raise HTTPException(401, "登录失败，请核对邮箱、密码或账号状态。")
    token, csrf, user = result
    _ACCOUNT_STORE.logout(request.cookies.get("sra_session"))
    secure = os.environ.get("SRA_AUTH_INSECURE_HTTP") != "1"
    response.set_cookie("sra_session", token, max_age=SESSION_SECONDS,
                        httponly=True, secure=secure, samesite="lax", path="/")
    return {"user": user, "csrf_token": csrf}


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response):
    if not _needs_login():
        raise HTTPException(404, "Not Found")
    _ACCOUNT_STORE.logout(request.cookies.get("sra_session"))
    response.delete_cookie("sra_session", path="/", samesite="lax")
    _clear_switch_cookie(response)
    return {"ok": True}


async def account_boundary(request: Request, call_next):
    """One fail-closed boundary for current and legacy routes, including downloads."""
    path = request.url.path
    def denied(code, detail):
        return JSONResponse({"detail": detail}, status_code=code,
                            headers={"Cache-Control": "private, no-store", "Vary": "Cookie"})
    if _AUTH_MODE == "local":
        # The historical local mode is usable only from a loopback client.
        if (request.client is None or request.client.host not in {"127.0.0.1", "::1", "testclient"}
                or request.url.hostname not in {"127.0.0.1", "::1", "localhost", "testserver"}):
            return denied(403, "本地模式仅允许回环访问")
        if path.startswith("/api/") and request.method not in {"GET","HEAD","OPTIONS"}:
            origin = request.headers.get("origin")
            if ((origin and origin != str(request.base_url).rstrip("/"))
                    or request.headers.get("sec-fetch-site") == "cross-site"):
                return denied(403, "本地演示不接受其他网站提交的修改请求")
        return await call_next(request)
    if os.environ.get("SRA_AUTH_INSECURE_HTTP") == "1" and (
        request.client is None or request.client.host not in {"127.0.0.1", "::1", "testclient"}
        or request.url.hostname not in {"127.0.0.1", "::1", "localhost", "testserver"}
    ):
        return denied(403, "开发 HTTP 模式仅允许回环访问")
    if _AUTH_MODE == "public":
        # 公网免登录：不校验会话，但仍保留同源/跨站防护，避免其他站点替访客提交修改。
        if path.startswith("/api/"):
            origin = request.headers.get("origin")
            if origin and origin != str(request.base_url).rstrip("/"):
                return denied(403, "跨站请求已拒绝")
            if request.headers.get("sec-fetch-site") == "cross-site":
                return denied(403, "跨站请求已拒绝")
            match = None if path == "/api/projects/batch-delete" else re.match(
                r"^/api/projects/([^/]+)(?:/|$)", path)
            if match and not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", match.group(1)):
                return denied(404, "项目不存在")
        token = _CURRENT_USER.set(_PUBLIC_USER)
        resource_actor = ACTOR.set(_PUBLIC_USER)
        try:
            response = await call_next(request)
        finally:
            _CURRENT_USER.reset(token)
            ACTOR.reset(resource_actor)
        response.headers["Cache-Control"] = "private, no-store"
        return response
    # No other path may serve files from the project root; static is code only.
    if path.startswith("/api/"):
        if not _same_origin(request):
            return denied(403, "跨站请求已拒绝")
        if request.headers.get("sec-fetch-site") == "cross-site":
            return denied(403, "跨站请求已拒绝")
        # 未登录也能访问的认证入口：登录、注册、忘记密码，以及它们的发码接口。
        _PUBLIC_WRITES = {"/api/auth/login", "/api/auth/login-password",
                          "/api/auth/register", "/api/auth/register-local",
                          "/api/auth/reset-password",
                          "/api/auth/send-code", "/api/auth/send-reset-code",
                          "/api/auth/cloud-login"}
        public_writes = _PUBLIC_WRITES if _AUTH_MODE == "accounts" \
            else {"/api/auth/login-password", "/api/auth/register",
                  "/api/auth/reset-password",
                  "/api/auth/send-code", "/api/auth/send-reset-code",
                  "/api/auth/cloud-login"}
        if _AUTH_MODE == "accounts" and path in {"/api/auth/login", "/api/auth/register"} \
                and request.method == "POST" and request.headers.get("x-sra-login") != "1":
            return denied(403, "请求校验失败，请刷新后重试")
        row = _ACCOUNT_STORE.session(request.cookies.get("sra_session"))
        public_auth = path in _PUBLIC_WRITES | {"/api/auth/me", "/api/auth/options"}
        if row is None and not public_auth:
            return denied(401, "请重新登录")
        # 滚动续期：只要用户还在用，就不会在第 7 天被突然踢出。
        renewed = None
        if row is not None:
            renewed = _ACCOUNT_STORE.renew_if_stale(
                request.cookies.get("sra_session"), row["expires_at"])
        # A stale page must not start reading a newly logged-in account through
        # the browser's shared cookie. The header binds fetches to its session.
        if row and path not in public_writes and request.headers.get("x-sra-csrf") is not None:
            if not hmac.compare_digest(request.headers["x-sra-csrf"].encode(), row["csrf_token"].encode()):
                return denied(401 if request.method in {"GET", "HEAD"} else 403,
                              "登录状态已变化，请重新登录")
        if row and request.method not in {"GET", "HEAD", "OPTIONS"} and path not in public_writes:
            supplied = request.headers.get("x-sra-csrf", "")
            if not hmac.compare_digest(supplied.encode(), row["csrf_token"].encode()):
                return denied(403, "请求校验失败，请刷新后重试")
        match = None if path == "/api/projects/batch-delete" else re.match(
            r"^/api/projects/([^/]+)(?:/|$)", path)
        if match and (not re.fullmatch(r"[A-Za-z0-9_-]{1,120}",match.group(1)) or
                      row is None or not _ACCOUNT_STORE.owns(match.group(1), row["id"])):
            return denied(404, "项目不存在")
        token = _CURRENT_USER.set(row["id"] if row else None)
        resource_actor = ACTOR.set(row["id"] if row else "unauthenticated")
        try:
            response = await call_next(request)
        finally:
            _CURRENT_USER.reset(token)
            ACTOR.reset(resource_actor)
        if renewed:
            # 数据库已顺延，cookie 也要一起延长，否则浏览器仍按旧期限丢弃。
            response.set_cookie("sra_session", request.cookies.get("sra_session", ""),
                                max_age=SESSION_SECONDS, httponly=True, secure=True,
                                samesite="lax", path="/")
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Vary"] = "Cookie"
        return response
    return await call_next(request)


@app.middleware("http")
async def model_preference(request, call_next):
    """把界面上选的模型带进本次请求的模型调用。

    前端在请求头里放 ``X-SRA-Model``（对话页和设置抽屉共用同一个选择）。
    为什么走请求头而不是改每个请求体：模型偏好和业务字段无关，
    往 ConversationSend / StartConversation 里塞 model 字段会要求
    所有调用方（含历史记录的旧请求）都跟着改，成本远大于收益。

    只在本次请求内有效（ContextVar），请求结束即失效，不会串到别的用户。
    白名单校验交给 /api/models 的目录——这里只做长度与字符集限制，
    避免把任意字符串当模型名打到上游网关。
    """
    from core.llm.registry import REQUEST_MODEL

    raw = (request.headers.get("x-sra-model") or "").strip()
    token = None
    if raw and len(raw) <= 120 and all(c.isalnum() or c in "-._:/" for c in raw):
        token = REQUEST_MODEL.set(raw)
    try:
        return await call_next(request)
    finally:
        if token is not None:
            REQUEST_MODEL.reset(token)


@app.middleware("http")
async def teaching_execution_boundary(request, call_next):
    import re
    from fastapi.responses import JSONResponse
    from core.workspace.conversations import ConversationService
    from core.workspace.teaching import teaching_identity
    match = re.match(r"^/api/projects/([A-Za-z0-9_-]+)/(.+)$", request.url.path)
    if request.method in ("POST", "PUT") and match and (
        _AUTH_MODE in {"local", "public"} or (
            (session := _ACCOUNT_STORE.session(request.cookies.get("sra_session"))) is not None
            and _ACCOUNT_STORE.owns(match.group(1), session["id"])
        )
    ):
        pid, tail = match.groups()
        blocked = tail in {"run", "resume", "run-topic-discovery", "regenerate-method-doc", "human-response", "papers/import", "upload-paper", "upload-topic", "workspace/guide"} or "research-tasks" in tail
        db = _CONFIG.paths.project_db(pid)
        if blocked and db.is_file():
            try:
                if teaching_identity(ConversationService(pid, db)):
                    return JSONResponse(status_code=422, content={"detail": "教学体验不执行实时检索、生成或实验。请明确转为自己的普通研究后操作。"})
            except ValueError:
                pass  # The owning endpoint reports storage/ownership errors.
    return await call_next(request)


# Last added is outermost: identity/CSRF must run before any middleware reads
# a project, including the historical teaching execution guard.
app.middleware("http")(account_boundary)


@app.exception_handler(CapacityError)
async def resource_capacity_error(request, exc):
    return JSONResponse(status_code=429, content={"detail": str(exc), "reason_code": exc.code,
        "retryable": True, "retry_after_seconds": 5},
        headers={"Retry-After": "5", "Cache-Control": "private, no-store"})


@app.get("/api/resource-limits")
def resource_limits():
    limits = RESOURCES.limits
    return {"heavy_per_user": limits.heavy_user, "heavy_global": limits.heavy_global,
            "upload_file_bytes": limits.file_bytes, "upload_request_bytes": limits.body_bytes,
            "upload_max_files": limits.file_count, "upload_max_fields": 2,
            "upload_field_bytes": limits.field_bytes,
            "queue": False}


@app.get("/workspace")
def research_workspace() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/")
def index() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


# =========================================================================
# LaTeX / PDF 报告生成与下载
# -------------------------------------------------------------------------
# 调研报告与构效分析报告由 tools/latex_report.py 编译（pdflatex + bibtex ×2），
# 落盘到 projects/{id}/artifacts/latex/{kind}/，再由下列端点暴露给前端下载。
#
# 为什么走 LaTeX 而不是直接拼 Markdown：这两份报告要交给评审或导师看，
# 需要页码、目录、参考文献编号这类排版要素，而这些都是 LaTeX 的默认行为。
# 生成失败一律回 500 并把原因带出去——最常见的失败是机器上没装 TeX 发行版，
# 把「pdflatex not found」原样反馈给用户，比一句「生成失败」有用得多。
# =========================================================================


@app.post("/api/projects/{project_id}/latex-report/{kind}")
def generate_latex_report(project_id: str, kind: str) -> dict:
    """生成 LaTeX/PDF 报告（kind: research / discovery / both）。"""
    _require_project(project_id)
    if kind not in ("research", "discovery", "both"):
        raise HTTPException(status_code=400, detail="kind 必须为 research/discovery/both")

    try:
        from tools.latex_report import build_research_report, build_discovery_report
    except ImportError as e:
        raise HTTPException(status_code=500, detail=f"无法导入报告生成器：{e}")

    try:
        if kind == "research":
            res = build_research_report(project_id)
            return {"project_id": project_id, "kind": kind, **res}
        elif kind == "discovery":
            res = build_discovery_report(project_id)
            return {"project_id": project_id, "kind": kind, **res}
        else:
            r1 = build_research_report(project_id)
            r2 = build_discovery_report(project_id)
            return {"project_id": project_id, "kind": kind, "research": r1, "discovery": r2}
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"生成报告失败：{e}")


def _latex_report_path(project_id: str, kind: str, ext: str) -> Path:
    """返回项目级 LaTeX 报告路径（调用方负责判断是否存在）。"""
    base = _CONFIG.paths.project_dir(project_id) / "artifacts" / "latex" / kind
    if kind == "research":
        return base / ("report.pdf" if ext == "pdf" else "report.tex")
    return base / ("discover_report.pdf" if ext == "pdf" else "discover_report.tex")


@app.get("/api/projects/{project_id}/download/{kind}-latex-report.{ext}")
def download_latex_report(project_id: str, kind: str, ext: str) -> FileResponse:
    """下载 LaTeX 报告（kind: research/discovery，ext: pdf/tex）。"""
    _require_project(project_id)
    if kind not in ("research", "discovery"):
        raise HTTPException(status_code=400, detail="kind 必须为 research/discovery")
    if ext not in ("pdf", "tex"):
        raise HTTPException(status_code=400, detail="ext 必须为 pdf/tex")

    path = _latex_report_path(project_id, kind, ext)
    if not path.exists():
        raise HTTPException(
            status_code=404,
            detail=(
                f"{kind} 报告的 {ext.upper()} 尚未生成，请先调用 "
                f"POST /api/projects/{project_id}/latex-report/{kind}"
            ),
        )

    media_type = "application/pdf" if ext == "pdf" else "application/x-tex"
    return FileResponse(
        path,
        media_type=media_type,
        filename=path.name,
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/api/data-sources")
def list_data_sources() -> dict:
    """外部数据源合规登记。
    数据源元信息集中登记在 `core/tools/data_provenance.py`，
    本端点暴露给前端 dashboard 的"数据源合规性"卡片。
    """
    from core.tools import data_sources_summary, list_sources
    return {
        "sources": list_sources(),
        "summary": data_sources_summary(),
    }


@app.get("/oauth/callback")
def oauth_callback_page() -> FileResponse:
    """TokenDance 授权后的回调落地页。

    这里**不做交换**，只把地址栏里的 ``code`` 交给前端脚本再去调
    ``/api/credits/oauth/exchange``。原因：交换需要 ``code_verifier``，
    而它按设计只存在服务端；如果回调页在服务端直接换完 key，
    就没法把结果带回已经打开的抽屉里。走一次 XHR 最省事，
    而且明文 key 依然只出现在服务端内存里。
    """
    return FileResponse(
        STATIC_DIR / "oauth-callback.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/static/{file_path:path}")
def static_files(file_path: str) -> FileResponse:
    """静态资源（强制 no-cache，避免前端更新后用户仍看到旧版缓存导致样式错乱）。"""
    target = (STATIC_DIR / file_path).resolve()
    if not target.is_relative_to(STATIC_DIR.resolve()) or not target.is_file():
        raise HTTPException(status_code=404, detail="Not Found")
    if target == (STATIC_DIR / "workspace.html").resolve():
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/workspace", status_code=307,
                                headers={"Cache-Control":"no-store"})
    return FileResponse(
        target,
        media_type="text/javascript" if target.suffix == ".mjs" else None,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )
# The checked route above is the only static-file entry; project directories
# and the legacy workspace shell are never exposed through a fallback mount.


if __name__ == "__main__":
    import uvicorn

    # 优先取 SRA_WEB_PORT；Render/Fly 等 PaaS 注入 $PORT 时兼容使用
    port = int(os.environ.get("SRA_WEB_PORT") or os.environ.get("PORT") or "8001")
    host = os.environ.get("SRA_WEB_HOST", "127.0.0.1")
    if _AUTH_MODE == "local" and host not in {"127.0.0.1", "::1", "localhost"}:
        raise RuntimeError("本地单用户模式必须绑定回环地址")
    uvicorn.run("web.api:app", host=host, port=port, reload=False)
# Stage 3 discovery uses existing authentication, project ownership and libraries.
def _discovery_store():
    from core.workspace.discovery import DiscoveryStore
    return DiscoveryStore(_CONFIG.paths.projects / '.discovery.sqlite', _active_user())

@app.get('/api/discovery/objects')
def discovery_objects(q: str = '', kind: str = '', followed: bool = False):
    service=_discovery_store();items=[]
    for obj in service.objects():
        if kind and obj['kind']!=kind:continue
        if q and q.casefold() not in json.dumps(obj,ensure_ascii=False).casefold():continue
        data=service.detail(obj['id'])
        if followed and not data['follow']:continue
        items.append({k:v for k,v in data.items() if k not in ('works','new_works')} | {'work_count':len(data.get('works',[])),'new_count':len(data['new_works'])})
    return {'objects':items,'scope':'搜索已保存的官方快照与本人录入；不是全网团队搜索。','live_refresh':os.environ.get('SRA_ALLOW_DISCOVERY_SOURCES')=='1'}

@app.get('/api/discovery/objects/{object_id}')
def discovery_detail(object_id: str):
    try:
        from core.workspace.discovery import work_key
        data=_discovery_store().detail(object_id)
        data['works']=[dict(w,key=work_key(w)) for w in data.get('works',[])]
        data['new_works']=[dict(w,key=work_key(w)) for w in data.get('new_works',[])]
        return data
    except KeyError:raise HTTPException(404,'对象不存在') from None

from core.workspace.discovery import ObjectInput as DiscoveryObjectInput
class DiscoverySave(BaseModel):
    object: DiscoveryObjectInput
    revision: int | None = None

@app.post('/api/discovery/objects')
def discovery_create(body: DiscoverySave):
    try:
        value=body.object.model_dump()
        if body.object.attachment_id:value['attachment_name']=_discovery_attachment_name(body.object.attachment_id)
        return _discovery_store().save_custom(value)
    except ValueError as e:raise HTTPException(409,str(e)) from None

@app.put('/api/discovery/objects/{object_id}')
def discovery_update(object_id: str,body: DiscoverySave):
    try:
        _discovery_store().get(object_id)
        value=body.object.model_dump()
        if body.object.attachment_id:value['attachment_name']=_discovery_attachment_name(body.object.attachment_id)
        return _discovery_store().save_custom(value,object_id,body.revision)
    except KeyError:raise HTTPException(404,'对象不存在') from None
    except ValueError as e:raise HTTPException(409,str(e)) from None

@app.post('/api/discovery/objects/{object_id}/follow')
def discovery_follow(object_id: str,body: dict):
    if not isinstance(body.get('active'),bool):raise HTTPException(422,'active须为布尔值')
    try:return _discovery_store().follow(object_id,body['active'])
    except KeyError:raise HTTPException(404,'对象不存在') from None
    except ValueError as e:raise HTTPException(409,str(e)) from None

@app.post('/api/discovery/objects/{object_id}/seen')
def discovery_seen(object_id: str):
    try:return _discovery_store().mark_seen(object_id)
    except KeyError:raise HTTPException(404,'对象不存在') from None

_DISCOVERY_NETWORK=threading.BoundedSemaphore(2)
@app.post('/api/discovery/objects/{object_id}/refresh')
def discovery_refresh(object_id: str):
    if not _DISCOVERY_NETWORK.acquire(blocking=False):raise HTTPException(429,'刷新任务较多，请稍后再试')
    try:
        from core.invocation_audit import AuditScope
        service=_discovery_store()
        with AuditScope(service.path,'discovery','discovery:'+uuid.uuid4().hex,limits={'source':1,'model':0}).activate():
            return service.refresh(object_id)
    except KeyError:raise HTTPException(404,'对象不存在') from None
    except ValueError as e:raise HTTPException(409,str(e)) from None
    finally:_DISCOVERY_NETWORK.release()

@app.post('/api/projects/{project_id}/discovery/add')
def discovery_add(project_id: str,body: dict):
    _require_project(project_id)
    try:
        from core.workspace.discovery import add_to_project
        obj=_discovery_store().detail(str(body.get('object_id','')))
        return add_to_project(_CONFIG.paths.project_db(project_id),obj,body.get('work_key'))
    except KeyError:raise HTTPException(404,'对象不存在') from None
    except ValueError as e:raise HTTPException(409,str(e)) from None

@app.get('/api/projects/{project_id}/discovery/materials')
def discovery_project_materials(project_id: str):
    _require_project(project_id)
    return {'requirements':KnowledgeStore(_CONFIG.paths.project_db(project_id),read_only=True).get_kv('discovery.requirements',[])}

@app.get('/api/projects/{project_id}/discovery/link-pdf')
def discovery_read_pdf_link(project_id: str,clue_id: str):
    _require_project(project_id)
    from core.workspace.discovery_links import read_link,LinkError
    try:return read_link(_CONFIG.paths.project_db(project_id),clue_id)
    except LinkError as exc:raise HTTPException(exc.status,str(exc)) from None

@app.post('/api/projects/{project_id}/discovery/link-pdf')
def discovery_link_pdf(project_id: str,body: dict):
    _require_project(project_id)
    from core.workspace.discovery_links import change_link,LinkError
    if 'pdf_id' not in body:raise HTTPException(422,'请选择PDF或明确解除关联')
    try:
        return change_link(_CONFIG.paths.project_db(project_id),str(body.get('clue_id','')),
                           body['pdf_id'],body.get('expected_revision'))
    except LinkError as exc:raise HTTPException(exc.status,str(exc)) from None


def _discovery_attachment_path(attachment_id):
    from hashlib import sha256
    if not re.fullmatch(r'[a-f0-9]{64}\.(?:pdf|txt)',attachment_id):raise HTTPException(404,'附件不存在')
    folder=_CONFIG.paths.projects/'.discovery-attachments'/sha256(_active_user().encode()).hexdigest()[:24]
    path=folder/attachment_id
    if not path.is_file():raise HTTPException(404,'附件不存在')
    return path

def _discovery_attachment_name(attachment_id):
    # Ownership is checked before opening the account-local metadata sidecar.
    path=_discovery_attachment_path(attachment_id)
    metadata=path.with_name(path.name+'.json')
    try:
        value=json.loads(metadata.read_text(encoding='utf8'))
        name=value.get('filename')
        if isinstance(name,str) and name:
            return name[:300]
    except (OSError,ValueError):
        pass
    return '旧附件（原名未保存）'

@app.post('/api/discovery/attachments')
async def discovery_upload_attachment(request: Request):
    _active_user()
    # Reuse bounded multipart reading; do not download the user's supplied URL.
    form=await request.form(max_files=1,max_fields=2,max_part_size=8*1024*1024)
    file=form.get('file')
    if not file or not hasattr(file,'read'):raise HTTPException(422,'请选择PDF或UTF-8文本附件')
    raw=await file.read(8*1024*1024+1)
    if not raw or len(raw)>8*1024*1024:raise HTTPException(413,'附件须为1字节至8MB')
    suffix=Path(file.filename or '').suffix.lower()
    if suffix not in ('.pdf','.txt'):raise HTTPException(422,'仅支持PDF或UTF-8文本')
    try:
        if suffix=='.pdf':
            from pypdf import PdfReader
            import io
            reader=PdfReader(io.BytesIO(raw))
            if len(reader.pages)>30:raise ValueError('最多30页；请上传最小原始附件')
            text='\n'.join(f'[p.{i+1}] '+(p.extract_text() or '') for i,p in enumerate(reader.pages))[:50000]
        else:text=raw.decode('utf-8-sig')[:50000]
    except Exception:raise HTTPException(422,'附件无法解析或超过30页，原链接可单独录入') from None
    from hashlib import sha256
    attachment_id=sha256(raw).hexdigest()+suffix
    folder=_CONFIG.paths.projects/'.discovery-attachments'/sha256(_active_user().encode()).hexdigest()[:24];folder.mkdir(parents=True,exist_ok=True)
    path=folder/attachment_id
    if not path.exists():
        temp=folder/(uuid.uuid4().hex[:12]+'.part');temp.write_bytes(raw);os.replace(temp,path)
    # Keep the original display name with the account-owned file, not in a
    # caller-controlled object field. The content hash remains the attachment ID.
    metadata=path.with_name(path.name+'.json')
    if not metadata.exists():
        temp=folder/(uuid.uuid4().hex[:12]+'.part')
        temp.write_text(json.dumps({'filename':Path(file.filename or '').name},ensure_ascii=False),encoding='utf8')
        os.replace(temp,metadata)
    return {'attachment_id':attachment_id,'filename':Path(file.filename or '').name,'excerpt':text,'verification':'用户上传附件；仅完成本地解析，未独立核验来源'}

@app.get('/api/discovery/attachments/{attachment_id}')
def discovery_attachment(attachment_id: str):
    return FileResponse(_discovery_attachment_path(attachment_id),media_type='application/pdf' if attachment_id.endswith('.pdf') else 'text/plain')

@app.get('/api/discovery/resources/challenge-24.pdf')
def discovery_seed_attachment():
    _active_user()
    return FileResponse(Path(__file__).resolve().parents[1]/'content/discovery/challenge-24.pdf',media_type='application/pdf')


# ===== 管理员后台 =====
# 权限判定全部在服务端：每个端点入口先过 _require_admin()。
# 前端隐藏入口只是体验优化，绝不是访问控制——直接 curl 这些路径同样要被拦住。

class _AdminGrantBody(BaseModel):
    """给某个用户发放/扣回科研点。"""

    model_config = {"extra": "forbid"}
    email: str = AuthField(min_length=3, max_length=254)
    amount: int = Field(ge=-1_000_000, le=1_000_000)
    reason: str = AuthField(default="", max_length=200)


class _AdminPasswordBody(BaseModel):
    model_config = {"extra": "forbid"}
    password: str = AuthField(min_length=8, max_length=256)


class _AdminFlagBody(BaseModel):
    model_config = {"extra": "forbid"}
    disabled: bool = True


def _apply_admin_emails(user_id: str, email: str) -> None:
    """按 ``SRA_ADMIN_EMAILS`` 把邮箱对应的账号标成管理员。

    为什么需要它：云端模式（线上）的账号行是登录时才由 ``upsert_cloud_user``
    建出来的，管理员标识没法在部署前预先写进库。没有这一步，站点所有者第一次
    登录进来就是个普通用户，管理后台的门永远打不开。

    只做「提升」，不做「降级」——降级交给管理员页面操作，避免一次配置笔误
    把所有人的权限一起抹掉。
    """
    raw = (getattr(_CONFIG.llm, "admin_emails", "") or "").strip()
    if not raw:
        return
    wanted = {item.strip().lower() for item in raw.split(",") if item.strip()}
    if not wanted:
        return
    try:
        normalized = email.strip().lower()
    except Exception:  # noqa: BLE001
        return
    if normalized in wanted and not _ACCOUNT_STORE.is_admin(user_id):
        if _ACCOUNT_STORE.set_admin(normalized, True):
            logger.info("按 SRA_ADMIN_EMAILS 授予管理员 email=%s", normalized)


def _require_admin() -> str:
    """校验当前用户是管理员，返回 user_id。

    三种情况一律 403（而不是 404）：这是登录后才知道的资源，
    隐藏「存在管理员页面」没有意义，反而让排障变难。
    """
    if not _needs_login():
        raise HTTPException(403, "管理员功能仅在账号模式下可用")
    user_id = _active_user()
    if not _ACCOUNT_STORE.is_admin(user_id):
        raise HTTPException(403, "需要管理员权限")
    return user_id


def _admin_email(user_id: str) -> str:
    row = _ACCOUNT_STORE.user_by_id(user_id) if hasattr(_ACCOUNT_STORE, "user_by_id") else None
    return (row or {}).get("email", "") or ""


def _admin_client_ip(request: Request) -> str:
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if forwarded:
        return forwarded
    return request.client.host if request.client else ""


def _audit(admin_id: str, action: str, *, target_id: str = "", target_email: str = "",
           detail: str = "", before_state: str = "", after_state: str = "", ip: str = "") -> None:
    """写一条管理员审计记录。

    审计写入失败不能把业务操作一起回滚——那会导致「操作成功但报错」的错觉。
    所以这里单独包一层：失败只记日志，不向上抛。
    """
    try:
        _ACCOUNT_STORE.audit(
            actor_id=admin_id, actor_email=_admin_email(admin_id), action=action,
            target_id=target_id, target_email=target_email, detail=detail,
            before_state=before_state, after_state=after_state, ip=ip,
        )
    except Exception:  # noqa: BLE001 - 审计失败不应影响主流程
        logger.warning("管理员审计写入失败 action=%s", action, exc_info=True)


@app.get("/api/admin/overview")
def admin_overview(request: Request):
    """全站概览：用户数、总余额、总消耗、项目数。"""
    _require_admin()
    data = _ACCOUNT_STORE.count_users()
    from core.llm.tokendance_catalog import credits_to_cny

    data["total_balance_cny"] = credits_to_cny(data["total_balance"])
    data["total_spent_cny"] = credits_to_cny(data["total_spent"])
    return data


@app.get("/api/admin/users")
def admin_users(q: str = "", limit: int = 100, offset: int = 0):
    """用户列表，支持按邮箱片段搜索。"""
    _require_admin()
    rows = _ACCOUNT_STORE.list_users(query=q, limit=min(max(limit, 1), 500),
                                     offset=max(offset, 0))
    from core.llm.tokendance_catalog import credits_to_cny

    # 项目数已经由 list_users 一次查好（避免 N+1），这里只把余额折算成元、
    # 把 SQLite 的 0/1 转成真正的布尔值给前端用。
    for row in rows:
        row["balance_cny"] = credits_to_cny(int(row.get("balance") or 0))
        row["disabled"] = bool(row.get("disabled"))
        row["is_admin"] = bool(row.get("is_admin"))
    return {"items": rows, "count": len(rows)}


@app.get("/api/admin/users/{email}")
def admin_user_detail(email: str, request: Request):
    """单个用户详情：余额、项目、最近流水。"""
    _require_admin()
    user = _ACCOUNT_STORE.user_by_email(email)
    if user is None:
        raise HTTPException(404, "账号不存在")
    from core.llm.tokendance_catalog import credits_to_cny

    ledger = _ACCOUNT_STORE.credit_usage(user["id"], 50)
    return {
        "user": {**user,
                 "disabled": bool(user.get("disabled")),
                 "is_admin": bool(user.get("is_admin")),
                 "balance_cny": credits_to_cny(int(user.get("balance") or 0))},
        "projects": _ACCOUNT_STORE.projects_of(user["id"]),
        "ledger": ledger,
        "spent": _ACCOUNT_STORE.credits_spent(user["id"]),
    }


@app.post("/api/admin/grant")
def admin_grant(body: _AdminGrantBody, request: Request):
    """发放（正数）或扣回（负数）科研点，必须填原因，全程留痕。"""
    admin_id = _require_admin()
    user = _ACCOUNT_STORE.user_by_email(body.email)
    if user is None:
        raise HTTPException(404, "账号不存在")
    reason = body.reason.strip()
    if not reason:
        raise HTTPException(422, "请填写调整原因（审计需要）")
    before = int(user.get("balance") or 0)
    try:
        after = _ACCOUNT_STORE.admin_grant(user["id"], body.amount, reason)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    _audit(admin_id, "credits.grant", target_id=user["id"], target_email=user["email"],
           detail=reason, before_state=str(before), after_state=str(after),
           ip=_admin_client_ip(request))
    return {"ok": True, "email": user["email"], "balance": after,
            "delta": after - before}


@app.post("/api/admin/users/{email}/disable")
def admin_disable_user(email: str, body: _AdminFlagBody, request: Request):
    """禁用 / 启用账号。禁用会同时撤销该用户全部会话。"""
    admin_id = _require_admin()
    user = _ACCOUNT_STORE.user_by_email(email)
    if user is None:
        raise HTTPException(404, "账号不存在")
    if user["id"] == admin_id and body.disabled:
        # 自己把自己禁用会直接锁死后台，没有第二个管理员时无法恢复
        raise HTTPException(422, "不能禁用当前登录的管理员账号")
    _ACCOUNT_STORE.set_disabled(user["id"], body.disabled)
    _audit(admin_id, "user.disable" if body.disabled else "user.enable",
           target_id=user["id"], target_email=user["email"],
           detail="禁用账号" if body.disabled else "启用账号",
           ip=_admin_client_ip(request))
    return {"ok": True, "email": user["email"], "disabled": bool(body.disabled)}


@app.post("/api/admin/users/{email}/password")
def admin_reset_password(email: str, body: _AdminPasswordBody, request: Request):
    """管理员重置密码。重置后该用户所有会话失效，需要重新登录。"""
    admin_id = _require_admin()
    user = _ACCOUNT_STORE.user_by_email(email)
    if user is None:
        raise HTTPException(404, "账号不存在")
    try:
        _ACCOUNT_STORE.reset_password(user["id"], body.password)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    _audit(admin_id, "user.password_reset", target_id=user["id"],
           target_email=user["email"], detail="管理员重置密码",
           ip=_admin_client_ip(request))
    return {"ok": True, "email": user["email"]}


@app.post("/api/admin/users/{email}/admin")
def admin_set_admin(email: str, body: _AdminFlagBody, request: Request):
    """授予 / 撤销管理员身份。

    这里复用 _AdminFlagBody 的 disabled 字段语义不合适，单独取用 body 的
    布尔值：grant=True 表示授予。为了接口清晰，用查询参数表达更直观——
    但为了和前端统一，这里约定 disabled 字段承载「撤销」语义。
    """
    admin_id = _require_admin()
    user = _ACCOUNT_STORE.user_by_email(email)
    if user is None:
        raise HTTPException(404, "账号不存在")
    grant = not body.disabled
    if user["id"] == admin_id and not grant:
        raise HTTPException(422, "不能撤销自己的管理员权限")
    _ACCOUNT_STORE.set_admin(user["email"], grant)
    _audit(admin_id, "user.grant_admin" if grant else "user.revoke_admin",
           target_id=user["id"], target_email=user["email"],
           detail="授予管理员" if grant else "撤销管理员",
           ip=_admin_client_ip(request))
    return {"ok": True, "email": user["email"], "is_admin": grant}


@app.get("/api/admin/ledger")
def admin_ledger(email: str = "", limit: int = 100):
    """按用户查科研点流水；不传邮箱则返回全站最近的流水。"""
    _require_admin()
    if email.strip():
        user = _ACCOUNT_STORE.user_by_email(email)
        if user is None:
            raise HTTPException(404, "账号不存在")
        return {"items": _ACCOUNT_STORE.credit_usage(user["id"], min(max(limit, 1), 500))}
    return {"items": _ACCOUNT_STORE.recent_ledger(min(max(limit, 1), 500))}


@app.get("/api/admin/audit")
def admin_audit(limit: int = 100, offset: int = 0, action: str = ""):
    """管理员操作审计日志（append-only）。"""
    _require_admin()
    return {"items": _ACCOUNT_STORE.audit_log(
        limit=min(max(limit, 1), 500), offset=max(offset, 0), action=action)}


@app.get("/admin")
def admin_page():
    """管理员后台页面本身。真正的权限校验在各接口，这里只负责把页面发出去。"""
    if not _needs_login():
        raise HTTPException(404, "Not Found")
    return FileResponse(Path(__file__).resolve().parent / "static" / "admin.html")
