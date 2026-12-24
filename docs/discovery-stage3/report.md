# 第三阶段交付：发现、关注与带入项目

2026-12-01。入口是正常工作台左侧 **发现研究线索**；不需要先建立项目或启动对话。原“新研究／兴趣对话”和“选题探索”入口保留。本阶段止于线索、关注和项目资料，没有生成研究问题、缺口或方法草案，没有调用付费模型。

[连续验收索引](acceptance.json) · [发现列表](discovery-list.png) · [国内团队详情](team-detail.png) · [学者详情与 Scholar 搜索](author-detail.png) · [榜题详情](challenge-detail.png) · [项目需求材料](project-materials.png) · [重登后的真实团队关注](followed-relogin.png) · [用户补充来源](manual-source.png)

## 用户怎样走

1. 点“发现研究线索”，只选“信息安全”。选择“从学者或团队找”或“从竞赛榜题找”。搜索框查找**已保存对象**的姓名、机构、作品或链接，不冒充全网搜索。
2. 点“查看依据与详情”，打开主页、成员/研究方向依据或作品来源。学者显示机构依据、代表作和可得标识；本批未核实 ORCID/Scholar 个人页，显示“未核实”和**在 Google Scholar 搜索**，不拼造个人页。
3. 对团队或学者“关注并建立基线”。按需“手动刷新成果”，查看相对已查看基线的新发现；点击“标记当前成果已查看”推进基线。重复刷新保留同一条待查看成果，不重复创建条目。新发现不等于论文刚发表。
4. 选择已有项目，或在本页“新建线索项目”。从作品卡将论文加入项目，再“从项目文献库打开”。仍使用原“身份与发表出处”控件明确采用记录，接回第二阶段渠道评价。
5. 论文没有全文时明确为**仅书目线索，尚无原文**。可从原上传入口导入 PDF，再“关联本项目已上传PDF”。两份材料分别保留，不替换文件、不转移页码；依赖原文的问答必须选择有原文的材料。新标记的书目线索在实际阅读调用前会明确拦截，不调用模型猜全文。
6. 榜题“将榜题需求加入项目”，在原“文献与资料”顶部查看需求、原始来源和原附件。不会自动把榜题变成正式研究问题。
7. 新对象用“补充学者、团队或榜题来源”。中文选择类型，填写链接和依据；可上传 PDF/TXT 本地附件、通过普通字段补充一篇作品（JSON 批量录入仅为折叠高级选项）。用户输入始终标**用户提供，未独立核验**。仅姓名、同校或相似题名不自动合并。

## 真实来源与能力范围

### 国内：清华大学网络与信息安全实验室 NISL

- [官网](https://netsec.ccert.edu.cn/chs/)、[教师列表](https://netsec.ccert.edu.cn/chs/people/)、[实验室作品列表](https://netsec.ccert.edu.cn/chs/publications/)。官网说明隶属于清华大学网络研究院；研究方向来自首页栏目，成员来自教师页，不按同校论文扩张。
- 官网作品解析本轮121条。只是本次页面解析结果，**不是重要性评分或全实验室总发文量**。
- 代表作可核对：*Sysyphuzz: the Pressure of More Coverage*（Zezhong Ren等，NDSS2026），*FirmAgent: Leveraging Fuzzing to Assist LLM Agents with IoT Firmware Vulnerability Discovery*（Jiangan Ji等，NDSS2026）。完整作者顺序及单篇页面见保存的源记录。
- 网页主验收使用 *Test Suites Guided Vulnerability Validation for Node.js Applications*：Changhua Luo、Penghui Li、Wei Meng、Chao Zhang，CCS2024。[官网单篇记录](https://netsec.ccert.edu.cn/chs/publications/ccs24-testsuite)。通过页面采用该官网记录后，CCF A正确展示。
- 后续按页面按钮真实补查 Crossref/OpenAlex，返回 DOI **10.1145/3658644.3690332**，原已确认记录保留，未静默替换为新候选。见 paper-bibliography-query.json。该次没有另行采用新 Crossref 候选；不宣称所有出处拼写都能自动匹配目录。

### 国外：UCSB Computer Security Lab (SecLab)

- [官网 About](https://seclab.cs.ucsb.edu/)、[作品页](https://seclab.cs.ucsb.edu/publications/)。官网明确 Christopher Kruegel、Giovanni Vigna 领导团队，说明漏洞发现、二进制/固件、Web、恶意软件和 AI 安全研究。
- 作品解析有界取页面前200条，历史全量覆盖**未验证**。只把实验室自己的列表作为关联依据，不把 UCSB 全部论文算作本实验室成果。
- 两篇可核对作品：*From Payload to Plugin: Web-Scale Ecosystem Attribution of JavaScript Injection Campaigns*（Ravindu De Silva等，CCS2026，DOI **10.1145/3830454.3846686**）；*HOUSTON: Real-Time Anomaly Detection of Attacks against Ethereum DeFi Protocols*（Dongyu Meng等，NDSS2026）。单篇记录、作者与官网原出处保存在种子和真实刷新结果中。
- 第一篇通过正常页面加入项目，重复点击未创建第二篇。

另提供 Chao Zhang（清华NISL）和 Giovanni Vigna 的学者详情。作者作品按已核对实验室列表中的明确作者名筛选，不能仅从机构推断作者归属。机构栏明确是当前来源快照；作品列入团队列表不意味着所有共同作者当前都在该团队。未取得逐作者发表时机构的可靠结构化资料，不猜填。

### 历史榜题：第十九届“挑战杯”竞赛2024年度“揭榜挂帅”专项赛，第24题

原名：**基于信创环境的网络安全测试验证靶场平台**。出题方：**杭州安恒信息技术股份有限公司、中国移动通信集团浙江有限公司**。

原始依据是 [高校正式通知](https://youth.ecnu.edu.cn/e8/88/c52355a583816/page.htm) 的 **附件1-2（21–40题）** 中第24号原方案，不是获奖新闻。[出题方同题公告](https://www.dbappsecurity.com.cn/content/video4215_23733.html) 存在，但本轮直取正文没有解析出详细要求，不用它补造条件。

|原方案页码|保存的事实|
|---|---|
|1|题目原名、组织单位|
|2–3|目标网络环境测试验证、设备防护成效验证；在信创环境开发靶场|
|3|源代码及设计/开发/测试/总结文档、原创性保密声明、系统部署|
|4|第七节提交时间写2024年7月31日前；第3页另写8月1日前，页面保留两处写法|
|5|打包作品文档、源代码、可执行程序与部署步骤等提交|

默认截止日期采用明确的第七节 **2024-07-31**，显示**已结束（历史届次）**。未说明条件保持“未核实”。原始榜题、参赛作品、获奖新闻由 source_kind 分开；后两者不能作为原榜题需求带入项目。

原文件、全文本地提取和压缩包成员名保存在 sources/challenge-24.pdf、challenge-24.txt、challenge-attachment.json；相同字节的可打开快照在 content/discovery/challenge-24.pdf。网络下载的原始方案保留，不用人工改写文本替代附件。

### 什么能刷新

|来源|当前部署行为|
|---|---|
|NISL、SecLab作品页，及两位种子作者对应作品|独立启用 AllowDiscovery 后可手动真实刷新；本轮两家HTTP200，无新增|
|已有论文身份核验|原 AllowBibliography 下 Crossref/OpenAlex 书目查询；本轮各一次真实成功|
|成员、机构、团队方向|有来源的本地快照，不在作品刷新时宣称重新核验成员|
|本批历史榜题|原始通知/附件本地快照，可打开来源；未开发赛事全网实时同步|
|用户新填主页、榜题链接|只保存链接和用户依据；不由服务器任意抓取。可本地上传附件、补充作品、关注与带入项目，刷新会明确说明未访问网址|
|ORCID、Scholar个人页|本批没有核实到，留空；Scholar只提供明确的搜索链接|

## 外网、账号与存储边界

- **AllowBibliography没有扩大**：仍仅 HTTPS Crossref/OpenAlex 的 works GET。新增 **AllowDiscovery** 是独立开关，只允许两条固定作品页 URL；不含用户网址、第三方主页、模型或通用检索。启动时不发送请求，打开列表/项目只读已保存数据。
- 团队刷新沿既有 http_get 和 AuditScope：12秒请求超时、2MB读取上限，流读取另有时长保护；不跟随重定向，因此不会请求重定向中的私网目标；最多2个并发刷新，无自动重试。同源刷新持有锁；成功与失败均有审计。
- 新链接只接受无凭据公开HTTP(S)格式，拒绝本地/内网IP、localhost、非常规端口；**不对用户域名执行服务器抓取**，不依赖一次DNS检查来声称解决任意抓取SSRF。
- 本地附件限 PDF/TXT、8MB、30页，提取有界文本，原件按内容指纹保存；只在账号目录内读写，不外发。Windows实际长路径问题已修正为较短账号命名空间和短暂存名。
- 公共种子在 content/discovery/security.json。个人对象、每人刷新快照、关注基线在项目根旁的 `.discovery.sqlite`，按账号owner隔离；这只存发现与关注，不是第二套项目文献库。
- 论文复用 KnowledgeStore 的 Paper、项目KV身份与 existing identity/channel API。加入时按规范 DOI 或作品来源URL去重，保存 discovery_origins。重复加入不会覆盖已有 PDF、人工采用或阅读快照。没有全文不造 chunks/abstract。
- 榜题需求复用该项目KV `discovery.requirements`，保留来源、版本/页码、附件入口和origin；不写正式问题/方案。项目权限继续由原 _require_project 执行。
- 手动更改使用revision，迟到刷新不能覆盖刚保存的纠正。刷新失败保留上次成功作品与时间。规范URL忽略主机大小写、默认端口与锚点；同名或同校对象不自动合并。

## CCF发布依据补充（与第二阶段区分）

按本轮要求补入 [CCF第七版正式发布页](https://www.ccf.org.cn/Academic_Evaluation/By_category/2026-03-31/870181.shtml)：署期2026-03-31，并注明4月9日勘误更新。本轮公开网页检索取得公告正文，本机普通HTTP仍遇访问验证。保存 ccf-release-evidence.json。

目录 publication_date、official_notice_url 和版本说明已补齐，详情新增正式发布说明链接。**63条渠道仍实际解析自原大学公开副本**；copy_url、copy_sha256、条目和类别未因发现发布页而改成“逐项官网复核”。第一、第二阶段的历史报告与测试收据未覆盖。

## 网页验收与失败回放

|项|预期|实测/证据|
|---|---|---|
|A 国内团队|只选信息安全→官方依据→关注→论文加入项目→文献库身份/评价|通过。正常页面创建隔离项目，无需首条模型对话；打开NISL官网，关注建立121作品基线、真实刷新无新增；添加Test Suites论文，用户采用官网书目，CCF A。browser-first-attempt.json记录初次完整团队路径，nisl-real-refresh.json及paper-identity-channel.txt保存具体结果。|
|A 国外团队|真实官网、两篇作品、关注、加入项目|通过。实际打开SecLab主页，刷新200作品成功无新增，第一篇CCS2026作品加入原文献库，重复加入未重复创建。seclab-real-refresh.json与browser-first-attempt.json。|
|B 历史榜题|原文要求、打开附件、需求加入项目、重登找回|通过。原方案PDF从网页打开HTTP200；项目需求保留题名、届次、出题方、要求、来源页码，刷新与重登恢复。browser-after-panel-fix.json、final-browser.json、project-materials.png。|
|C 受控新增|首次关注→无新增→新增一篇→重复→失败恢复|离线受控提供方通过，**不是网站新增真实成果**。121基线→新发现0→增加1→重复仍同1条待查看且总数122→失败保留成功结果/时间→标已查看归0；跨账号无关注。controlled-increments.json。合成增量不进入项目。|
|D 同名、机构、Scholar|不能凭同名/同校合并；没有主页仅搜索|自动测试通过；真实页面检查了Scholar搜索标签，另录入一个明确“隔离同名候选/未核验”的用户对象，未与NISL学者合并。|
|D 新对象和附件|正常页面可补充，不能悄悄抓取URL|通过。用户对象本地TXT附件网页保存、下载接口核对原字节，手动刷新明确未访问网址；普通代表作字段可补一篇合成线索，仍标用户提供，未进入项目。final-browser.json、manual-form-browser.json。|
|D 原榜题/获奖新闻|不把获奖报道当任务要求|受控API测试通过，获奖新闻/参赛作品不允许作为原榜题带入项目。没有虚构第二个真实榜题。|
|D 账号与原文|关注/手动对象/附件/项目隔离，去重，PDF引用兼容|实际API与原回归通过。用户B不能看A的关注、自定义对象/附件，不能添加到A项目；已有PDF字节和阅读快照保持。书目线索阅读在调用模型前拦截；上传PDF关联为两份材料保留。PDF关联边界本轮为受控PDF/API测试，未宣称新真实PDF阅读验收。|

首次问题没有抹去：

1. browser-first-attempt.json中自动化监听了父窗口响应，而PDF在新窗口打开，导致脚本超时；改为监听BrowserContext，PDF实际200。
2. 榜题后端已保存，但项目材料面板在列表加载的clear()中被清掉，首次网页失败保留browser-panel-failure.json。将挂载移动到列表清空之后，刷新/重登定向通过。
3. 新来源附件在仓库长路径下暂存文件超过Windows传统路径长度，真实返回500；保留browser-attachment-failure.json。缩短内部路径后正常网页保存通过，未改变用户文件。
4. 关注筛选/手动表单脚本曾有等待时序和strict locator歧义，最终真实页面与保存结果单独复核，未为此重复外部模型/来源请求。列表异步查询增加序号保护，过期结果不覆盖新筛选。
5. 首轮回归126通过、1失败：旧测试仍断言官方发布日期未知；按新官方发布依据更新期望，同时保留大学副本指纹断言。最终回归通过，不覆盖原阶段报告。

## 文件和验证命令

|文件|职责|
|---|---|
|core/tools/discovery_sources.py（新）|两家来源的有界作品解析和显式刷新；保留原出处写法，不推断团队全量论文|
|core/workspace/discovery.py（新）|对象、个人关注/已查看基线、失败恢复、人工revision、加入既有项目与来源去重|
|content/discovery/security.json、challenge-24.pdf（新）|有依据的团队/学者/榜题初始快照与原附件|
|web/api.py（增量）|账号内发现/关注/附件路由，项目带入、需求读取与PDF关联；原身份/渠道接口保留|
|web/static/discovery.js（新）、app.js/index.html/research-navigation.js|正常导航、详情、关注、普通字段录入与项目文献库挂载|
|core/tools/http.py|兼容原调用的可选流式大小/时长限制，不跟随重定向|
|tools/serve_local.py、start-local-accounts.ps1|独立团队刷新开关，不扩大书目权限或启用模型|
|core/workspace/guide.py|仅对新增 bibliographic_only 标记拦截依赖原文的阅读；旧合法材料兼容|
|content/channel-evaluations/ccf-nis-2026.json、paper-identity.js|补官方发布依据与可点击公告链接；保留原解析来源|
|tests/test_discovery.py（新）及本轮修改的source/channel测试|增量、来源边界、账号/项目与原阅读链回归|

实际使用项目venv、临时数据和离线提供方。最终整组128项通过；最后URL规范化、附件修复后定向24项通过，与整组重叠23项，**去重129项成功**。其中第三阶段新增18项发现测试+1项网络边界，110项已有相关回归。本轮没有把第一阶段历史69和第二阶段历史60加进来，也不据此宣称所有学科/来源正确。

```powershell
venv\Scripts\python.exe -m pytest tests/test_discovery.py tests/test_paper_identity.py tests/test_channel_evaluation.py tests/test_local_source_launcher.py tests/test_direction_evidence.py tests/test_question_guided_paper_reading.py -q --tb=short --junitxml=docs/discovery-stage3/final-tests.xml
$env:SRA_DISCOVERY_EVIDENCE = Join-Path (Get-Location) 'docs/discovery-stage3/controlled-increments.json'
venv\Scripts\python.exe -m pytest tests/test_discovery.py tests/test_local_source_launcher.py -q --junitxml=docs/discovery-stage3/final-targeted.xml
node --check web/static/discovery.js
node --check web/static/app.js
node --check web/static/paper-identity.js
```

收据 final-tests.xml/log、final-targeted.xml/log、test-counts.json；初次失败收据另存regression.xml/log。原有asyncio_mode配置警告、datetime.utcnow弃用警告仍在，未借本阶段做无关清理。

实际网页命令：`.pytest_cache/discovery-stage3/browser.cjs`、`resume.cjs`、`final-browser.cjs`、`manual-form.cjs`、`manual-final-read.cjs`（node执行）。账号凭据仅在git忽略目录，不进入报告或源码。截图已实际打开核对。最后只读页面复核补充了保存结果，不后台写项目制造通过。

运行期审计 **4次外部来源网络**：两家团队作品页各1、Crossref/OpenAlex各1，全部HTTP200；**模型网络0次，模型费用0元**。前期公开网页/原附件准备下载、浏览器打开外部来源不混入模型次数，来源文件及指纹单独记录于 sources/manifest.json 和 network-audit.json。

## 启动与停止

正常账号版本：

```powershell
.\tools\start-local-accounts.ps1 -AllowBibliography -AllowDiscovery
```

它沿用现有8077账号数据；本轮**没有启动或操作8077及真实项目**。只看本地快照可省略AllowDiscovery；只允许身份补查可只加AllowBibliography。模型开关语义没有改变。

本轮真实验收实际使用：

```powershell
venv\Scripts\python.exe -m tools.serve_local --mode accounts --port 8125 --data-root .pytest_cache/discovery-stage3/data --allow-registration --allow-live-bibliography --allow-live-discovery
```

账号、登录限制仍按原界面说明，没有新设隐形锁机规则。隔离实例交付后关闭，保留 `.pytest_cache/discovery-stage3/data` 和所有证据。不提交、不部署。后续第四阶段可读取已有Paper、discovery_origins、明确采用的身份/渠道记录以及discovery.requirements；本轮没有开展多篇比较、学术空白判定或方案生成。
