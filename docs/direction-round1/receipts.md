# 第一轮网页验收和请求回执

[复核首页](README.md) · [目录逐项核对](catalog.md) · [复现与改动](reproduce.md)

**实测环境**　2026 年 12 月 22–23 日，在本机回环地址启动独立演示实例，使用 Edge 159.0.4402.72 和 Playwright 操作正常网页。主验收视口为 1500 × 1080 与 390 × 844。关闭真实推理，临时项目、期刊库、浏览器上下文与原工作区隔离。四条主路径没有前端异常或应用接口错误。书目站点和浏览器打开的第三方网站另记。

## 从什么状态开始

改动前同一工作区已在网页复现。只报专业没有外查。[原目录入口](../images/direction-round1/before-catalog.png)和[原关键词输入](../images/direction-round1/before-free.png)各得一篇候选，文献库为零。[自然说法](../images/direction-round1/before-natural.png)没有进入选题查找。这是工作区基线，未将它标成期中正式发布版本。

## 真实输入和保存

| 路径 | 操作和结果 | 刷新后 |
| --- | --- | --- |
| 目录 | “我学信息安全，还没想好” → 数据与隐私相关分类 → [选择 App 隐私政策用途问题](../images/direction-round1/privacy-01-catalog.png) → 主动查找。4 篇、1 项研究项目、0 个相关榜题。按 2023 年筛到一篇，按 Internet Interventions 筛到一篇。 | 选两篇和一项团队来源，一次保存。相同内容再次提交返回 `repeated=true`，版本仍为 1。恢复两篇勾选和原理由，库中仍为两篇。 |
| 自由输入 | “[我想分析隐私政策，每周五小时](../images/direction-round1/free-01-natural.png)” → 确认领域 → 查找相关方向。发话阶段无外查，查找后 4 篇、1 项研究项目、0 个榜题。 | 测试未保存这组。时间条件仅见于[本地建议](../images/direction-round1/free-02-local-time.png)。原来的“隐私政策分析，每周五小时”另做了回归。 |
| Android 权限 | “帮我找 Android 权限变化的研究方向” → 确认领域。4 篇，先确认 [ACSAC 会议](../images/direction-round1/android-02-acsac.png)，再确认 [IEEE Access 期刊](../images/direction-round1/android-04-journal-verified.png)。两次确认后库中仍为零。 | [只保存期刊一篇](../images/direction-round1/android-06-journal-reopened.png)。2020 年默认查询，四项年度数据均有明确缺口。 |
| 图文内容安全 | “我学信息安全，想知道图片和文字放在一起时，系统怎么识别内容风险。帮我找方向。” 4 篇，先查主会，切换两版目录，保存、更正、回看历史，最后重新采纳。 | [重开后](../images/direction-round1/image-07-reopened.png)有 1 篇、1 份选择，当前书目版本为 3。未混用 arXiv DOI。 |

保存回执时间采用 UTC，截图显示的是浏览器本地时间。以下三项对应主验收同批的三个独立项目。图文安全的连续截图取自更新出处入口后的完整复测，同一项目内连续完成所有步骤。

| 项目 | 首次保存时间 | 实际记录与自选理由 |
| --- | --- | --- |
| 隐私 | 12 月 23 日 06:39:38 | [10.1016/j.invent.2018.12.001](https://doi.org/10.1016/j.invent.2018.12.001)、[10.1136/amiajnl-2013-002605](https://doi.org/10.1136/amiajnl-2013-002605) 与 [Usable Privacy Policy Project](https://www.usableprivacy.org/data/)。“先对照两篇对隐私政策的数据用途和共享范围的定义。” 两篇仍可待核，团队只存为问题来源。 |
| Android | 12 月 23 日 06:39:57 | [10.1109/access.2020.3041432](https://doi.org/10.1109/access.2020.3041432)。“先核对应用版本与权限请求的观察范围。” |
| 图文 | 12 月 23 日 06:40:28 | [OpenAlex W3023989664](https://openalex.org/W3023989664) 与[正式论文集](https://proceedings.neurips.cc/paper_files/paper/2020/hash/1b84c4cee2b8b3d823b30e2d604b1878-Abstract.html)。“先读图文单独呈现和合在一起的对照例子。” |

**窄屏实测**　图文与隐私测试均先输入“草稿保留，接着核对版本”。对应的消息列表滚动值分别为 454 → 454、1564 → 1564。关闭抽屉后原按钮重新取得焦点，草稿逐字一致。页面、推荐区、抽屉和正文横向溢出都为 0 像素。[隐私列表](../images/direction-round1/privacy-10-mobile-list.png) · [详情](../images/direction-round1/privacy-10-mobile-drawer.png) · [返回](../images/direction-round1/privacy-10-mobile-returned.png)

## 真实书目请求

主验收 6 次上游请求，5 次 HTTP 200，1 次 HTTP 429。计时取外部 HTTP 调用前后，含网络等待。已将目标、操作、状态与项目审计逐项对应，最后一列为审计事件 ID 的前 12 位。完整标识在离线包的 `receipts.json`。书目请求与模型请求分别计数。

| 场景 | 请求目标 | 实际主题或参数 | 状态 | 毫秒 | 事件 |
| --- | --- | --- | --- | ---: | --- |
| 隐私目录 | api.openalex.org/works | `mobile app privacy policy data practices disclosure analysis` | 200 | 1,962 | `6d1191561dd3` |
| 点击自动核验 | api.crossref.org/works | `10.1016/j.invent.2018.12.001` | 429 | 9,213 | `8ebf1558873f` |
| 同一次核验 | api.openalex.org/works | `doi:https://doi.org/10.1016/j.invent.2018.12.001` | 200 | 979 | `a26661ca9773` |
| 隐私自由输入 | api.openalex.org/works | `mobile app privacy policy data practices disclosure analysis` | 200 | 2,078 | `2fb42c916541` |
| Android | api.openalex.org/works | `Android app permission requests evolution releases longitudinal` | 200 | 1,384 | `2c622f8e6dc7` |
| 图文安全 | api.openalex.org/works | `multimodal memes hate speech` | 200 | 21,365 | `f7ecbaf5e99a` |

- 主题查询每次取 12 条上游结果，DOI 过滤最多取 4 条。推荐界面按相关性和稳定书目标识筛选。没有把完整对话、每周可用时间、私人文件或个人笔记拼进查询。
- 两个隐私路径的海洋赛事请求均为 0。主验收中浏览目录、等待学生选择、筛选、切换目录版本、保存和重开均不增加书目请求。所有主验收步骤的应用模型事件为 0，无模型请求或回包标识，未测推理能力、用量和费用。
- 后续用同一组主题复测新增的出处入口。Android 与图文 OpenAlex 分别返回 200，耗时 1,751 毫秒和 2,134 毫秒，事件 `205bec26704f`、`7d5204e086b4`。新增期刊链接断言后单独再测 Android，200、1,668 毫秒、`8256e3db8c45`。这些是独立运行，未计入主验收 6 次。
- [此前双源均成功的隐私项目](../images/direction-round1/privacy-differences.png)另有 3 次实查，依次为 OpenAlex 主题、Crossref DOI、OpenAlex DOI，耗时 3,320、2,271、971 毫秒。[Crossref](https://api.crossref.org/works/10.1016/j.invent.2018.12.001)给出 2019 年和 Kristen O'Loughlin，[OpenAlex](https://openalex.org/W2905702366)给出 2018 年和 Kristen M. O'Loughlin。姓名写法和年份差异不证明是两人或两篇。关闭外查后重开副本，仍要求核对，前后事件集合相同，只有 `50d09af7b08b`、`abd1898f07a7`、`701aa0820e90`。

## 公开来源的落点与可见范围

**IEEE Access**　[A Comprehensive Analysis of the Android Permissions System](https://ieeexplore.ieee.org/abstract/document/9272963)，[OpenAlex](https://openalex.org/W3109572743)与前期留存的 [Crossref 登记](https://api.crossref.org/works/10.1109/access.2020.3041432)相符。期刊论文，2020 年，第 8 卷，216671–216688 页，ISSN 2169-3536。网页确认动作由测试者执行。没有把这次操作写成双源自动通过。其 2020 年收录和分区仍需核对 [Master Journal List](https://mjl.clarivate.com/)、[JCR](https://jcr.clarivate.com/) 和[中科院分区表](https://www.fenqubiao.com/)。

**两篇会议论文**　场所类别和作品类型的出处见[目录报告](catalog.md)。NeurIPS 图文论文的直接主题是图文表情包中的仇恨表达，不能外推为所有多模态风险的端到端系统或榜题成果。

**练习修订**　[Windy 隐私政策](https://account.windy.com/agreements/windy-privacy-policy)定位至 Website and the App 下的 Geographic area-related services。用中文补充天气小组件和雷达信息的服务目的，原句与说明分开。另对照 [AccuWeather 第 2 节](https://legal.accuweather.com/privacy-policy/)。旧练习 2026-12-12 版保留，新版为 2026-12-23。原 MAPS 镜像实点遇浏览器错误，故新版指向 [PoPETs 出版页](https://petsymposium.org/popets/2019/popets-2019-0037.php)和[PDF 第 4 页](https://petsymposium.org/popets/2019/popets-2019-0037.pdf#page=4)，对应印刷页 69 第 3 节。已单独核对位置与 GPS 示例的文字。旧观察和引用继续保留各自快照。

下表记录从应用中实际点击的外站主文档，耗时到收到响应头，不计网站内的子资源。人工验证页即使 HTTP 状态为 200，也不能作为读到 PDF 的证据。

| 打开的链接 | 到达情况 | 毫秒 |
| --- | --- | ---: |
| NeurIPS 2020 正式论文集 | 200，网页题名和目标一致 | 1,334 |
| CCF 正式 PDF 第 57 页、CCF 发布说明 | 两次均为 200 HTML，Edge 显示滑动验证页。正式附件已在此前独立取得并按摘要核对 | 459、266 |
| IEEE DOI 及出版方 | DOI 返回 302，IEEE 站点返回 202，未在此次浏览器跳转中读到题名 | 707、1,114 |
| IEEE 论文的 Crossref 备用入口 | 429，未取得本次登记回包 | 1,470 |
| MAPS 第 4 页、出版页 | 200 PDF、200 HTML，出版页题名一致 | 1,094、1,042 |
| Windy、AccuWeather | 两个网页均返回 200 HTML | 539、1,237 |

## 受控回放和补充回归

**回放全部在临时数据目录内。** 本组拦截 3 个 HTTP 请求，真实出网为 0。合成 DOI `10.5555/replay-1`、年度数据、回放论文题名和上传样本只用于检验产品行为。外部请求表中的实查未使用这些记录。

| 场景 | 直接依据 |
| --- | --- |
| 双源严格匹配及迟到响应 | [自动匹配](../images/direction-round1/replay-android-01-auto.png)。查验后立即关闭抽屉并切至作者与团队，原卡片在结果抵达后更新，不夺走当前面板。单源自证、年份或渠道冲突、ISSN 冲突、类型冲突、缺年及超时通过接口测试保留待核。 |
| 缺年和分区 | [2024 年缺口](../images/direction-round1/replay-android-02-year-missing.png) → [2021 合成多学科](../images/direction-round1/replay-android-03-synthetic.png) → 切换到 2022，未残留 2021 的版本。所有示例数值均无真实评价含义。 |
| 会议与版本排除 | [短文](../images/direction-round1/replay-android-04-excluded-0.png)、[预印本](../images/direction-round1/replay-android-04-excluded-1.png)、[Workshop](../images/direction-round1/replay-android-04-excluded-2.png)实走网页。Demo、Findings、未知、仅同名、仅缩写、缺类型依据的 Full/Regular 另走逻辑测试。 |
| 绑定与旧引用 | [原件范围](../images/direction-round1/replay-android-05-pdf-scope.png) → [实际预览](../images/direction-round1/replay-android-06-bound-file.png)。原件 1,489 字节，SHA-256 为 `c4b59143157f0e97b0154763c4f48bf6c451e41e87474aa79c47295b6834b5c5`。预览返回版本、原始字节和拒绝候选后的再次读取一致，没有虚构已读或摘录。 |
| 跨账号与历史 | 两个隔离账号经 HTTP 接口验证。另一账号读他人选择与身份、改选择、发起核验、拒绝候选共 5 项均返回 404，同题在其自己的项目中无他人评价或理由。绑定已变化的旧请求返回 409。旧项目没有历史评级时不倒填当前版本。 |
| 选择一致性 | 旧版本覆盖新理由返回 409。重复 DOI 复用文献，重复需求复用原记录。存在同名歧义或混入其他消息候选时，批量操作整体拒绝。独立海洋案例以已有榜题验证保存和截止状态，不作为信息安全方向的来源。 |

### 五组原有网页回归

另有 19 条应用网络审计事件，模型为 0。下列耗时为应用审计的毫秒数，和主验收的 HTTP 外层计时口径略有不同。离线包保存了事件标识、状态与耗时。老脚本没有记录每个直接上游参数的地方，仅标明测试场景。

| 脚本 | 结果和证据范围 |
| --- | --- |
| `major_catalog_browser.cjs` | 通过。OpenAlex 查隐私、Android、海洋、隐私中文词，2,638 / 10,779 / 1,580 / 3,653 毫秒。海洋通知 372 毫秒。隐私出版商链接止于重定向，未计正文可见。 |
| `direction_practice_browser.cjs` | 通过。隐私主题、海洋主题、中文“隐私政策分析”分别为 1,461 / 1,735 / 1,872 毫秒。仅海洋案例查通知 414 毫秒。Android 练习使用仓库夹具，保存失败为故障回放。 |
| `direction_discovery_browser.cjs` | 保存、去重和追问通过。OpenAlex 15,283 毫秒超时，Crossref 5,217 / 7,953 毫秒成功，结果标为部分返回。旧脚本点开的 ijrpr.com 链接出现浏览器错误，未计正文可见。 |
| `direction_official_challenges_browser.cjs` | 独立海洋案例通过。OpenAlex 1,643 毫秒，[通知](https://www.sio.org.cn/index.php/a/snyw/22480.html)查验与刷新 515 / 362 毫秒。 |
| `direction_figure_browser.cjs` | 原图查看、回到阅读及缺图降级通过。OpenAlex 三次 1,809 / 2,794 / 22,106 毫秒，独立海洋通知 508 毫秒。图片加载失败为主动注入。 |

这组回归包括海洋题的显式测试，与隐私查询零海洋请求的判定按消息分开。早期调试曾遇书目超时、领域确认弹窗和回放脚本变量作用域错误。已修正相应处理并重跑，未将失败尝试计为通过。以上次数对应列出的验收批次，不代表整个开发过程所有访问。
