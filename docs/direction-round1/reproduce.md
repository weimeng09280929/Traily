# 复核环境、测试和改动

[第一轮复核首页](README.md) · [实测回执](receipts.md) · [目录核对](catalog.md)

## 正常网页入口

在仓库根目录使用 PowerShell 和已有虚拟环境。每次复测都使用新的临时目录，保留之前的回执。下面命令只监听本机，允许显式书目查询和已有官方榜题来源，关闭模型。打开 [http://127.0.0.1:8666/](http://127.0.0.1:8666/) 后从研究对话开始。结束时使用 Ctrl+C。交接时测试实例已关闭。

```powershell
$run = Join-Path ([IO.Path]::GetTempPath()) ("sra-r1-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $run | Out-Null
$env:SRA_CHANNEL_DATA_DB = Join-Path $run 'annual.sqlite'
$env:PYTHONIOENCODING = 'utf-8'
& venv/Scripts/python.exe -m tools.serve_local --mode demo --data-root (Join-Path $run 'demo') --port 8666 --allow-live-bibliography --allow-live-challenges
```

- 没有方向时点“我只有专业，还没想好方向”，输入“我学信息安全，还没想好”。在目录中选 App 隐私政策用途问题，主动查找。自由输入的完整用例见[回执](receipts.md)。
- 在同一条消息中点“查发表依据”。单源候选可对照原文后手动确认或主动自动核验。进入原文会打开浏览器标签。外站可能需要人工验证或机构访问。
- 两篇并排比较时只读取当前资料。选定来源后点“保存所选资料”，重开会话。更正测试应在独立项目中操作，勿修改已有正式记录。

## 自动化复现

下列命令使用仓库已有 Python 环境、Node、Playwright 和本机 Edge。若本地 Node 已能直接加载 Playwright，可省略前两行。每个浏览器脚本自行启动并关闭隔离服务。运行前先建立上面的 `$run` 和环境变量，并退出手动启动的实例。

```powershell
$framework = (Get-Content -LiteralPath "$HOME/.cache/codex-runtimes/codex-primary-runtime/selected-framework" -Raw).Trim()
$env:NODE_PATH = Join-Path $framework 'dependencies/node/node_modules'
node tests/direction_sources_browser.cjs "$run/live" live privacy,free,android,image
node tests/direction_sources_browser.cjs "$run/replay" replay
node tests/major_catalog_browser.cjs "$run/catalog"
node tests/direction_discovery_browser.cjs "$run/discovery"
node tests/direction_practice_browser.cjs "$run/practice"
node tests/direction_official_challenges_browser.cjs "$run/challenge"
node tests/direction_figure_browser.cjs "$run/figure"
```

第一条脚本访问真实上游，不会把指定论文塞入返回列表。上游结果顺序可能变化。指定作品缺失、服务拒绝或超时需单独检查，不能以回放顶替。可单独传 `android` 或 `image` 到新的输出目录。第二条只使用受控记录，包括合成分区与隔离上传 PDF。后续五个脚本的外部访问和夹具见[实测回执](receipts.md)。

### 离线回归

在新的 PowerShell 会话中指定短而独立的临时目录，避免 Windows 路径过长。仅对新建路径使用 pytest 的 `--basetemp`。

```powershell
$run = Join-Path ([IO.Path]::GetTempPath()) ("sra-" + [guid]::NewGuid().ToString("N").Substring(0,8))
New-Item -ItemType Directory -Path $run | Out-Null
$env:TEMP = $run
$env:TMP = $run
$env:SRA_CHANNEL_DATA_DB = Join-Path $run 'isolated-empty.sqlite'
$env:PYTHONIOENCODING = 'utf-8'
$env:SRA_WEB_SKIP_GUARD = '1'
$env:SRA_WEB_SKIP_PROJECT_SCAN = '1'
$env:SRA_DRY_RUN = 'true'
$tests = @(
  "tests/test_direction_sources.py", "tests/test_direction_discovery.py", "tests/test_major_catalog.py",
  "tests/test_direction_practice.py", "tests/test_direction_figure_reading.py", "tests/test_direction_official_challenges.py",
  "tests/test_channel_evaluation.py", "tests/test_paper_identity.py", "tests/test_discovery_work_identity.py",
  "tests/test_discovery.py", "tests/test_discovery_links.py", "tests/test_discovery_attachment_challenges.py",
  "tests/test_discovery_reading_resolution.py", "tests/test_local_account_isolation.py", "tests/test_research_tasks.py",
  "tests/test_project_conversations.py", "tests/test_local_source_launcher.py", "tests/test_question_guided_paper_reading.py",
  "tests/test_conversation_moves.py", "tests/test_conversation_move_review.py", "tests/test_full_paper.py",
  "tests/test_two_paper_comparison.py"
)
& venv/Scripts/python.exe -m pytest @tests --basetemp="$run/checks" -q --disable-warnings --tb=short
```

**最终结果**　22 个模块，325 项通过，耗时 637.93 秒。pytest 汇总 2,182 个警告，未逐一解决。此前的 324 项和 49 项重叠子集不累加。只覆盖上述模块。10 个相关网页和测试脚本通过 `node --check`。两份 CCF 产物已在独立目录重新计算并比较 SHA-256。

曾复现一条已有的摘录变更回归失败。使用改动前的会话与发现代码也能复现。其中生成阶段的断言要求选中指定摘录，但默认问候 `hello` 没有命中。测试查询改为夹具中真实存在的 `Original offline excerpt`，未放松旧建议失效、409 冲突与原数据不变等断言，未改变生产阅读规则。练习外链测试增加了目标响应状态和内容类型检查。回放脚本新增链接断言时曾引用另一分支变量，修复后已分别跑过真实期刊与受控回放。

## 本轮修改范围

基线为 `feat/code-update-v2` 的 `2249472` 以及开始时已有的本地变更，分支当时已领先上游 4 个提交。按动工前文件副本和 Git 状态核对，原状态中的条目均保留。未重置、暂存、提交、推送或部署。新文件和原有未跟踪文件也参与本轮运行，单看 `git diff` 看不全。

| 范围 | 路径 |
| --- | --- |
| 来源元数据 | `core/tools/bibliography.py`、`core/tools/openalex_search.py`、`core/tools/crossref_search.py` |
| 推荐、快照和阅读 | `core/workspace/direction_discovery.py`、`core/workspace/direction_sources.py`、`core/workspace/direction_practice.py`、`core/workspace/conversations.py` |
| 身份、评价与去重 | `core/workspace/paper_identity.py`、`core/workspace/channel_evaluation.py`、`core/workspace/discovery.py`、`core/workspace/discovery_links.py` |
| 目录与内容 | `tools/audit_direction_catalog.py`、`content/channel-evaluations/ccf-verified-20261222.json`、`content/discovery/major-catalog.json`、`content/discovery/publication-types.json`、`content/discovery/practice-privacy-2026-12-23.json` |
| 项目接口 | `web/api.py`、`web/conversation_api.py` |
| 网页 | `web/static/index.html`、`web/static/conversation-home.js`、`web/static/paper-identity.js`、`web/static/channel-evaluation.js`、`web/static/direction-sources.js`、`web/static/direction-sources.css` |
| 新增测试 | `tests/test_direction_sources.py`、`tests/direction_sources_browser.cjs`、`tests/direction_sources_server.py` |
| 原有自动化 | `tests/test_channel_evaluation.py`、`tests/test_direction_figure_reading.py`、`tests/test_project_conversations.py`、`tests/major_catalog_browser.cjs`、`tests/direction_discovery_browser.cjs`、`tests/direction_practice_browser.cjs`、`tests/direction_official_challenges_browser.cjs`、`tests/direction_figure_browser.cjs` |
| 交接 | `docs/direction-round1/` 下四份 Markdown 和 `docs/images/direction-round1/` 下 46 张原始界面截图。按原忽略规则，机器可读的 `ccf-comparison.json` 另随离线复核包提供。 |

### 开发复核要点

- 在项目的会话消息下，`GET /sources` 合并当时推荐和项目当前身份。`PUT /sources` 按消息校验选择、版本号和理由，以事务保存。相同选择及理由重复提交保持原版本。
- `GET /directions/{candidate_id}/identity` 只读候选或既有身份。`PUT` 校验绑定和版本后决定采纳、更正或拒绝。主动 `POST /directions/{candidate_id}/identity/query` 才发起核验。查看详情、浏览目录、筛选和重开不触发推理。
- PDF 身份沿用已有可靠关联。保存书目和修改发表身份不会替换文件。旧值按推荐、保存和决策时点区分。已有版本没有存评级的历史记录不会被反向填充。
- 期刊仍沿用 `docs/channel-evaluation-stage2/import-guide.md` 的版本化导入，不接入未授权接口。原目录和旧版练习继续保留。未修改模型配置、添加新团队阅读器或扩充安全榜单。
