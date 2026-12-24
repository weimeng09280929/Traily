# 双论文全文比较输出预算验收

2026-12-03 · Scientific Agent 隔离工作台

双论文全文比较现在最多使用 24,576 输出 token，并保留原有单次输入边界。Wilson／Polisis 从两次独立的空白网页会话提交固定问题，SDK 两次均生成 `max_tokens=24576`。两次响应均由本地模拟传输返回，真实模型调用为 **0**。

## 预算与边界

只改动 `full_paper_comparison` 的路由上限和预算计算。继续用原算法为产品指令、结构化契约及封装预留空间。先用旧输出预算计算可接受的最大输入，再按剩余空间提高本次输出预算。输入不缩减，请求不拆分。同一提交始终关闭自动重试。 [路由配置](../../config/tasks.yaml) · [预算计算](../../core/workspace/paper_comparison.py)

|当前路由的提示正文（UTF-8 字节）|处理方式|
|---|---|
|≤ 200,452|`max_tokens=24576`|
|200,453–212,740|随剩余空间降低，在原边界处恰好 `max_tokens=12288`|
|> 212,740|提交前返回 422，提供方未被调用|

API 回归用实际生成的正文长度构造边界，覆盖可用输出空间 24,576、24,575、18,000、12,288、12,287 五种情况。前四种均沿正常消息入口提交全文，分别采用对应预算、保持温度 0.2 并关闭自动重试。最后一种超出旧边界一个字节，在调用前被拦截。 [边界用例](../../tests/test_two_paper_comparison.py)

## 正常网页路径与实际 SDK 请求

进入隔离项目的空白研究对话，从「文献与报告」勾选两篇论文，返回对话后提交固定问题。两个回放均使用 `full_paper_comparison`、`deepseek-v4.1-flash-1017`、温度 `0.2`。守卫在 SDK 序列化之后核对请求字段及产品指令，与上次真实请求相同的还有提问和论文顺序。两个会话的历史为空，证据编号按本轮重新绑定。

两次提示正文均为 **175,787 UTF-8 字节**。按物理页从实际 SDK 正文重组 116 个片段，与已上传原件的逐页抽取结果及冻结的页文本哈希逐项相等。 [完整回放 SDK 请求](run-20261203-112952-574/complete-sdk-request.json) · [逐页覆盖和文字哈希](run-20261203-112952-574/complete-coverage.json)

|论文|paper_id|上传原件 SHA-256|实际送达|
|---|---|---|---|
|Wilson|`paper_de99a5e01274`|`18e4e3410169571abdc8b86efa8250111e13556e801fe51adcee4ea1f190f963`|物理页 1–11，38 段|
|Polisis|`paper_3b909f68ac6b`|`805b0e28348de8fd75945f35c6be139b7386ea3b9f1ac88df328ec4398637205`|物理页 1–19，78 段|

## 页面回放

|回放|网页与保存状态|调用|
|---|---|---|
|上次真实的 `length` 响应|保留原始残片、结束原因和历史用量。终态 `failed`，原因为 `output_truncated`。页面明确提示达到输出上限，原问题保留，未保存残缺回复。 [页面截图](run-20261203-112952-574/01-output-truncated.png) · [SDK 响应](run-20261203-112952-574/length-sdk-response.json) · [终态与审计](run-20261203-112952-574/length-web-terminal.json)|SDK 1 次，自动重试 0|
|完整固定响应|终态 `completed`，保存并展示研究目标、数据、方法、评价。点击同一评价行中的引文，按 Wilson 第 8 页 → 第 9 页 → Polisis 第 6 页 → Wilson 第 9 页跳转。核对了右侧题名、物理页、实际 PDF 字节哈希、历史文字快照。截图显示 Wilson 的划分和表 3，以及 Polisis 的指标正文和脚注。 [完整回答](run-20261203-112952-574/03-complete-answer.png) · [Wilson 划分](run-20261203-112952-574/04-wilson-split.png) · [Wilson 表 3](run-20261203-112952-574/05-wilson-table.png) · [Polisis 指标](run-20261203-112952-574/06-polisis-metrics.png) · [逐条验证](run-20261203-112952-574/browser-proof.json)|SDK 1 次，自动重试 0|

正式验收两条消息各到达一次进程内 `httpx.MockTransport`。调试过程中另有一个独立会话回放了 `length`，首次测试脚本把预期的 HTTP 502 当成失败，修正了脚本对终态的检查后用新会话完成正式回放。真实外发始终为 0。既有首轮真实失败记录及原守卫保留，已核对原始输入、输出和终态文件哈希未变。 [新调用台账](run-20261203-112952-574/sdk-attempts.jsonl) · [首次真实失败报告](../full-paper-comparison-live/first-live-report.md) · [隔离实例关闭回执](run-20261203-112952-574/shutdown.json)

## 回归结果

55 项通过，失败、错误和跳过均为 0。覆盖双论文比较 11 项、单篇通读 2 项、问题引导阅读 35 项、发现结果的阅读解析 7 项。 [JUnit 回执](regression-final.xml)

## 科学复验与阶段决定

两路语料的用途、两篇方法的关系、F1 的可比边界均待新的单次真实调用验收。实际网关是否接受 24,576 token 及首答是否完整，需要取得该次网关回执。收到明确授权后，在空白会话提交原题，保存实际模型、结束原因、推理与总输出用量，并点击双方引文核对三项。页面若超时，按同一请求号只读查询。三项全部通过才进入 4B。若再次返回 `length`，停止增加预算，单独验证 TokenDance 对当前模型的推理强度或开关参数是否透传。

## 复现

在仓库根目录使用现有虚拟环境、隔离资料和浏览器依赖。新版守卫只连进程内模拟传输。网页脚本在独立端口运行并按时间创建新证据目录。 [离线守卫](replay_server.py) · [网页步骤](replay_web.cjs) · [启动与关闭脚本](replay.ps1)

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File docs/full-paper-comparison-budget/replay.ps1

New-Item -ItemType Directory -Path .pytest_cache/full-paper-comparison-budget -Force | Out-Null
.\venv\Scripts\python.exe -m pytest -q tests/test_two_paper_comparison.py tests/test_full_paper.py tests/test_question_guided_paper_reading.py tests/test_discovery_reading_resolution.py --basetemp=.pytest_cache/full-paper-comparison-budget/backend
```
