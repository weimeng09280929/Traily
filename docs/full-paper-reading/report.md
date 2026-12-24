# 单篇论文全文阅读与 PDF 对照验收

2026-12-03，北京时间。使用本机 8126 隔离账号和项目，沿用此前上传的 Wilson 正式 PDF。真实模型未启用，未进入 4B，未提交、未部署。

## 操作方式与实际网页

在研究对话的「查看研究进展 → 文献与报告」打开论文卡，点击「打开原文」。只勾选一篇已上传论文时，输入框下方也有同名快捷入口。右侧本地阅读器支持连续滚动、上一页和下一页、输入页码、缩放、适应宽度、扩大和收起。桌面端扩大 PDF 后，左侧仍可编辑和发送消息。

「通读这篇论文」会在编辑器中锁定下一次提交的论文与版本。输入问题并点击发送，才会调用提供方。对新回复的有页码引文，点击「原文」会在同一阅读器定位物理页。展开「回答生成时的文字片段」可以独立核对文字快照。历史引用带版本时，预览只接受当时的字节版本。没有版本记录的早期引文继续提供文字快照。没有物理页码时明确提示无法定位原页。

- [完整首页](01-wilson-first-page.png) · [发消息前查看第 9 页](02-table-before-reading.png)
- [第 4 页引文](citation-4.png) · [第 8 页引文](citation-8.png) · [同屏显示第 9 页表 3 和左侧回答](citation-9.png)
- [刷新后打开历史引文](03-reload-table.png) · [窄屏](04-narrow-reader.png) · [无页码文字快照](05-unknown-page.png)

## 验收结果

|检查|结果|证据|
|---|---|---|
|右侧能否显示完整原件|通过。Wilson 11 页原件从本项目读取，PDF.js 渲染实际排版。截图人工确认第 9 页含 Table 3 和 Micro-Average 行。打开、翻页和扩大阶段固定提供方调用 0 次。|[网页操作记录](browser-proof.json)|
|固定提供方是否收到全文|通过。最终单次请求包含 38 个互不重叠的连续片段，物理页 1–11，提示正文计 55,664 UTF-8 字节。重新按页拼接与 pypdf 逐页提取结果逐字一致。第 4 页标注流程、第 8 页训练／测试划分、第 9 页表 3 微平均行均实际送入并被固定引文引用。|[11 页比对](coverage.json) · [实际提供方输入](provider-input.jsonl) · [保留的回复](saved-message.json)|
|跳页和历史恢复|通过。网页依次点击第 4、8、9 页引文，核对实际渲染画布和快照页码。刷新后再次得到第 9 页，在 Wilson 和 Polisis 间切换后回到 Wilson，第 9 页和原件标题一致。|[跳页记录](browser-proof.json)|
|边界|书目卡显示「尚无 PDF，可上传或关联」。无页码网页反例把一条引文副本的页码置空，显示文字快照且不请求 PDF。窄屏复测缩放和返回，恢复第 8 页。实际 API 验证跨账号访问与书目预览返回 404、版本不符返回 409。|[浏览器边界](browser-boundaries.json) · [API 回归](final-endpoint-tests.xml)|
|真实模型的科学回答|待真实模型验收。最终网页使用固定提供方 1 次。此前有 1 次离线尝试收到全部页面，但整页引文超过现有快照上限，回答未保存。修正后通过。全轮真实调用 0 次。|[初次离线请求](initial-provider-input.jsonl) · [最终请求终态](request-status.json)|

Wilson 无空白或提取失败的物理页。模型收到的是 PDF 可提取的文字，含图表题名和可提取的数值。图像像素、扫描内容和表格版式只在右侧阅读器可见。界面提示图表相关页面需要对照原件。其他 PDF 的无文字页和提取失败页按物理页记录原因。全文阅读按配置路由的上下文额度、结构化契约和输出预留拆批。只有全部批次成功后才保存覆盖声明和批次范围。六批是本轮请求上限，超出会在调用前明确提示。分批覆盖使用受控小预算回归，Wilson 浏览器实测走单批。

## 回归

联合回归 **51 项全部通过**。其中全文阅读 2 项、普通选段与单篇阅读 35 项、双论文比较 7 项、发现线索解析 7 项。最终预览改为对实际响应字节校验版本后，2 项全文及 API 用例再次通过。 [联合回执](final-regression.xml) · [最终预览专项](final-endpoint-tests.xml)

## 代码与复现

- `web/api.py` 的 PDF 预览路由使用现有项目权限及本地原件定位，按实际响应字节校验版本。既有下载路由继续可用。
- `web/static/conversation-home.js`、`web/static/conversation-home.css`、`web/static/pdf-panel.mjs` 实现同一侧栏阅读器、页码跳转、快照及全文入口。渲染依赖是本地固定版本 PDF.js 4.10.38，附许可证。
- `core/workspace/full_paper.py` 按物理页独立抽取正文、分配不重叠的可引用范围、按路由额度分批，并核对各批原文编号。`conversation_schema.py`、`conversations.py`、`guide.py` 和 `web/conversation_api.py` 接入普通对话的独立全文模式。`config/tasks.yaml` 和 `core/llm/task_router.py` 声明全文路由的有效上下文额度。
- `tests/test_full_paper.py` 验证账号隔离、版本校验、原件响应、逐页文本相等、多页引用及分批覆盖。

```powershell
.\venv\Scripts\python.exe -m pytest tests/test_full_paper.py tests/test_question_guided_paper_reading.py tests/test_two_paper_comparison.py tests/test_discovery_reading_resolution.py --basetemp=.pytest_cache/full-paper/repro -q
node --check web/static/conversation-home.js
node --check web/static/pdf-panel.mjs
git diff --check
```

同一工作区的离线网页脚本保存在 `.pytest_cache/full-paper/`，依赖既有隔离数据与 Edge。通过 `run-web.ps1` 启动本地固定提供方和网页操作，结束时停止实例。证据目录里的输入记录已存在，重跑请使用独立证据输出路径。 [主实例关闭回执](shutdown.json) · [边界复核实例关闭回执](boundary-shutdown.json)
