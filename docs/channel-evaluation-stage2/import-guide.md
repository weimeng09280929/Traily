# 期刊年度数据导入（第二阶段）

本部署未配备 Clarivate/JCR、中科院授权数据；默认库为空。导入器不联网，不推测分区，也不把测试值当真实数据。维护者须确认所持数据许可允许在本部署使用。

在仓库根目录执行 PowerShell：

```powershell
# 导入授权 JSON 数组；重复导入完全相同的记录不会增加行
venv\Scripts\python.exe -m tools.import_channel_evaluations C:\data\authorized-journals.json
# 指定部署共享的渠道资料库；启动服务时用同一路径
$env:SRA_CHANNEL_DATA_DB = 'C:\data\channel-evaluations.sqlite'
venv\Scripts\python.exe -m tools.import_channel_evaluations C:\data\authorized-journals.json --database $env:SRA_CHANNEL_DATA_DB
```

未设置环境变量时为 `%LOCALAPPDATA%\ScientificAgent\channel-data\evaluations.sqlite`。这是公开渠道资料库，不保存项目、用户或人工采用关系；项目自身的 adopted/decision/revision 仍在原项目数据库。文献列表只读本地目录与数据库，不发外网请求。

## 格式

UTF-8 JSON 数组，每项：

|字段|要求|
|---|---|
|system|`SCIE`、`JCR_JIF` 或 `CAS`，三者不可混写|
|year|整数年度，1900–2200；是数据适用年度，不是抓取日期|
|version|具体发布版本，非空；版本名应包含提供方可核对的发布信息|
|channel_id|维护者稳定渠道编号，同体系同版本一致；不能用作品 DOI/Work ID|
|name|规范期刊全称，不能填数据库名|
|issns|有效校验位的印刷/电子/ISSN-L 数组；可空，但 source_id 必须有一个|
|source_id|可空，仅允许 `https://openalex.org/S数字` 渠道标识|
|aliases|已核对完整别名数组；不可加入含混简称；冲突别名会交人工核对|
|subject|具体学科；SCIE 固定填 `SCIE`|
|subject_level|SCIE: `coverage`；JCR_JIF: `jif_category`；CAS: `major` 或 `minor`|
|quartile|JCR/CAS 整数1–4；SCIE 为null|
|indexed|仅SCIE: true明确收录、false明确未收录、null未知；其他体系null|
|source_url|可追溯 HTTP(S) 原始记录/发布入口；不提供下载权限绕过|
|source_name|提供方与数据名称|
|license_note|本部署使用许可或来源使用条件说明，不应填写密钥|

同刊同年多个不同学科分别写多行，全部保留；CAS 大类、小类分别写行。没有该年记录显示“该年度未核验”，不取最新年份补齐。SCIE null 不等于 false。多份同年版本不擅自选取，由页面版本选择器明确指定。

唯一键为 `(system, year, version, channel_id, subject_level, subject)`。同键但分区或其他值不同整批拒绝；同一渠道标识映射多个 channel_id 也拒绝。先验证整批，再通过单个 SQLite 事务发布；任何失败均回滚。不同版本可并存，修订已发布数据请导入新 version。导入和页面均不改变上传 PDF 或引文快照。

## 只在隔离环境运行的示例

`tests/fixtures/channel_evaluation_synthetic.json` **完全是合成分区，不能用于真实评价**。已故意标明“隔离合成测试数据 / 无真实分区含义”。以下命令不会触及默认部署库：

```powershell
venv\Scripts\python.exe -m tools.import_channel_evaluations tests\fixtures\channel_evaluation_synthetic.json --database .pytest_cache\channel-stage2\journal-fixtures.sqlite
```

示例覆盖 TDSC 2021 多 JCR 学科、2022不同值、CAS大/小类、SCIE未知。用于检验展示功能，不能宣称这些是该刊真实分区。页面始终显示实际年度、版本和来源名称。

## CCF 目录维护

本地版本化 JSON 位于 `content/channel-evaluations/`。升级时另存新版本，保留旧目录、来源链接、采集时间、官方发布依据及条目定位；不要覆盖旧版本来改变历史含义。页面可选已有版本。评价每次从当前 adopted 和本地目录重新计算，指纹包含渠道、目录及年度数据，不会把人工修改前的等级缓存回来。每条新增别名须人工核对完整名称；`CCS` 等简称、DOI 前缀、出版社或主题不得授级。
