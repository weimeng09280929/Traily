# 管理员后台使用说明

管理员后台是站点所有者自己的操作面板：给用户发科研点、查流水、看审计、管账号。
入口只有管理员可见，普通用户看不到入口，直接敲 `/admin` 也会被服务端挡回去。

> 前置条件：只在 `SRA_AUTH_MODE=accounts`（或 `cloud`）下可用。
> `local` 免登录模式没有「用户」这个概念，所有管理接口一律 403。

---

## 一、成为管理员

管理员标识存在账号库 `users.is_admin`（schema v4 起）。给某个账号升权：

```bash
# 用 venv 的 python，系统 python 缺 argon2
./venv/Scripts/python.exe -c "
from core.local_accounts import AccountStore
import os
from pathlib import Path
ws = Path(os.environ['LOCALAPPDATA'])/'ScientificAgent'/'account-workspace'
AccountStore(str(ws/'accounts.db')).set_admin('you@example.com', True)
"
```

登录后刷新页面，账号区会出现「管理后台」按钮。改完 `is_admin` 不需要重启服务，
每次请求都会现查一次。

---

## 二、页面能做什么

### 概览卡片

四个数字：用户数（含管理员数 / 禁用数）、项目总数、全站科研点余额、全站累计消耗
（附人民币折算，1 科研点 = ¥1）。

### 面板一：用户与额度

按邮箱模糊搜索，列出每个用户的邮箱、角色、余额、已用、项目数、注册时间、状态。

点某一行打开**详情**：

- 余额与最近 50 条流水（含 `initial` 初始发放、`call` 调用消耗、`admin_grant:*` 调整）
- 名下项目列表，点进去直接跳该项目
- 三个开关：禁用 / 启用（同时撤销全部会话）、授予 / 取消管理员、重置密码

点「发放」打开发放对话框：填数量（正数发放、负数扣回）+ 原因（必填）。
有 100 / 500 / 1000 / 2000 四个快捷量。

### 面板二：全站流水

全站或按用户筛选的科研点流水，带邮箱、变动量、余额、原因、时间。
用于核对「这个点数是怎么没的」。

### 面板三：操作审计

**append-only**，只增不改不删。记录每次发放、禁用、改密、授管理员操作的操作人、
目标、原因、前后状态、IP、时间。这是管理员自己也要被审计的机制。

---

## 三、管理员免扣科研点

管理员调用 LLM **不消耗科研点**：不预扣、不结算、不写扣费流水。

理由很直接——站点的额度在站点 key 上，key 里余额没用完就能一直用，
没必要在自己的系统里给自己再记一遍账。前端仍会显示「本次用量」，
但余额不动。

普通用户照常扣：预扣 → 调用 → 按实际用量结算，只写**一条** `call` 流水。

---

## 四、接口清单

所有端点都过 `_require_admin()`，未登录 401、非管理员 403。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/admin/overview` | 全站统计 |
| GET | `/api/admin/users` | 用户列表（`?q=` 模糊搜索） |
| GET | `/api/admin/users/{email}` | 用户详情 |
| POST | `/api/admin/grant` | 发放/扣回，`reason` 必填 |
| POST | `/api/admin/users/{email}/disable` | 禁用/启用（撤销会话） |
| POST | `/api/admin/users/{email}/password` | 重置密码（撤销会话） |
| POST | `/api/admin/users/{email}/admin` | 授予/取消管理员 |
| GET | `/api/admin/ledger` | 全站流水（`?email=` 筛选） |
| GET | `/api/admin/audit` | 审计日志 |
| GET | `/admin` | 管理页面 |

`POST` 需要 `X-SRA-CSRF` 头，值取自 `/api/auth/me` 返回的 `csrf_token`。

---

## 五、设计上的几个约束

**服务端逐请求校验，前端隐藏只是体验优化。** 隐藏按钮不等于权限控制，
每个端点进来第一件事都是 `_require_admin()`。

**不能禁用/降权自己。** 没有第二个管理员时，这等于把自己锁在门外。
接口层面直接 422 拒绝。

**审计写失败不回滚业务。** 审计单独包一层 try/except，写失败只记日志。
否则会出现「点数发出去了但接口报错」的错觉，反而更危险。

**「已用」只算真实调用消耗。** `reason IN ('call','call_failed')`，
不含管理员扣回。否则一次误发扣回会让对账完全看不懂。

**归属迁移用 `INSERT OR IGNORE`。** 重复跑同一个迁移脚本不报错，
也不会把已有归属悄悄改到别人名下。

---

## 六、本地数据迁移（已完成，留作记录）

把免登录模式堆积在仓库根目录的项目搬进某个账号：

```python
# 1. 列出源项目（排除 _test 和空库）
# 2. shutil.copytree 到 <workspace>/projects/<project_id>
# 3. claim_projects(user_id, [ids...]) 登记归属
```

2026-12-24 执行结果：**13 个项目 / 11 个会话 / 117 条消息 / 116 篇论文**，
逐项目校验 `sra_conversations` / `sra_chat_messages` / `papers` / `ideas` /
`claims` / `artifacts` 计数，**13/13 与源完全一致**。

---

## 七、常见问题

**管理入口不显示？** 该项目文件版本需含 `admin-entry` 按钮，且
`/api/auth/me` 返回 `user.is_admin: true`。刷新一次页面即可。

**发放提示「原因必填」？** 故意设计。没有原因的额度变动日后无从追溯。

**旧账号库能用吗？** 能。`check_schema()` 会逐级递进升级（v1→v2→v3→v4），
升级前请先备份 `accounts.db`。
