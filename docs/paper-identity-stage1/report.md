# 第一阶段交付 · 论文身份与发表出处

用户从「文献与资料」进入项目文献库，在论文卡点击「身份与发表出处」。详情显示上传文件、本地线索、外部候选、提供方记录入口、查询时间、匹配依据和冲突字段。展开候选后可确认关联，也可拒绝全部或手动更正。旧材料和新上传材料均通过明确点击发起查询，打开页面只读取已有结果。

[实际详情截图](confirmed.png) · [候选截图](real-query.png) · [最终网页记录](browser.json) · [首次成功记录](browser-first-success.json)

## 实现与兼容

| 文件 | 职责 |
| --- | --- |
| core/workspace/paper_identity.py | 首页线索、DOI 规范化、确定性匹配、异步状态与人工决策；复用项目 KV、OS 文件锁及 AuditScope |
| core/tools/bibliography.py | 使用既有 http_get 实现 Crossref DOI 精确查询和题名查询、OpenAlex DOI 过滤及题名查询；每来源 10 秒超时 |
| core/tools/openalex_search.py | 缺少出处时返回空值，避免将 OpenAlex 显示为期刊或会议 |
| web/api.py | 项目内身份读取、查询和保存入口；列表显示采用记录；保存原文件名；有效无正文 PDF 保留原件并提示手动补录 |
| web/static/paper-identity.js | 详情、来源链接、状态、候选确认／拒绝、人工纠错及列表更新 |
| web/static/app.js、index.html | 从既有文献库挂载组件，沿用账号解析后的加载顺序 |
| tests/test_paper_identity.py、fixtures/paper_identity_records.json | 身份、并发、隐私、权限、引用快照及真实记录固定回放 |
| tests/test_question_guided_paper_reading.py | 更新有效无文本 PDF 的保留与下载期望 |

原 Crossref/OpenAlex 适配器由研究任务来源表及方向证据工具调用，只有关键词检索。本阶段新增专门的书目函数，沿用统一网络出口，保留其他调用方的数据结构。未采用期刊指标推测作为身份依据。

身份保存于同一项目库的 paper-identity:<paper_id> 键，区分 local、candidates、adopted、decision、revision 和查询时间/令牌。缺少键的旧材料返回“尚未查询”，读取不写库。原 Paper、PaperChunk、上传 PDF 及引用快照不因采用书目记录而修改。列表展示采用值，阅读仍使用原材料。

状态区分尚未查询、查询中、自动匹配、需要确认、用户已确认、更正、拒绝全部、查询无结果和服务暂不可用。人工保存检查修订号；查询完成重读最新记录，人工决策优先保留。重复点击合并，跨进程使用 OS 锁，最多两个活动查询和八个在途任务。每次查询至多两个来源请求，无自动重试。查询进程中断可主动重试。外发仅 DOI 或题名，模型调用为零。

结构有效但无可读正文的 PDF 保留原文件与补录入口。损坏的 PDF 仍拒绝。没有实现 OCR。首页作者仅使用已有作者和可用 PDF 内嵌作者元数据；通用作者行提取仍有限制。

## 自动匹配与人工确认

自动采用要求 DOI 一致、规范化题名相似度至少 95%、第一作者可由本地线索核对、没有已知冲突、上传版本未被识别为预印本。跨来源作者顺序、出处和年份不一致时明确展示冲突，转人工。来源失败也保守转人工。

95% 是保守启发式阈值，用于容忍小幅标点或大小写差异，不能单独证明作品相同。缺 DOI、只有相似题名、作者未核对、字段冲突和预印本关联均需用户确认。没有通用身份准确率或跨领域稳定性结论。

DOI 从摘要和参考文献之前带 DOI 标签或 doi.org URL 的线索中提取，保留行文和位置。“请引用／published／accepted”等行不作为自动精确查询线索；多个不同 DOI 不自动选第一个。用户更正的查询题名另存，原文件线索保持独立。预印本与外部发表记录分别展示，确认关联不会换掉上传版本。

## 逐项验收

| 用例 | 证据方式与结果 |
| --- | --- |
| 期刊 | 真实 Crossref 查询 RSA 论文 DOI 10.1145/359340.359342，取得 Rivest、Shamir、Adleman 作者顺序，1978、Communications of the ACM、journal-article 及两个 ISSN。通过受控文本层 PDF 和真实记录的上传 API 固定回放。未用期刊原始 PDF 跑完整浏览器流程。 |
| 安全会议、workshop | 真实查询 DOI 10.1145/2660267.2660315 得到 CCS 2014 全称；10.1145/1655008.1655010 实际返回 TrackBack spam 和 2009 ACM workshop on Cloud computing security 全称。分别通过受控 PDF 上传 API 固定回放，workshop 未归为主会。 |
| 预印本关联 | 固定 arXiv 样例须确认关联；关联后原信息保留。另通过真实生成器和保存入口先生成阅读快照，再关联记录，原引文与阅读材料逐字段不变。未跑真实双版本 PDF 浏览器流程。 |
| 错误 DOI、同名异人 | 参考文献 DOI 和“请引用正式版”DOI 不作为上传身份；同名不同作者保持待确认；跨来源年份冲突有明确文字。真实题名查询返回多个不同作品，均留为候选。 |
| 失败与重试 | 固定超时保存为暂不可用，恢复后可重查；重复点击和迟到响应不覆盖人工更正、不重复建材料。真实 Shannon DOI 请求曾 ReadTimeout，另一个 DOI 返回空列表，两者分别归档。 |
| 人工纠错与旧数据 | 旧材料无键可读和补查；更正后查询完成仍保留采用值；另一个项目的同篇材料独立。正常 API 核对更正后重登、列表字段及跨账号 GET/POST/PUT 拒绝。人工更正控件已接入页面，浏览器主样例操作为确认候选。 |
| 真实网页主样例 | SimCSE 原 PDF 经正常页面上传、Crossref/OpenAlex 查询、展开依据并确认 Crossref；刷新与退出重登保留。下载字节与上传一致，哈希 b6bb8b5d1356095a02aae8e5e41265fde03f8f02101972e338bad0b7715f12fc。两次成功流程均留档。 |

[真实来源记录](real-records.json) · [期刊及相似题名候选](real-extra-records.json) · [workshop](real-workshop.json) · [网页查询结果](real-query.json)

成功测试收据按 classname/name 去重共 69 项。60 项初组回归、5 项后续定向、17 项身份专项、18 项加入审计后的专项及单项来源冲突检查存在重复，未相加。该数量仅覆盖这些用例。一次收集被本机默认账号配置阻止，显式指定临时目录后完成回归。前两次浏览器自动化等待登录超时，调整等待登录按钮状态后完成，两次成功流程无页面脚本异常。

实际运行命令（pytest 显式使用 SRA_AUTH_MODE=local、SRA_WEB_SKIP_GUARD=1、SRA_WEB_SKIP_PROJECT_SCAN=1、SRA_DRY_RUN=true 和临时 SRA_DATA_ROOT/SRA_PROJECTS_DIR）：

~~~powershell
.\venv\Scripts\python.exe -m pytest tests/test_paper_identity.py tests/test_paper_browser_import_download.py tests/test_question_guided_paper_reading.py tests/test_local_account_isolation.py -q --disable-warnings --tb=short --junitxml=docs/paper-identity-stage1/offline.xml
.\venv\Scripts\python.exe -m pytest tests/test_paper_identity.py tests/test_question_guided_paper_reading.py -q -k "adapter_fields or duplicate_query or reading_snapshots or same_title or empty_parse" --junitxml=docs/paper-identity-stage1/additional.xml
.\venv\Scripts\python.exe -m pytest tests/test_paper_identity.py -q --junitxml=docs/paper-identity-stage1/audited-final.xml
.\venv\Scripts\python.exe -m pytest tests/test_paper_identity.py -q -k cross_provider_conflict --junitxml=docs/paper-identity-stage1/source-conflict.xml
node --check web/static/paper-identity.js
node .pytest_cache/identity-stage1/browser.cjs
~~~

临时服务为 .pytest_cache/identity-stage1/server.py，在 127.0.0.1:8125 运行，模型关闭。为从正常“新研究”入口建项目，首条消息在模型关闭条件下保留失败状态；上传、查询及确认均通过正式页面独立完成。没有后台写入替代这些业务动作。测试数据保留，原账号及真实项目未参与。本轮没有提交或部署。

## 给下一阶段

CCF 可用采用记录的完整 venue、work_type、doi，以及可取得的 OpenAlex source_id/source_type，并带上提供方、来源 URL、查询时间和确认状态。主会与 workshop 的全称须保持区别。目录版本、名称/标识映射和等级仍需下一阶段独立核对。

ISSN、电子/印刷 ISSN 类型及 ISSN-L 主要适用于期刊渠道，不能要求所有会议都有。OpenAlex Work ID 标识作品，source_id 标识渠道；ORCID 与作者顺序对应且允许空值。Crossref relation 原样保存，没有凭相似题名补造关系。每份材料是否能取得这些标识仍由来源决定。

本阶段未接入 CCF、JCR、中科院分区、作者团队画像、关注和方向推荐。
