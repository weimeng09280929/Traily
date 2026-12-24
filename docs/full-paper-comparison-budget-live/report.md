# Wilson／Polisis 双论文全文比较真实验收

2026-12-03 · 24,576 token · 隔离项目

**首答完整，数据关系与方法关系通过，F1 评价边界部分通过。停在 4A。** 本轮真实请求 1 次，自动重试 0 次。隔离实例已关闭。

## 请求、用量与终态

|核验项|本轮记录|
|---|---|
|工作台请求号|`message-29650dc5-52d2-404f-ba3f-3ae3213d882b`|
|网关响应 ID|`0217962699100504f460b4bf651d7f47e0086eafd8c8f0e21d0ad`|
|网关与路由|TokenDance `POST /gateway/v1/chat/completions`，`full_paper_comparison`|
|请求模型与返回标识|请求 `deepseek-v4.1-flash-1017`，回包 `deepseek-v4-1-flash-261017`|
|实际请求参数|`max_tokens=24576`，温度 `0.2`，原问题，空会话历史|
|输入覆盖|Wilson 第 1–11 页与 Polisis 第 1–19 页。116 个片段逐页与上传 PDF 文字及版本 SHA-256 核对。提示正文 175,787 UTF-8 字节|
|网关用量|输入 52,438 token，输出 17,301 token，其中推理 14,789 token，合计 69,739 token|
|终态|网关 HTTP 200，`finish_reason=stop`。工作台 `completed`，保存一条完整助手回复|
|审计|真实网络尝试 1 次（约 106 秒），自动重试 0 次。独占占用文件阻止第二次外发|

[离线预检](run-20261203-114735-279/preflight.json) · [实际 SDK 请求正文与逐页覆盖](run-20261203-114735-279/model-input.json) · [网关首答和用量](run-20261203-114735-279/model-output.json) · [网页保存的回答](run-20261203-114735-279/browser/saved-messages.json) · [同一请求终态及审计](run-20261203-114735-279/browser/web-terminal.json)

启动脚本第一次在正确的隔离项目中提前缓存了离线模式配置，网页只保存了规则提示。已核对该会话的网络审计为 0，独占额度也没有占用。修正初始化顺序后，使用另一个空白会话进行了本轮唯一的真实提交。守卫把请求和回包另存，本轮没有覆盖之前的真实失败记录。 [零调用诊断](run-20261203-114735-279/setup-zero-call/zero-call.json) · [上一轮真实首答的验收](../full-paper-comparison-live/first-live-report.md) · [本轮关闭回执](run-20261203-114735-279/authorized-shutdown.json)

## 科学验收

在真实回答中依次点击 Wilson 第 8 页、Wilson 第 9 页表 3、Polisis 第 6 页说明与脚注，再逐条打开其余引用。32 个不同引用全部渲染，核对了浏览器收到的原件字节哈希、题名、物理页、实际请求片段和网页文字快照。绑定检查覆盖原始回答的 23 条带引用陈述。下表按回答实际表达的核心判断评分。 [跳页记录与快照](run-20261203-114735-279/browser/opened-citations.json) · [请求、原件、引用和页面绑定核对](run-20261203-114735-279/citation-integrity.json)

|判断|模型实际陈述|Wilson 的实际引用原页|Polisis 的实际引用原页|判定与理由|
|---|---|---|---|---|
|数据关系|Wilson 建立了人工标注的 OPP-115。Polisis 的监督分类用这套标签，另用从 Google Play 爬得的政策文本训练词向量。|PDF 第 4 页，原文 5。表 1 的 `Documents 115` 与 §4 的 `OPP-115 Corpus`，正文说明由人工给政策片段标注。 [打开截图](run-20261203-114735-279/browser/citation-05.png)|PDF 第 5 页，原文 9、10。§4.1 说明以 Policies Corpus 训练词嵌入，§4.2 说明分类需要带标签语料，并采用 Wilson 等的 OPP-115。 [词嵌入](run-20261203-114735-279/browser/citation-09.png) · [分类语料](run-20261203-114735-279/browser/citation-10.png)|**通过。** 说清了两套数据的来源和用途，双方原文支持。|
|方法关系|Wilson 让标注者为政策段选择类别、属性值和文本跨度，又让 LR、SVM 和 HMM 自动预测段级类别。Polisis 沿用标注的类别和属性体系，用分层 CNN 同时做高层类别和细粒度属性值的预测。|PDF 第 4 页原文 5、8 的 `values and text spans`，第 7 页原文 17、18 的 `logistic regression and SVM` 与 `hidden Markov models`。第 7 页还说明用标注者共识建立段级类别标签。 [人工标注](run-20261203-114735-279/browser/citation-05.png) · [自动分类](run-20261203-114735-279/browser/citation-18.png)|PDF 第 5 页原文 10 写明 `predicts one or more high-level categories`，第 6 页原文 21 写明按属性预测值的概率，两层均使用 CNN。 [高层类别](run-20261203-114735-279/browser/citation-10.png) · [属性和值](run-20261203-114735-279/browser/citation-21.png)|**通过。** 回答沿人工标注说到了自动实验，给出了两篇自动预测对象的实质差异。方法行提到的 0.5 阈值可在所打开的第 6 页上部核对，原文 21 的文字快照集中在同页后段的属性分类。|
|F1 评价边界|给出 75/40 与 65/50 的政策划分，将 Wilson 表 3 的 micro-F1 和 Polisis 表 1 自由查询类别分类器的 macro-F1 放在不同任务及汇总口径下比较。|PDF 第 8 页原文 25 支持 75/40，第 9 页原文 26 的表 3 `Micro-Average` 支持微平均和相应数值。同一表注及第 7 页原文 18 显示原 `Other` 被拆成三个类别。 [划分](run-20261203-114735-279/browser/citation-25.png) · [表 3 与表注](run-20261203-114735-279/browser/citation-26.png)|PDF 第 6 页原文 27 支持 65/50，也明确自由查询分类器忽略 `Other`，脚注 3 说明对每个标签的存在和不存在两种预测分别计量再宏平均。第 7 页原文 28 是表 1。 [训练与指标脚注](run-20261203-114735-279/browser/citation-27.png) · [表 1](run-20261203-114735-279/browser/citation-28.png)|**部分通过。** 任务、划分和微／宏平均的基本区别有据。首答遗漏 `Other` 的具体处理差异，也未说明 Polisis 按每个标签对存在／不存在计算宏平均的口径。这些细节都在已送达且实际打开的引文内，最早缺失于原始回答。|

## 4B 决定

首轮真实全文比较在数据行截断。本轮交付了可逐条核对的完整回复，补齐了 Wilson 自身的自动分类实验和两篇划分与评价范围的比较。F1 的标签映射和宏平均定义仍缺两处关键解释，因此没有进入 4B 候选研究问题。最小修正点在评价行的输出约束，要求在给出表中分数或排名判断前，分别引用双方实际评测的标签处理规则和指标聚合定义。

[单次传输守卫](serve_once.py) · [网页提交和原页核对](web_once.cjs) · [引文核对脚本](audit_citations.py)
