# Scientific Agent 第一轮复核单

**2026 年 12 月 23 日 · 第 04 节 · 待规划端复核**

从「研究对话 → 明确兴趣与条件 → 选题探索」进入。学生现在能在原消息里比较论文、查发表依据、保存选中的资料，再回来接着读。四条真实网页路径都完成了操作验收。遇到元数据冲突、缺授权或外站访问限制时，页面保留缺口。

[网页、请求和保存回执](receipts.md) · [70 条目录逐项核对](catalog.md) · [复现命令与改动范围](reproduce.md)

## 建议先看这条连续记录

在一个独立的图文安全项目中输入「我学信息安全，想知道图片和文字放在一起时，系统怎么识别内容风险。帮我找方向。」四篇结果中，先打开 Hateful Memes。以下均为同一项目、同一篇论文的实际界面。中间故意把类型改为未知，检验旧评价是否撤下。

| 操作 | 复核点 |
| --- | --- |
| [1 查找](../images/direction-round1/image-01-results.png) → [2 打开候选](../images/direction-round1/image-02-pending.png) | 默认先展开一篇。能看见版本、作者、年份、来源和理由，无正式等级，文献库为空。 |
| [3 确认发表出处](../images/direction-round1/image-03-confirmed.png) → [切到旧目录](../images/direction-round1/image-03a-old-edition.png) | 第七版人工智能节选第 57 页第 2 项为场所依据。本篇类型另查[正式论文集](https://proceedings.neurips.cc/paper_files/paper/2020/hash/1b84c4cee2b8b3d823b30e2d604b1878-Abstract.html)和当届录用依据。切回旧安全目录即未匹配。 |
| [4 更正为类型未知](../images/direction-round1/image-04-correction.png) → [5 检查撤下](../images/direction-round1/image-05-cleared.png) | 切回核对版，保存一篇再操作更正。当前卡片与右侧不再给出 A 类。 |
| [6 查看历史](../images/direction-round1/image-06-history.png) → [7 重新采纳并刷新](../images/direction-round1/image-07-reopened.png) | 旧版的长文判断只在历史内显示。重新采纳对应记录后当前身份为第 3 版，文献库仍为一篇。 |
| [390 像素列表](../images/direction-round1/image-08-mobile-list.png) → [打开抽屉](../images/direction-round1/image-08-mobile-drawer.png) → [回到原按钮](../images/direction-round1/image-08-mobile-returned.png) | 草稿未丢，滚动位置与焦点恢复。 |

![确认后场所和单篇类型各自可查](../images/direction-round1/image-03-confirmed.png)

## 第 04 节逐项结论

| 要求 | 验收情况 | 依据与边界 |
| --- | --- | --- |
| 1. 推荐、解释、筛选 | 通过 | [查找结果](../images/direction-round1/android-01-results.png)和[两篇比较](../images/direction-round1/privacy-05-compare.png)。单问题最多展示四篇，多问题每题最多两篇。优先概念匹配、证据完整性、入门价值和不同阅读目的。仅书目时限定范围，缺少明确研究目的时提示回看题名。未按 CCF 等级、引用数或年份排队。 |
| 2. 先候选、再核对 | 通过，自动成功由回放验证 | 浏览和确认均未自动入库。已确认身份按项目复用。实查遇限流与来源冲突时不强行采纳。[429 待核验](../images/direction-round1/privacy-04-crosscheck.png)和[此前双源差异](../images/direction-round1/privacy-differences.png)为两次独立记录。 |
| 3. CCF 与本篇类型 | 通过，限已核实范围 | 原安全目录 63 条和正式附件逐行相符。新增 7 条人工智能会议。主会两条有独立出处。短文、Workshop、Demo、Findings、预印本、同名与未知均有分层测试。详见[目录报告](catalog.md)。 |
| 4. 期刊按年核验 | 部分通过 | [真实期刊](../images/direction-round1/android-04-journal-verified.png)有发表年和[四个独立缺口](../images/direction-round1/android-05-journal-gaps.png)。SCIE、JCR JIF、中科院大类及小类各有入口。多学科、多版本和年份切换用隔离的合成数据验证。无真实授权数据，不能给出该刊真实收录状态或分区。 |
| 5. 依据、纠错、PDF | 功能通过，外站可达性部分通过 | 上述连续记录、[公开摘要](../images/direction-round1/privacy-08-read.png)和[绑定原件回放](../images/direction-round1/replay-android-06-bound-file.png)。重开历史不改原快照。外站实点中 CCF 出现人工验证页，IEEE 跳转后未核实题名，Crossref 有限流。保留页码与引用，不能承诺外站随时可打开。 |
| 6. 三类来源和批量保存 | 通过，限已有来源 | [三块展示](../images/direction-round1/privacy-06-three-sources.png) → [保存后重开](../images/direction-round1/privacy-07-reopened.png) → [署名与项目](../images/direction-round1/privacy-09-people.png)。两篇论文和一项团队来源一次保存，重复提交无新增。隐私、Android 和图文均正确显示榜题未覆盖。论文和已有榜题合并保存通过受控测试。 |
| 7. 上轮两处修订 | 通过 | [新版 Windy 的服务上下文](../images/direction-round1/practice-02-reading-and-comparison.png)、[旧观察恢复](../images/direction-round1/practice-03-restored-observation.png)、[参考题目标注](../images/direction-round1/practice-04-candidate-draft.png)。旧快照按原引用核对。新版同时修复实测打不开的 MAPS 论文入口。 |

**未验证**　未导入真实授权年度数据，未证明所有出版站点或每届会议的论文类型均能自动核验，未做初学者真人对照、付费推理或全产品联验。所有测试都是自动化操作或人工核对公开来源。没有把脚本耗时换算为学生节省比例。

## 学生还需输入和判断什么

- 已有兴趣时可直接说主题。只报专业时先选问题，再点击查找。研究领域不明确时，按原有弹窗确认。本次自由输入和 Android 测试都选择了信息安全。
- 系统带入题名、署名、年份、DOI 或论文集入口、已有确认和已绑定的 PDF。无需逐篇抄 DOI、自己套 CCF 表或重复加入文献库。年份与渠道在原消息里筛选，两篇并排比较不会重新检索。
- 学生决定先读哪篇、哪一版符合自己的研究问题、为什么选择它。勾选要保留的来源，可补一句理由。出现年份、作者、同名或版本冲突时，需要对照原件后选择、更正或保留待核对。缺少授权数据时需要学校授权来源或人工核实。
- 选中的论文加入本项目文献库，团队作为依据保存，选中的已有榜题加入项目需求。取消勾选会更新所选资料，已入库内容不会被连带删除。保存与关注团队、正式采纳题目是独立动作。
- 图文样例目前有论文依据，没有新增团队归属或安全榜题。不能由主题相似推出合作、获奖、报名资格或当前可报名。

**交接点**　保留原工作区的未提交成果。没有提交、部署或进入第二轮。请规划端重点复核首屏推荐理由、正式身份与候选的区分、未知类型撤级、年度缺口是否足够醒目，再决定后续轮次。
