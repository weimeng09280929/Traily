"""WorkBuddy 云数据库同步（账号与项目归属镜像）。

设计取舍：

* **真相在本地 SQLite**。项目正文、阶段产物、运行记录都留在磁盘上，
  云端只镜像「哪个账号存在、哪个项目属于谁」这类关系数据。
  这样云端临时不可用时，应用照常能跑，只是这层镜像暂时落后。
* **所有写操作都是尽力而为**：失败只记一条警告，不抛出、不阻塞登录或建项目。
  用户不该因为一次网络抖动就登不进来。
* **不写任何密码材料**：云端表里只有 id、邮箱和时间戳。

接口约定（与云服务 SDK 的 CLOUD_MODULE_PATHS.database 一致）：
    POST   {endpoint}/.cloud/database/rest/{table}      -> 插入
    PATCH  {endpoint}/.cloud/database/rest/{table}?{filter}
    DELETE {endpoint}/.cloud/database/rest/{table}?{filter}
底层是 PostgREST，过滤语法为 `列=eq.值`。
表级写权限必须显式 GRANT 给 anon/authenticated，否则报 42501。
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

_LOG = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 8
_DB_PREFIX = "/.cloud/database/rest"


def _endpoint() -> str:
    return (os.environ.get("WB_CLOUD_ENDPOINT") or "").strip().rstrip("/")


def _key() -> str:
    return (os.environ.get("WB_CLOUD_PUBLISHABLE_KEY") or "").strip()


def configured() -> bool:
    """云端数据库是否可用。未配置时所有同步静默跳过。"""
    return bool(_endpoint() and _key())


def _request(method: str, table: str, *, payload: Any = None,
             filter_: dict[str, str] | None = None,
             prefer: str = "") -> bool:
    """向云数据库发一个请求，返回是否真的改动了数据。

    任何异常都在这里被吞掉并降级为 False —— 调用方按「尽力而为」处理。
    """
    if not configured():
        return False
    url = f"{_endpoint()}{_DB_PREFIX}/{table}"
    if filter_:
        url += "?" + urllib.parse.urlencode(filter_)
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {
        "x-wb-webapp-access-key": _key(),
        "Accept": "application/json",
        # 要求回传受影响的行：PostgREST 在「匹配 0 行」时也返回 204/200，
        # 只看状态码会把「什么都没改」误判成成功（实测踩到）。
        "Prefer": prefer or "return=representation",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            raw = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        # 只记状态码，不记响应体：里面可能回显邮箱等字段
        _LOG.warning("云数据库同步失败 table=%s status=%s", table, exc.code)
        return False
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        _LOG.warning("云数据库不可达 table=%s reason=%s", table, type(exc).__name__)
        return False
    if method == "DELETE":
        return True
    # 空数组意味着没有命中任何行，对 PATCH 来说就是「没改成」
    return bool(raw.strip() and raw.strip() not in {"[]", "{}", "null", ""})


def _upsert(table: str, payload: dict[str, Any], key: str) -> bool:
    """PostgREST 原生 upsert：on_conflict 命中主键时合并更新。

    比「先 PATCH 再 POST」可靠：PATCH 命中 0 行不会报错，容易把没写入
    当成写成功；这里一条请求就能确定落库。
    """
    if not configured():
        return False
    url = f"{_endpoint()}{_DB_PREFIX}/{table}"
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, method="POST",
        headers={
            "x-wb-webapp-access-key": _key(),
            "Content-Type": "application/json",
            "Accept": "application/json",
            # 冲突时走 UPDATE，并回传受影响行以确认真的写入
            "Prefer": "resolution=merge-duplicates,return=representation",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            raw = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        _LOG.warning("云数据库写入失败 table=%s status=%s", table, exc.code)
        return False
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        _LOG.warning("云数据库不可达 table=%s reason=%s", table, type(exc).__name__)
        return False
    return bool(raw.strip() and raw.strip() not in {"[]", "{}", "null"})


def upsert_account(user_id: str, email: str) -> bool:
    """把账号镜像到云端。已存在则更新邮箱与活跃时间。"""
    if not configured() or not user_id or not email:
        return False
    return _upsert("sra_accounts", {
        "user_id": user_id, "email": email, "last_login_at": _now_iso(),
    }, "user_id")


def record_project(project_id: str, owner_id: str, title: str = "") -> bool:
    """登记项目归属。项目被创建或重命名时调用。"""
    if not configured() or not project_id or not owner_id:
        return False
    return _upsert("sra_projects", {
        "project_id": project_id, "owner_id": owner_id,
        "title": title, "updated_at": _now_iso(),
    }, "project_id")


def forget_project(project_id: str) -> bool:
    """项目删除时同步清理。"""
    if not configured() or not project_id:
        return False
    return _request("DELETE", "sra_projects", filter_={"project_id": f"eq.{project_id}"})


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()
