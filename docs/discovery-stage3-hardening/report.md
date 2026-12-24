# 第三阶段四项修复交付与验收

2026-12-02。保留前三阶段未提交修改，不提交、不部署，不进入第四阶段。原发现页、项目库、身份采用、阅读和来源快照链继续使用。本轮只有8125隔离账号/项目；没有操作8001、8002、8077或真实项目。

最终结论：**四项修复完成，最终统一回归163项通过，统一网页路径通过。真实模型调用0次。** 固定提供方只验收选材、校验和保存绑定，不能证明模型读懂论文。

## 1. 共用来源页不再代表同一论文

根因：旧 `work_key` 无DOI时只用URL；`add_to_project`又以 `paper.url == work.source_url` 无条件复用，使不同有效DOI也被共享列表页误合并。旧刷新字典还会覆盖同页无DOI作品，页面无法独立选中。

修前7个针对性用例均失败，见 work-identity/before.xml/log；修后扩充为10项并纳入最终收据。

修复位置：

- `core/workspace/discovery.py:44` work_key：有效规范DOI优先；默认未知/列表URL加规范题名、作者摘要组成键。可明确声明 `source_url_kind=work` 才按单篇稳定链接匹配。
- 同文件 `_select_work`：兼容旧URL键时必须唯一，否则明确歧义，不取第一条。
- `_matching_paper`：冲突DOI不允许URL回退；旧URL记录也核对作品描述；重复DOI保留不同团队和具体来源URL。
- 关注旧URL基线按刷新前的保存快照展开，避免把同页新作品误当已读；读取不创建新材料，不改paper_id。

统一网页实测（受控书目，不是真实发表声明）：

|输入|实际选择/入库结果|
|---|---|
|Controlled Paper A，10.5555/controlled-a；Controlled Paper B，10.5555/controlled-b；相同shared-publication-list|分别入库 `discovery_1aa99e6c741011794e4b16a7` 与 `discovery_891036182d50cd525b8f0c87`，没有合并|
|第二团队提供相同规范DOI A、另一个单篇链接|返回already_added=true，仍是A的paper_id；来源保存两个团队、两条work_source_url|
|No DOI Paper Alpha/Beta，均无DOI、相同shared-no-doi-list|页面两条独立可选；分别入库 `discovery_0342fa400936ad6b6e4d1b9a` 和 `discovery_f09c87b7fe762775c23788de`，刷新保持|

两条原线索加两份PDF后4条记录；新增第二来源不增记录，两篇无DOI作品加入后总计6条。见 [网页去重记录](web-dedup.json)、[最终项目与来源](runtime-proof.json)、[列表截图](dedup-library.png)。

联合回归还捕获并修复一处交叉问题：复制到PDF的“关联来源边”被当成PDF自身DOI，又与线索重复匹配。现在仅独立、可归属的书目信息参与论文身份判断；来源边不证明PDF身份，误绑更不能成为身份证据。首次失败保留 combined-first.xml/log。

## 2. 纯书目线索不再中断混合项目阅读

旧逻辑在选材后遇到bibliographic_only就抛错，既没有在名额分配前过滤，也不解析已关联的原文。

修前业务入口回放：自动混合阅读、只选已关联线索、线索+PDF同选共3失败；另4个补全文负例通过，见 reading/before.xml/log。

修复位置：`core/workspace/paper_reading.py:254 resolve_reading_materials()`，由 `guide.py::build_guide_context()` 接入。

- 自动阅读在分配名额前选有可用已保存正文的材料，跳过题名、摘要和无有效原文的线索。
- 关联目标须在当前项目、原件存在、在项目目录内且有可用正文；实际上下文只放真实原文paper_id。
- 线索和PDF同选按实际ID去重，不复制原文。单篇和追问仍沿原目标规则；明确目标优先于自动范围。
- 只选无有效原文的线索，或自动范围没有可读材料，在提供方调用前明确返回补全文提示。
- `reading_selection`保存skipped_materials/resolved_materials；提供的正文材料selection_note保存跳过题名、原因及线索→原文映射，既有“本轮论文依据”面板可直接显示。没有把摘要/团队简介改成全文。

本项7个针对性测试全部通过，覆盖自动混合、显式无全文、失效关联、已关联线索、线索与PDF同选、全书目、摘要非全文。通过实际生成上下文、引用校验和消息保存入口检查，不只测试字段。

统一网页实际结果：

1. 从原上传入口导入 Controlled Original A：`paper_f70330f79c2e`。把线索A先关联它，B暂不补全文。
2. 不勾选材料，发送“梳理项目中已有原文的论文方法”。实际只提供该PDF A；跳过B的原因在页面可见。引文paper_id和第1页均指向A。
3. 上传 Controlled Original B：`paper_479509f577b5`。改绑线索A后，发送“只看这篇论文《Controlled Paper A》的方法”。实际输入和引文全部变为PDF B。

证据：[首轮实际保存结果](first-reading.json)、[改绑后结果](rebound-reading.json)、[两次固定提供方实际输入](provider-contexts.json)、[自动阅读截图](automatic-reading.png)、[改绑后依据截图](rebound-reading.png)。

## 3. 原文关联可查看、更换、解除，并按来源边归属

修前正常API改绑返回409、解绑返回404，见 pdf-links/before.xml/log。

- 新增 `core/workspace/discovery_links.py`：read_link / change_link / save_paper_with_origin_sync。
- 原 `web/api.py` link-pdf 路由新增读取，POST支持pdf_id=null解绑和expected_revision；同选重复幂等、旧操作不能覆盖新选择。
- `web/static/discovery.js::paperOrigin` 提供查看当前关联、更换原文、解除关联。弹窗展示线索题名、当前PDF题名和即将选择的PDF题名，确认后立即更新列表和弹窗。
- 来源分独立来源与按clue_id归属的关联边。共享同一来源也保留所有有效线索边，不按团队名粗暴删除。
- 线索、旧PDF、新PDF及新增团队来源在同一SQLite事务中保存，失败整批回滚；文件、chunks、身份决定和历史阅读快照不改。

9项专项通过：改绑/解绑、共享PDF、同源独立依据、幂等与迟到revision、故障回滚、旧关联、失效/跨范围PDF。尤其验证两条线索都指向PDF A时，改走一条后另一条仍在；PDF自身的团队依据保留。

真实网页沿同一项目走完“初绑PDF A → 改绑PDF B → 阅读B → 解除线索A”。随后把线索B关联PDF A，解除A不会删除B在A上的来源。刷新、退出重登后A未关联、B仍关联A。两次历史阅读的 reading_materials 和 reading_citations 逐字段不变；两份上传PDF字节哈希不变。见 web-main.json、runtime-proof.json、[更换前题名预览](change-preview.png)。

旧版来源归属信息不足时，无法区分“当年独立添加”与“旧关联复制”；保守保留并明确标为**历史待核对，不代表当前关联**，不猜删用户依据。旧关联无需迁移paper_id即可在新页面解除或更换。

## 4. 仅本地附件的榜题可保存并带入项目

修前8项中5失败、3通过，见 attachments/before.xml/log；修后8项均通过。

- `ObjectInput` 对challenge采用“链接或本地附件至少一项”；team/author仍要求合法公开主页。
- 无URL对象的编号包含附件标识，可独立保存多个本地榜题，不制造占位URL。
- 创建/更新时验证附件属于当前账号；原名从账号内附件元数据读取，不信任客户端伪造名称。详情与项目保留文件名、原件入口和“用户提供，未独立核验”。旧附件原名未保存的显示未知，不猜造。
- 表单动态取消榜题homepage必填，两项都无则给中文提示。项目详情增加附件名称与deadline_note。

实际正常网页：不填homepage，仅上传本地challenge-24.pdf → 保存“仅附件隔离副本” → 加入同一项目 → 刷新、退出重登 → 从项目展开需求并打开原附件。附件名保持challenge-24.pdf。

上传文件与认证下载的原件均为332632字节，SHA-256：

`6a1858febb64e4f596acbac677e736c80005961d3a01a5977a2aaf2aeeee198c`

[网页保存及重登核对](web-attachment.json)、[实际打开的原件](opened-after-relogin.pdf)、[仅附件详情](attachment-only-detail.png)、[重登项目截图](attachment-project-relogin.png)。本轮直接复用已有公开PDF本地件，没有重新外网下载。

同一项目另加入原第24题，项目详情实际显示第4页“7月31日前”和第3页“8月1日前”的并列原文说明，见 [项目截止说明截图](deadline-note.png)。仅链接、两者都有、两者皆无、跨账号下载/创建/更新引用由实际API专项覆盖；对方只知道附件ID也不能引用或下载。

## 统一证据与验收边界

- **真实网页业务**：账号登录、项目创建、发现对象录入、逐篇加入、PDF上传、关联预览/改绑/解绑、对话发送、需求保存、刷新、退出重登、打开附件。
- **受控书目与正文**：论文A/B、无DOI两篇、团队及两份短PDF均明确为隔离样例。不是论文识别准确率或科学阅读效果验收。
- **固定提供方**：structured_output共2次，automatic_retry=False；返回文字直接标“固定响应，仅验收材料路由”。仍经过正式上下文生成、引文校验与保存。没有用后台写问题/方案或替换错误模型答案。
- **真实模型/外部来源网络**：0次；费用0。runtime-proof.json包含实际网络审计与固定提供方次数。业务固定响应不作为模型理解论文的证据。
- 附件PDF是已取得的公开原方案本地副本，本轮作为用户提供附件测试，保持未独立核验状态。

过程记录保留：最初隔离实例为规则指导，首条规则回答未计为阅读通过；切为本地固定提供方后才核对正文及引文。自动化曾早于服务就绪连接、读取到上一条回答，以及把Edge的360字节PDF查看器HTML当成PDF计算哈希；最终分别按就绪状态、请求号和实际原文件响应核对。前述记录不删改为科学成功，见 web-routing-first.json、web-attachment-first.json。原文件哈希从未改变。

## 最终回归与复现命令

用户指定六组本轮实际运行129项通过；最终连同4项新增专项统一 **163项去重通过，0失败**：

|文件|项数|
|---|---:|
|test_discovery.py|18|
|test_paper_identity.py|19|
|test_channel_evaluation.py|36|
|test_local_source_launcher.py|6|
|test_direction_evidence.py|15|
|test_question_guided_paper_reading.py|35|
|新增 test_discovery_work_identity.py|10|
|新增 test_discovery_reading_resolution.py|7|
|新增 test_discovery_links.py|9|
|新增 test_discovery_attachment_challenges.py|8|

收据 final-tests.xml/log 与 test-counts.json；首次联合失败 combined-first.xml/log 保留。没有将历史收据或各次重复执行相加。原asyncio_mode配置、datetime.utcnow弃用警告仍在，未作为本轮全站清理任务。

```powershell
venv\Scripts\python.exe -m pytest tests/test_discovery.py tests/test_paper_identity.py tests/test_channel_evaluation.py tests/test_local_source_launcher.py tests/test_direction_evidence.py tests/test_question_guided_paper_reading.py tests/test_discovery_work_identity.py tests/test_discovery_reading_resolution.py tests/test_discovery_links.py tests/test_discovery_attachment_challenges.py -q --tb=short --junitxml=docs/discovery-stage3-hardening/final-tests.xml
node --check web/static/discovery.js
```

网页脚本和仅本地固定提供方在git忽略目录 `.pytest_cache/discovery-hardening/`：server.py、web-resume.cjs、web-reading.cjs、web-finish.cjs、web-dedup.cjs、web-attachment.cjs、web-attachment-read.cjs、web-final-read.cjs。这些分段复用同一账号和项目，不应把恢复段当成从零脚本直接重跑；来源输入与关键业务终态已独立保存于本目录JSON。账号凭据不进入报告/源码。

## 兼容与尚未验证

已有paper_id、身份采用、原PDF/chunks、项目权限与引用快照保留。旧关注在读取时兼容，刷新只转换已保存基线，避免新增成果重复；改绑只改变后续输入。旧附件仍可打开，无法恢复从未保存的文件名。

旧错误合并导致第二篇未保存时，打开或刷新项目不会猜造恢复材料；用户重新选中该篇加入，才独立保存。无DOI且题名/作者也含混时可能需人工核对，不宣称通用作品消歧。原文可读指现有解析器保存了正文，不宣称OCR或全文完整性。

未验证真实模型科学内容、多篇比较/研究缺口/草案生成；这些属于第四阶段或另行验收。前三阶段历史报告与收据未覆盖。验收后关闭本轮8125隔离实例，保留数据与证据，不提交、不部署，停止在交付处。
