# Wilson／Polisis 双论文全文比较首次真实科学复验

2026-12-03，北京时间。**本次未通过 4A 科学验收，暂不进入 4B。** 网关返回 HTTP 200，但原答达到输出上限并截断，工作台将请求置为失败。唯一获准的真实调用已使用，自动重试 0 次。

## 固定请求与终态

|项|实测记录|
|---|---|
|请求 ID|message-ef23a255-a40f-4869-ba20-1d44b01e1a41|
|新网页会话 ID|33da5c483c564bcd818d1517e3e815c5|
|路由与网关|full_paper_comparison，经 tokendance.space|
|请求模型与网关实际返回模型|两者均为 deepseek-v4.1-flash-1017|
|设置|温度 0.2，输出上限 12,288 token，关闭自动重试|
|时段|10:27:28–10:28:53，约 84.9 秒|
|网关用量|输入 52,405 token，输出 12,288 token，其中推理 11,436 token，合计 64,693 token|
|结束原因|finish_reason=length|
|工作台终态|failed，output_truncated，错误码 502。保存了本次用户问题。助手回复、引文和候选均未保存。|

[网页提交记录](run/browser-1796264835777/web-submit.json) · [完整外发正文](run/model-input.json) · [原始可见残片、用量及结束原因](run/model-output.json) · [网页终态和调用审计](run/browser-1796264835777/web-terminal.json) · [保存的消息](run/browser-1796264835777/saved-messages.json) · [只读补拍的网页失败截图](run/browser-1796265122664/02-terminal.png)

原件版本与授权前核验记录一致。实际外发按顺序提供 Wilson 第 1–11 页和 Polisis 第 1–19 页。独立核对了 116 个实际片段的页码、偏移、编号唯一性和逐页文字。175,787 是提示正文 UTF-8 字节数。Token 用量以上游返回为准。使用固定问题和原产品提示词，输入没有旧会话答案或验收判据。 [原件哈希、页码和外发输入核验](run/input-integrity.json)

## 三项科学验收

评分依据是首答残片中实际可见的内容。证据列只列残片已有编号所指的物理页和短引文。逐个将编号与实际外发片段及上传原件对照。助手回复未保存，因此没有形成网页可点击的引文，也无法完成从评价行跳转 Wilson 第 8、9 页及 Polisis 第 6 页的验收。右侧原件截图来自只读文献库操作，供人工复核。

|验收项|模型实际陈述|Wilson 原文及 PDF 页码|Polisis 原文及 PDF 页码|判定与理由|
|---|---|---|---|---|
|数据关系|目标部分说 Polisis 复用 OPP-115 作为监督标签来源。数据部分说它另抓取 130,326 份返回 HTTP 200 的政策训练词向量。|第 4 页表 1 和 §4，`OPP-115 Corpus`、`Annotated Data Practices 23,194`，对应残片编号 `ev-65ced696d5ecc0780c55f37d`。|第 5 页 §4.1–4.2，`trained a word-embeddings model`、`requires a labeled dataset`，同一实际编号 `ev-27d8e4298d13def5388c41d4` 的后段说明该分类数据来自 OPP-115。|**部分通过。** 残片确实区分两路数据，双方原文支持所述关系。输出在 Polisis 数据项第一条后截断，数据比较项及可回查的网页交付未完成。|
|方法关系|目标部分只说 Wilson 有部分自动化实验，Polisis 有预测高层和细粒度标签的分层分类器。数据部分提到 Wilson 的标注类别、属性和文本片段统计。|第 2 页 `feasibility of partly automating` 来源为 `ev-cbc22ca63c343425a3f828e0`。第 4 页已出现的原文编号支持人工标注细节。|第 3 页 `10 high-level and 122 fine-grained privacy classes`，对应 `ev-8373b00f6892d6d07082e167`。|**未通过。** 残片有方法轮廓，但没有输出 Wilson 的 LR、SVM、HMM 各自预测什么、人工标注怎样接入实验，以及与 Polisis 的分层类别和属性预测有何区别。|
|评价边界|没有生成评价陈述。|没有实际评价引文。第 8 页划分与第 9 页表 3 已在请求中。|没有实际评价引文。第 6 页的划分、Other 处理及指标脚注已在请求中。|**未通过。** 首答未到达评价部分。划分、标签、微平均与宏平均以及不能直接排名的解释都无法从本次模型回答核验。|

[原始残片 9 个编号与实际 PDF 片段的映射](run/raw-citation-verification.json) · [从文献库只读打开 Wilson 第 4 页](run/browser-1796265122664/manual-original-wilson-p4.png) · [从文献库只读打开 Polisis 第 5 页](run/browser-1796265122664/manual-original-polisis-p5.png)

## 故障位置与阶段决定

最早的失败发生在**原始回答生成层**。所需正文已实际送达，网关耗尽输出预算后在数据段返回不完整 JSON，产品在结构检查时判定截断，未进入引用绑定，也未交付可在网页查看的比较。残片已补上上一轮漏掉的独立词嵌入语料说明。方法和评价没有完整输出，因此无法判断全文输入能否改善这两项。 [上一轮选段真实验收](../stage4a-live/report.md) · [本轮调用与阶段状态](run/first-live-outcome.json)

**保留首答，停止于 4A。** 未追加模型调用，未生成候选或写入正式研究问题，未修改产品提示词，未提交、未部署。真实调用实例和禁用模型的只读补拍实例均已关闭。 [真实实例关闭回执](authorized-shutdown.json) · [只读实例关闭回执](read-only-final-shutdown.json)
