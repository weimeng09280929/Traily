# 第二阶段交付：可核验的发表渠道评价

2026-12-01，基于第一阶段未提交工作区增量实现。没有另建论文识别流程，没有调用大模型、提交或部署，没有启停 8001/8002/8077。验收仅使用 8125 的隔离账号与项目。

## 使用与状态

项目 → **文献与资料**。列表直接显示 CCF 类别与期刊年度评价摘要；点 **身份与发表出处**，在原详情中查看“发表渠道评价”。详情可切换已有 CCF 版本、期刊年度和各体系版本，展开多学科结果并打开官方/提供方来源。确认、手动更正或拒绝仍使用原身份控件。

- 没有 adopted、尚待确认或已拒绝：**待确认发表出处**。候选本身不挂等级。
- CCF 不匹配：**当前安全目录未匹配**，不意味着未被整个 CCF 目录收录。
- 会议、workshop：SCIE/JCR/CAS **不适用**。
- 期刊没有所选年数据：**该年度未核验**；不改用最新年份。
- SCIE 有该年记录但 indexed=null：**状态未知**；只有明确 false 的来源记录才显示未收录。
- 同年多个版本或标识/名称冲突：**待核对**，不挑最好的分区。
- 上传预印本关联正式期刊/会议：明确标明**对应已关联的正式发表版**，PDF 和页码仍属上传文件。

评价对象始终是渠道，不能代表论文质量、作者水平或研究结论可信度。旧 IF/分区字段保留兼容；本页不再把无年度依据的旧徽章与新评价并列，历史筛选明确标“未核验”。

页面证据：[两篇论文列表](library-two-papers.png)、[最终渠道详情](evaluation-detail.png)、[多学科与大/小类（合成数据）](journal-subjects.png)、[更正为 workshop 后](corrected-workshop.png)。完整文字和实际操作见 [期刊记录](browser.json)、[会议记录](conference-browser.json)、[正式启动器记录](official-launcher-browser.json)。

## CCF 来源、版本与覆盖

实际装载 `content/channel-evaluations/ccf-nis-2026.json`，版本 **ccf-7-2026-public-copy**，仅网络与信息安全：

|类型|A|B|C|合计|
|---|---:|---:|---:|---:|
|期刊|3|5|9|17|
|会议|6|11|29|46|

[官方安全目录](https://www.ccf.org.cn/Academic_Evaluation/NIS/) 与 [官方说明入口](https://www.ccf.org.cn/Academic_Evaluation/By_category/) 本轮直接访问受验证页阻挡；真实网页点击官方链接同样显示“访问验证”，未绕过验证。官网检索索引提示第七版，但本轮没有取得官方发布说明正文，**正式发布日期未核实**，publication_date 保持 null。

实际解析来自 [丽水学院公开发布页](https://kyc.lsu.edu.cn/2026/0518/c2834a367789/page.htm) 附 [目录 PDF](https://kyc.lsu.edu.cn/_upload/article/files/20/77/2cbaa3754eb9aff9ed74cafed8ff/23a8de02-594c-445f-b084-69b0193c05b3.pdf)。PDF 扉页标 2026，公开页标第七版、2026-05-18；该日是公开页日期，**未冒充 CCF 官方发布日期**。采集于 2026-12-01。保存 [原副本](ccf-seventh-public-copy.pdf)、发布页 source-0.html、[63 条页码与类别检查](ccf-entry-checks.json)。PDF SHA256：`271b630b576bf8a4f802e767f5694caded93680e22b3a19bef7902591c45c1d3`。

条目核对在 PDF 17–23 页：期刊 A/B/C 各为17/18/19页，会议A/B/C为20/21/22–23页。全部63个全称在相应页找到，并核对所属类别页。**本交付是对公开副本的真实核对，不宣称官网直连全文核验通过。** 原目录未给 ISSN/source_id，未猜填；每条保留规范名称、类别、类型、页码、条目编号和目录来源。

确定性规则：采用记录的渠道类型 + 规范全称/已核对完整别名一致；忽略大小写、标点、届次、年份格式。保留 workshop/companion/satellite。只加入已核对的 CCS 完整 SIGSAC 别名，不加入裸 CCS 缩写。主题、出版社、DOI 前缀和名称子串不授级。期刊年度数据可用 ISSN/ISSN-L/source_id 辅助核对，但可靠标识与名称冲突、别名多义时转待核对，不强行匹配。无大模型参与匹配。

## 年度期刊数据：能力已实现，授权数据为空

本部署实际可查的授权 SCIE/JCR/CAS 年份与版本：**无**。没有购买或接入 Clarivate Journals API，没有用第三方猜测分区补齐。默认数据库不存在且授权记录0条，见 [部署清单](deployment-data.json)。真实用户缺数据会看到“该年度未核验”。

已实现原子、幂等的本地 JSON 导入和年度展示，字段、许可说明、完整示例和可复制命令见 [导入指南](import-guide.md)：

```powershell
venv\Scripts\python.exe -m tools.import_channel_evaluations C:\data\authorized-journals.json
# 自选部署路径时，服务和导入器使用相同变量
$env:SRA_CHANNEL_DATA_DB = 'C:\data\channel-evaluations.sqlite'
venv\Scripts\python.exe -m tools.import_channel_evaluations C:\data\authorized-journals.json --database $env:SRA_CHANNEL_DATA_DB
```

导入要求体系、整数年度、明确版本、稳定渠道编号、规范名、至少 ISSN 或 OpenAlex Source ID、具体学科和层次、合法分区/收录值、来源 URL/名称与部署许可说明。JCR 同年所有学科保留；CAS 大、小类各行；整批校验并用一次事务提交，同键矛盾和标识冲突整批失败。完全相同重复导入0新增；首次批次回滚留下空 SQLite 文件时仍可正常读取缺数据状态。

**隔离测试库** `.pytest_cache/channel-stage2/journal-fixtures.sqlite` 仅6条人工合成记录，2021/2022，两年值刻意不同，来源标“隔离合成测试数据”。文件 `tests/fixtures/channel_evaluation_synthetic.json` 的任何分区都不能当作真实 TDSC 评价。未导入默认部署库。

## 调用链、持久化与修改文件

网页上传 → 既有 PDF 解析与 Paper/PaperChunk → 原项目 KV 身份记录 → adopted/decision/revision → 本地渠道评价 → 列表/原详情。没有修改 PDF、片段 ID 或引用绑定。

|关键文件|本轮职责|
|---|---|
|core/workspace/channel_evaluation.py（新增）|版本化CCF、渠道匹配、按年/版本评价、可解释状态与指纹；授权数据原子导入|
|content/channel-evaluations/ccf-nis-2026.json（新增）|63个目录条目、来源、版本依据、全称及核对别名|
|tools/import_channel_evaluations.py（新增）|维护者 CLI，失败非零退出|
|web/api.py（在第一阶段上增量）|身份详情附评价、项目权限内评价查询、列表摘要|
|web/static/paper-identity.js（在第一阶段上增量）|年度/版本控件、多学科、来源、状态、正式版标记|
|web/static/app.js（增量）|分开旧未核验指标与新渠道评价，保留旧字段和历史筛选|
|tools/serve_local.py、start-local-accounts.ps1|书目专用开关；无需开启付费模型和通用检索|
|tests/test_channel_evaluation.py、fixtures/channel_evaluation_synthetic.json|匹配/导入/年度/权限/身份变化测试与隔离数据|
|tests/test_local_source_launcher.py|书目GET白名单与模型/通用检索关闭边界|

第一阶段 paper_identity.py、bibliography.py 逻辑保留：自动 matched 才采用；confirm 采用所选候选；correct 创建仅用户提供字段的新记录，**不继承原 ISSN/source_id**；reject 清除 adopted。查询完成按 decision 保留人工决定。评价不另存项目副本，每次根据当前采用记录、本地目录和年度数据计算，响应携带 identity_revision、具体条目、所用渠道、依据、来源、版本与 fingerprint。更正/拒绝或目录变化不会复用旧结果。公共资料 SQLite 不存用户选择；项目决定仍各项目独立，权限沿用 _require_project 与 IdentityService。列表加载不发外网请求。

原第一阶段仍未提交的文件和报告保留，本轮未覆盖其收据。没有改会话数据库结构，没有新微服务。

## 逐项验收

|项|输入与预期|实测与证据|
|---|---|---|
|①安全期刊|TDSC真实论文：Robust Deep Learning Ensemble against Deception，DOI10.1109/TDSC.2020.3024660；应匹配安全期刊A|**真实网页通过**。合法取得 arXiv2009.06589v1，明确为上传预印本。真实Crossref/OpenAlex查询，人工选择Crossref正式记录；CCF TDSC/A/第17页；提供方JSON在浏览器打开HTTP200。刷新、重登保留，下载字节一致。见tdsc-real-query.json、browser.json。提供方采用年份2020（先行发表；作者发表列表给2021卷期），默认按采用的2020查，不混用2021。|
|①主题负例|RSA论文发表于Communications of the ACM，不能因为密码学主题授安全类|**固定真实书目回放通过**；当前安全目录未匹配。不是本轮真实RSA PDF网页上传。|
|②主会|DOI10.1145/2660267.2660315，CCS正式记录应A、期刊分区不适用|**真实查询及网页关联通过**。作者站最终PDF下载超时，改用大学公开存档的同题2014年5月技术报告，明确人工关联CCS正式记录，非冒充最终PDF。作者顺序不同仍保存上传报告，正式作者按提供方顺序展示。刷新后A保留，三体系不适用；PDF下载哈希不变。见conference-browser.json与ccs-real-query.json。|
|②workshop|DOI10.1145/1655008.1655010，Cloud computing security workshop不继承CCS|**真实书目固定回放通过**，期刊分区不适用；正常页面另做人工更正至该渠道的边界测试。未取得并上传该workshop原始PDF，未宣称这一部分真实PDF联调完成。|
|③身份变化|从已采用CCS改为workshop，再拒绝关联；旧A不得重现|**真实网页通过**：立即失效，刷新和退出重登后仍待确认，原PDF逐字节不变。此更正仅为受控边界输入，不声称技术报告真实发表于workshop。测试也确认correction不继承ISSN/source_id。|
|④年度与学科|2021多JCR学科、2022变化、CAS大/小类、SCIE未知，缺2020不回填|**隔离合成数据网页与离线通过**。2021两学科2/3区均展示、2022为另一值、CAS大/小类分别展示、SCIE未知；默认2020仍未核验。不是授权真实分区验证。|
|⑤导入与回归|重复、同键冲突、无效分区、全批回滚、同年多版、标识冲突、目录升级、旧材料/跨项目/引用|**相关自动测试通过**。CLI重复0新增，冲突退出2，失败不发布半批；旧项目无身份键可读，项目选择独立、跨账号404，迟到响应不覆盖更正，已有阅读快照和PDF仍有效。目录升级用受控内存目录验证指纹和类别失效，非真实第二版目录上线。|
|⑥正常页面|上传→采用→评价→来源→刷新|**两份合法真实PDF路径完成**，其中期刊为预印本、会议为技术报告，均明确关联外部正式记录；官方CCF链接能打开但停在访问验证。书目原始记录实际HTTP200。主会最终PDF与workshop原PDF未完成。|

输入 URL/文件指纹：[期刊材料](paper-inputs.json)、[技术报告](ccs-download.json)。原 PDF 与下载件均保留，公开文件仅用于隔离验收。

## 实际运行与计数

最终统一收据 `final-tests.xml`、`final-tests.log`。**本轮去重60项通过**：新增渠道评价36项、第一阶段身份相关重跑19项、启动器5项（4项原有+1项新增）。第一阶段历史69项不与本轮相加。中途的53/58/59项收据是实现过程中的子集/前一版本，不累计。既有 pytest asyncio_mode 配置警告与 datetime.utcnow 弃用警告仍在，不影响本组结果。

```powershell
venv\Scripts\python.exe -m pytest tests/test_channel_evaluation.py tests/test_paper_identity.py tests/test_local_source_launcher.py -q --junitxml=docs/channel-evaluation-stage2/final-tests.xml
node --check web/static/paper-identity.js
node --check web/static/app.js
# 本轮实际网页脚本（含隔离账号生成与正常页面操作，账号凭据仅在忽略目录）
node .pytest_cache/channel-stage2/browser.cjs
node .pytest_cache/channel-stage2/resume.cjs
node .pytest_cache/channel-stage2/conference.cjs
node .pytest_cache/channel-stage2/official-launcher.cjs
node .pytest_cache/channel-stage2/final-read.cjs
```

首次浏览器脚本在异步查询落盘前读取到尚未查询而断言失败，保留 browser-first-attempt.json；恢复脚本复用同一查询，没有再次发送来抽取满意结果。正式启动器证据也保留处理中的首次读数与最终 confirmed 读数；最终来源无错误，人工采用未变。真实CCF网页验证受阻、作者站最终PDF下载超时单列为外部限制。没有以失败模型内容制造成功。

项目审计中**书目外部网络6次**：期刊首次2、会议2、正式启动器刷新期刊2；全部HTTP200。另有公开目录/PDF获取及来源打开，不混入模型次数。**模型网络调用0，模型费用0元**，没有使用旧模型授权窗口。见 network-audit.json。为了从正常新研究UI创建隔离项目，首条讨论在模型关闭条件下保存失败，未发送模型网络请求；这不计为科研主线通过。

## 如何体验

从仓库根目录启动账号版并明确允许书目字段外发（不会启用模型、付费或通用检索）：

```powershell
.\tools\start-local-accounts.ps1 -AllowBibliography
```

对应现有账号服务8077，保留历史账号数据目录；**本轮未实际启动或操作8077**。若只验收新功能，使用独立目录/端口：

```powershell
venv\Scripts\python.exe -m tools.serve_local --mode accounts --port 8125 --data-root .pytest_cache/channel-stage2/data --allow-registration --allow-live-bibliography
```

后者已真实验证。不要给普通部署设置合成数据的 SRA_CHANNEL_DATA_DB。未配置授权数据时，真实分区显示未核验是正常边界。账号注册不做邮箱验证，密码/登录限制沿现有页面说明；本轮未改登录规则或历史账号。

## 交接与停止

现在可真实使用：已采用身份对应的本地CCF安全目录评价、来源/版本/条目展示、身份变化失效、正常网页确认/更正/拒绝、原材料保持。CCF来源依据公开大学副本，官网正文直连与正式发布日期核验受限。

已经实现但仍缺授权数据：SCIE年度收录、JCR年度各JIF学科分区、CAS版本大/小类分区；导入、事务校验与页面真实链路可用，当前部署没有可供用户真实查询的授权年份。

没有开发团队关注、竞赛、其他CCF领域、论文质量分或作者评分。没有宣称通用书目/渠道匹配准确率。后续可复用采用记录的 venue/work_type/year、ISSN/ISSN-L（期刊）、OpenAlex Source ID及本轮具体目录条目；DOI/Work ID只追溯作品。停止在第二阶段交付处，隔离实例关闭，数据和证据保留，不提交、不部署。
