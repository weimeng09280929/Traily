# TokenDance 深度接入

> 记录本系统与 TokenDance 网关 / 开放平台的对接范围、实现位置与验证方式。
> 对应官方文档：https://tokendance.space/docs/ai-integration.md

## 一、整体结构

系统把 TokenDance 当作**唯一模型出口**：模型调用走 OpenAI 兼容网关，余额、密钥、
用量、充值走开放平台 API。用户有两条付费路径，优先级如下。

| 路径 | 谁付费 | 服务端行为 |
| --- | --- | --- |
| 自带 key（粘贴 `sk-...` 或 OAuth 授权） | 用户自己的 TokenDance 账户 | 加密存库，调用时优先用它，**不扣科研点** |
| 站点共享额度 | 站点账户 | 扣用户科研点（1 科研点 = 100 微元），新用户初始 2000 点 |

```
用户请求 /api/chat
  └─ billing.invoke()
       ├─ 取 key：用户自带 key 优先，否则站点 key
       ├─ gateway_hints()：拼会话粘滞 / 应用归因 / 降级链 / 供应商路由
       ├─ registry.complete() → openai_provider（extra_body 透传网关私有字段）
       └─ 记一次扣点流水（仅站点额度路径）
```

## 二、已接入的能力

### 1. 模型目录与降级

`core/llm/tokendance_catalog.py` 维护可用模型清单（档位 / 上下文 / 输入输出单价），
`fallback_chain()` 生成降级链，规则有两条硬约束：

- **绝不向上一档降级**。`fast` 档失败后升到 `flagship`，单次成本是原来的几十倍，账单会炸。
- **上下文不能缩水**。候选模型上下文低于主模型（或低于 128K）就排除——切过去也装不下。

实测：

```
deepseek-v4.1-flash-1017 (balanced) -> glm-5.3-flash, ernie-5.5-flash-preview   同为 balanced
kimi-k3.1-pro            (flagship) -> mimo-v2.6-pro, minimax-m4                同为 flagship
minimax-m3.1-flash       (fast)     -> ling-3.1-flash, qwen3.5-flash             同为 fast
```

降级链通过请求体 `models: [...]` 下发（**不是** OpenAI 标准参数，必须走 `extra_body`）。
`body_extras()` 会剔除主模型自己——否则网关在失败后会把同一个模型再试一次，白等一轮超时。

### 2. 会话粘滞

`gateway_hints.new_session_id()` 生成 `sra-` 前缀的会话标识，随 `X-Session-ID` 头下发，
网关在同一会话内命中 prompt cache 时输入按更低价格计费。

前端把标识存在 `localStorage`（12 小时轮换），**不是每次新生成**——多轮对话跨页面刷新时
换 ID 等于换会话，缓存全部作废，省钱效果归零。后端 `normalize_session_id()` 会校验格式，
不合法就静默丢弃，绝不因此拒绝请求。

### 3. 供应商路由

请求体 `provider: {order, only, ignore, allow_fallbacks}`，由 `core/config.py` 三个
逗号分隔字段控制，默认全空（交给网关默认策略）：

```python
tokendance_provider_order: str = ""    # 优先级顺序
tokendance_provider_only: str = ""     # 白名单
tokendance_provider_ignore: str = ""   # 黑名单
```

只有定位「某家上游超时拖慢整条链路」时才需要收紧。全空时请求体只带 `models`，
不额外发 `provider`。

### 4. 错误恢复与限流

网关在失败时回 `TokenDance-Recovery-Action` 响应头，取值三种：

| 值 | 含义 | 用户要做什么 |
| --- | --- | --- |
| `top_up_balance` | 账户余额不足 | 充值 |
| `reauthorize_api_key` | 密钥失效 | 重新授权 |
| `api_key_quota` | 周期额度用尽 | 等周期刷新或换 key |

`openai_provider._translate_error()` **优先读响应头而不是解析错误文案**——文案会变，头不会。
识别到恢复动作就抛 `LLMGatewayError`，`/api/chat` 把它转成 502 并附 `X-SRA-Recovery-Action`
响应头，前端据此给出可照做的提示，而不是一句「模型调用失败」。

限流：用户维度 500 RPM、Key 维度 500 RPM。`/usage` 同用户 **1 秒 1 次**，
所以前端「对账」做成手动按钮，自动刷新会把自己刷成 429。

### 5. OAuth 式授权（S256 PKCE）

完整 PKCE 流程，`code_verifier` **只存服务端**（按 `state` 索引，10 分钟过期，取出即删）。

```
POST /api/credits/oauth/start     → 生成 verifier+challenge+state，返回授权页地址
浏览器跳转 tokendance.space/auth?code_challenge=...&code_challenge_method=S256&state=...
授权后回调 /oauth/callback?code=...&state=...
POST /api/credits/oauth/exchange  → 凭 code+state 换 key，加密落库
```

关键约束：

- `code_verifier` 43–128 字符 `[A-Za-z0-9-._~]`，实现用 32 字节随机数 base64url 去填充 = 43 字符
- `code_challenge = base64url(sha256(verifier))` 去填充
- 授权码 10 分钟过期、**只能交换一次** → `take_pkce()` 取出的同时立刻删除
- verifier 绝不回给前端，否则前端 JS 能自己完成交换，等于把用户钱包交给浏览器

回调地址优先取 `SRA_PUBLIC_BASE_URL`；没配则依次回落到 `X-Forwarded-Host/Proto`、
再回落到 `request.base_url`。反向代理后面 `base_url` 可能拿到内网地址，用户根本回不来。

### 6. 开放平台对账

| 端点 | 用途 | 说明 |
| --- | --- | --- |
| `GET /api/credits/key/info` | 密钥名称 / 限额 / 有效期 / RPM | `quota_limit` 为 `null` 表示**不限额**，不是 0 |
| `GET /api/credits/key/balance` | 账户余额（元） | 微元折算，保留微元原值 |
| `GET /api/credits/key/usage` | 真实调用记录 | 与本站流水互相印证 |
| `POST /api/credits/key/verify` | 查一次余额确认 key 还有效 | — |

这几个接口都要求「用户已接入自己的 key」，查的是**用户自己账户**的余额——
站点共享 key 的余额跟这些用户没关系，所以未接入时直接 404。

### 7. 站内充值

```
POST /api/credits/topup              body {"amount": 整数元 1–100000}
GET  /api/credits/topup/{session_id} 轮询状态
```

状态机：`pending` / `paid` / `failed` / `closed` / `refunded`。
PC 端渲染 `payment_url` 二维码（`web/static/qrcode.js`，零依赖自实现），
移动端用 `alipay_url` 深链。

`fetch_payment_status()` 会校验 `status_url` 必须以 `portal_base` 开头——
否则用户能让我们带着 key 请求任意地址。

## 三、实现位置

| 文件 | 职责 |
| --- | --- |
| `core/llm/gateway_hints.py` | 会话粘滞 / 应用归因 / 降级链 / 供应商路由 → 请求头与请求体 |
| `core/llm/tokendance_catalog.py` | 模型清单、单价、降级链生成 |
| `core/llm/tokendance_client.py` | 开放平台与 OAuth 服务端客户端（PKCE、余额、用量、充值） |
| `core/llm/billing.py` | `invoke()` 统一入口，组装 hints、记扣点流水 |
| `core/llm/providers/openai_provider.py` | `extra_body` 透传网关私有字段、错误翻译 |
| `core/local_accounts.py` | schema v3：`oauth_pkce` 表、`user_keys` 表 |
| `web/api.py` | 8 个新端点 + `/oauth/callback` 落地页 |
| `web/static/credits.js` | 会话 ID、钱包面板、对账、充值、OAuth 按钮 |
| `web/static/oauth-callback.html` | 回调落地页（读 `code`/`state`，走 XHR 交换） |
| `web/static/qrcode.js` | 极简二维码编码器（字节模式 + 纠错 M + 版本 1–10） |

## 四、验证记录

- **端到端 API 测试 29/29 通过**：OAuth 响应绝无 `code_verifier`、错误 state 返回 422、
  授权码一次性消费、支付查询拒绝外部 URL、未接入 key 时开放平台接口 404。
- **浏览器验证 21/21 通过**：徽章、抽屉、OAuth 按钮、26 个模型单价、钱包详情展开、
  对账/充值按钮、充值面板、二维码渲染（111×111）、1440 宽度无横向溢出、零 JS 异常。
- **真实调用**：网关接受 `models` 字段并正常返回，扣点 `2000 → 1997`，每次调用只记一条流水。
- **实测请求头/体**：

  ```
  x-session-id: sra-1122334455
  x-app-url: https://sci.example.com
  body keys: ['max_tokens','messages','model','models','stop','temperature']
  models: ['glm-5.3-flash','ernie-5.5-flash-preview']
  ```

- **二维码**：矩阵与标准库 `qrcode` 逐位完全一致（diff=0），5 个真实用例 + 7 个版本用例
  全部被 OpenCV 成功解码。
- **schema v2→v3 在线升级**：`PRAGMA user_version` 2→3，`oauth_pkce` 表建立，
  既有余额与用户数据完整保留。

## 五、部署需要配置的环境变量

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `TOKENDANCE_API_KEY` | 是 | 站点共享 key（`sk-...`） |
| `SRA_PUBLIC_BASE_URL` | 公网必填 | OAuth 回调根地址，如 `https://your.host`。不配会回落到代理头，再回落到请求 origin |
| `TOKENDANCE_APP_URL` | 否 | 应用归因，随 `X-App-URL` 下发 |
| `TOKENDANCE_BASE_URL` | 否 | 网关地址，默认 `https://tokendance.space/gateway/v1` |

## 六、已知边界

- **二维码版本上限 10**（214 字节）。支付链接远超这个长度时 `render()` 会抛错，
  需要扩版本表；当前 TokenDance 支付链接实测在容量内。
- **`/usage` 1 秒 1 次限流**，所以对账是手动触发而非自动刷新。
- **降级链只向下**，因此 `fast` 档模型全线故障时不会自动升到 `flagship` 保可用性——
  这是刻意选择：宁可让用户看到「稍后重试」，也不能让账单悄悄翻几十倍。
