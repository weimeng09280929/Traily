# 修复4：仅本地附件榜题

范围：仅修复榜题“链接或本地附件至少一项”，保留学者、团队必须有公开主页的既有语义。未发外网、未调用模型、未启动实例。网页验收由主执行端统一完成，本小节只报告隔离API实测。

## 修复前复现

命令：

```powershell
venv\Scripts\python.exe -m pytest tests/test_discovery_attachment_challenges.py -q --tb=short --junitxml=docs/discovery-stage3-hardening/attachments/before.xml
```

修复前 **5失败、3通过**，见 before.xml / before.log。仅附件榜题被 homepage 的公开URL校验拒绝；链接+附件虽保存但没有 attachment_name；缺少链接/附件时没有针对性的约束提示。两个没有URL的附件榜题、重登后项目原件核对也无法开始。

## 实现

- `core/workspace/discovery.py::ObjectInput`：challenge 接受空/省略 homepage，仅当 homepage 或 attachment_id 至少一项存在才通过；team/author 仍需有效公开主页。空URL不填占位值。
- `DiscoveryStore.save_custom`：没有URL时使用附件ID、对象类型和名称形成对象身份。两个不同原件即使榜题同名也能各自保存。来源记录可回到本账号本地附件，并保留用户提供、未独立核验状态。
- `web/api.py::discovery_create/discovery_update`：先校验附件属于当前账号，再读取该账号内原始文件名；不信任客户端提交的附件名称。上传接口保存原文件名sidecar，旧附件没有该信息时明确显示“旧附件（原名未保存）”。
- `web/static/discovery.js`：榜题表单动态取消homepage必填，同时在无URL/无附件时拦截提交并给出明确提示；详情显示原附件名称和本地打开入口，没有URL时不显示无效“打开公告”链接。项目需求带入 attachment_name，原24题的 deadline_note 在项目需求详情展开显示。
- 账号内下载检查沿用 `_discovery_attachment_path`；未扩大外网权限。

## 修复后实测

`after.xml`、`after.log`：**8项通过**，覆盖链接/附件四种组合、学者团队主页约束、无URL不同原件的独立ID、另一账号下载/创建/更新引用拒绝、正常项目加入、重新登录后的原PDF字节哈希与原24题截止日期说明保存。

同一附件ID按内容哈希去重，名称保留该账号第一次上传时保存的原名。已存在的旧附件如果之前没有保存名称，不能恢复未知的历史文件名，仍能打开原件。
