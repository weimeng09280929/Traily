# 修复3：原文关联可更换、解除及来源边归属

独立针对性回归先于修复执行：before.xml/log 两项均按预期失败，改绑返回409、解绑返回404。after-initial.xml/log 对同一两项复测通过；after.xml/log 包含9项修复3回归和原18项发现回归，共27项通过，不能把重复测试数量相加。

## 行为

- 新增只读 GET `.../discovery/link-pdf?clue_id=...`：返回线索原题名、当前PDF题名、原件是否存在和关联revision。读取旧关联不写库。
- POST仍复用原路径。传`pdf_id`改绑，传`null`解除，现有关系变更须带`expected_revision`。旧版首次绑定请求仍兼容；旧已绑定记录读出的revision为0，可在新页面更换/解除。
- 同一目标的重复请求幂等；迟到请求不能覆盖已切换到另一目标的最新选择。
- 新建 `discovery_links.py`：一次SQLite事务写入线索、旧PDF、新PDF，失败全部回滚。只改关联及来源元数据，不改原件、正文块、身份采用或已保存阅读快照。
- PDF来源分成直接提供的依据和以`clue_id`为所有者的关联边，展示字段聚合两者。两条线索共享PDF时，仅解除操作对应的边；独立提供的同团队来源也保留。
- 原版来源复制没有记录归属。遇到无法判断“独立来源/复制来源”的旧条目时保留并明确标“旧版未记录来源归属，历史待核对，不代表当前原文关联”，不能猜测后删除。
- 提供 `add_independent_origin`、`save_paper_with_origin_sync` 供论文去重复用分支调用：显式添加第二团队来源时也可同步其PDF边，不产生单边更新。
- 页面已提供“查看当前关联”“更换原文”“解除关联”。弹窗展示线索、当前PDF和将要选择的PDF题名；确认后弹窗与背景列表重载；历史引用仍指向当时原文。

## 测试范围

1. 正常上传入口后改绑A→B。
2. 解绑。
3. 两条线索共享A时改一条到B，另一条和A独立来源不丢；原件、chunks、快照不变。
4. 同一团队既有独立来源又由关联边提供，解绑只移除边。
5. 重复保存、重复解绑幂等；迟到版本拒绝。
6. 模拟事务第二次写入失败，三个材料全部保持原状态。
7. 旧关联只读不迁移，首次操作后保守保留不可判定历史来源。
8. 缺失PDF或非本项目目标拒绝，不改线索。
9. 两条线索共享同团队来源，解除一条仍保留另一条的明确边。

```powershell
venv\Scripts\python.exe -m pytest tests/test_discovery_links.py tests/test_discovery.py -q --tb=short --junitxml=docs/discovery-stage3-hardening/pdf-links/after.xml
node --check web/static/discovery.js
```

本子任务没有启动服务、发外网、调用模型、提交或部署。真实网页串行验收由主执行端统一进行；上述27项只表示离线/API结果。
