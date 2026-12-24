# 4A 收尾修复与验收

2026-12-02，北京时间。保留 `docs/stage4a/` 的首轮报告和证据。本轮只修改 4A 的同作品拦截和对应回归用例，未进入 4B，未提交、推送或部署。

## 同一正式 DOI 的拦截

修复前，通过正常消息 API 向隔离项目发送比较请求。两条可读记录为 `paper_46c6d71c6f4b` 和 `birch`，采用记录分别为 `10.5555/shared-work` 和 `https://doi.org/10.5555/SHARED-WORK`。两条记录均无预印本标签。接口返回 HTTP 200，进入双论文比较，调用离线提供方 spy 一次。 [修复前失败回执](before.xml)

`core/workspace/guide.py` 继续读取两份实际选材的已采用身份并使用 `normalize_doi`。两侧采用 DOI 规范化后相同且非空，直接抛出业务错误。预印本说明仍可在与另一项研究比较时显示。`tests/test_two_paper_comparison.py` 新增三种数据组合，检查同 DOI、同题名且 DOI 不同、两侧 DOI 均为空。已有线索和关联 PDF 去重及预印本与正式版回归也纳入本次重跑。

修复后的 API 负例使用 `paper_1906067e58fe` 和 `birch`。采用的两条 DOI 仍为 `10.5555/shared-work` 和 `https://doi.org/10.5555/SHARED-WORK`。返回 **HTTP 422**，提示「所选材料对应同一项研究，请再选一篇独立论文」，提供方调用 **0 次**。同题名、不同采用 DOI 与两侧 DOI 为空的对照均返回 HTTP 200，各调用离线提供方一次。 [API 验收数据](api-proof.json)

## 真实模型科学验收待授权

核对了工作区和既有隔离运行目录中的授权记录。最近一份已保存的单篇付费窗口于北京时间 2026-11-12 19:40:18 到期，未找到适用于本轮的有效授权。Wilson 和 Polisis 的原件及项目中已上传副本均与首轮 SHA-256 一致，固定问题和两条选中记录已核对。本轮真实模型调用 **0 次**，没有科学验收的新会话、实际输入、输出或页面终态。需要授权在隔离账号版通过现有网页用指定真实提供方和模型发起一次 Wilson／Polisis 比较；若使用付费模型，授权须覆盖该次调用费用。 [待运行的固定输入和状态回执](scientific-run-status.json)

|系统实际判断|A 的引文与 PDF 页码|B 的引文与 PDF 页码|通过／部分通过／失败|理由|
|---|---|---|---|---|
|研究目标未生成|—|—|未验收|没有真实回答与双方引文。|
|数据关系未生成|—|—|未验收|无法评定是否正确区分 OPP-115 监督训练与词嵌入语料。|
|方法关系未生成|—|—|未验收|无法评定是否说明类别、属性、文本范围，以及 Wilson 的自动分类实验。|
|评价边界未生成|—|—|未验收|无法评定是否有证据支持划分、任务和聚合口径的差异。|

## 复现命令

```powershell
.\venv\Scripts\python.exe -m pytest tests/test_two_paper_comparison.py tests/test_question_guided_paper_reading.py tests/test_discovery_reading_resolution.py --basetemp=.pytest_cache/stage4a-closeout-repro -o junit_family=xunit1 --junitxml=docs/stage4a-closeout/repro.xml -q --tb=short
git diff --check
```

回归使用每个用例的临时隔离项目和进程内 FastAPI TestClient，由用例退出时关闭。本轮没有启动独立网页服务。

## 回归结果与阶段结论

实际执行 **49 项，全部通过**。双论文对照 7 项、问题导向论文阅读 35 项、发现材料解析 7 项。 [最终 JUnit 回执](regression.xml)

同一正式 DOI 检查通过。真实模型科学验收待授权，暂无可判定通过、缺证或读错的模型判断。当前暂缓进入 4B，直到本案例的核心比较判断通过真实模型及双方原文核对。
