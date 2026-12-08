# 馆藏新闻底片再刊卷宗

河埠报影像档案室正在核对周年特刊第 5 版的旧码头照片。版面编辑把底片号和裁切方框发给档案员，由档案员从授权单、本报署名通知和撤回件确认是否可排印。

按刊名、版次、版页和排印日筛出适用照权，再验证裁切矩形被单一适用许可完整覆盖，输出最紧的许可范围、四边余量和可随排印档交接的引用卷宗。

## 在线操作

| 操作 | 用途 |
| --- | --- |
| `open-evidence-shelf`、`advance-evidence-clock` | 登记证据架并按当前值推进业务时钟；时钟越过登记的生效切片时，同一事务内完成定时换版并对账未签卷宗 |
| `stage-photo-rights-edition` | 固化草案及脏数据隔离结果，重复提交同样内容可重放 |
| `publish-photo-rights-edition` | 校验草案依赖的代数，再原子调整当前资料版次；带 `effective_clock`（或 `effective_at`）时改为登记定时换版 |
| `schedule-photo-rights-edition`、`cancel-scheduled-photo-rights-edition`、`list-scheduled-photo-rights-editions` | 为已审核草案登记、撤销、查询未来生效时钟切片；档案馆可提前录入撤稿 |
| `rotate-scheduled-editions` | 调度节拍：按当前时钟激活到期版次，并由系统逐份决定未签卷宗是否重备 |
| `register-audience`、`revoke-audience` | 按预期纪元更新读取角色、可引用范围与交付渠道 |
| `check-photo-reuse-placement` | 按 `words`、`negative`、`journal`、`edition`、`page`、`placement`、`print_day` 检索当前证据并返回原文 |
| `open-photo-placement-file`、`refine-evidence-question` | 保存首次问题，并按当前回合号提交追问 |
| `prepare-evidence-copy`、`issue-evidence-copy` | 基于可交付回合生成摘要，签发前重新校对证明；`issue-evidence-copy` 可配合 Idempotency-Key 安全重试 |
| `verify-evidence-copy` | 按卷宗编号核验已签发卷宗的回执、当时版次与引用快照，换版后仍可核验 |
| `reconcile-evidence-copies` | 换版后对未签卷宗按现行证据逐份给出 `reprepared`/`blocked`/`unchanged` 决定并写入对账留痕 |

资料架中的版次以已发布指针为准，同一草案保留当时的底稿与逐条验收结果。更正草案只替换或撤下指定来源，正常材料随版次继承。标题、原文和结构化条件进带权倒排，候选按业务匹配度、词项分值和来源编号排序。公开引文返回文档版本和读者的引用指印。任何新发布或权限纪元变化都会使旧版证明失效。

定时换版以业务时钟的生效切片为准：撤稿草案可先登记为 `scheduled` 并指定 `effective_clock`，登记与待签卷宗都不影响生效前的检索；时钟推进到（或越过）生效切片、或调度节拍执行时，到期版次与当前指针在同一事务内原子切换，之后同一问题的检索只按新版次作答，旧证明不得沿用。换版瞬间系统对每份 `pending` 卷宗重新校对：现行证据仍可出具且证明变化时自动重备（`reprepared`，卷宗改绑新证明后可继续签发）；若已被撤稿、不再可出具或读者权限失效，则判定 `blocked`，卷宗保持未签并附原因，须由编辑另开核验回合。已 `issued` 的卷宗保留签发时的版次、决策、引文与回执快照，换版后仍可用 `verify-evidence-copy` 按编号核验；同一卷宗编号只有一行签发记录，`issue-evidence-copy` 的重试（同编号重放或同一 Idempotency-Key）返回原回执，不会重复签发。

运行环境默认面向可信操作端。外部接入方负责鉴别来访者和编目员身份，并把 `actor`、来源更新与授权操作绑定到真实操作身份。逻辑时钟记录已确认的资料生效切片，日期字段与业务条款按各自定义的刻度处理。

用 `python3 -m service --db state/demo.sqlite3 demo` 可以在全新数据库走完整日班流程。先导入并隔离损坏行，再签发首份回执。更正版在提交审核时暂不影响查询，发布后旧回执失效。后续收窄问题并撤销访问，验证新纪元不能读回之前的引用。重复演示可换一个新的数据库文件。

定时换版的完整叙事见 `fixtures/rotation.json`，可用 `python3 -m service --db state/rotation.sqlite3 demo --scenario fixtures/rotation.json` 走查：提前登记 N48-12 撤稿于时钟 20 生效；生效前同一照片仍返回旧许可并可备好待签卷宗；时钟 15 时换版未触发，时钟 20 原子换版并阻断该未签卷宗；同一问题改判 `placement_withdrawn`；生效前已签发的卷宗经 `verify-evidence-copy` 按编号核验通过，幂等重试不重复签发。

## 边界与退化

- 倒序页码和超出版社版框的裁切矩形隔离在入库拒绝清单。
- 版页和许可排印日均使用左闭右开区间。
- 仅与许可版框部分重合不能出具再刊卷宗。
- 多个覆盖许可选择占用版面最小且预留日窗最窄的许可。
- 即使只与撤回版面部分交叉也须停用卷宗。
- 署名多源意见不一致时保留原文供编辑核对。
- 纪念印刷渠道要求编辑复核。
- 新版权资料发布后旧接收凭证不能再签发。
- 定时换版只在业务时钟到达生效切片（左闭）后原子切换；已登记未生效的撤稿在生效前不改变任何检索结果。
- 换版时未签卷宗由系统按现行证据逐份决定是否重备；被撤稿或不可出具命中的卷宗只能阻断，不得自动签发。
- 已签发卷宗按编号核验的是签发时固化的回执与版次快照，后续换版不使其失效；同一卷宗的重试不产生第二条签发记录。
