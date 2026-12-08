# 历史新闻照片底片的报刊再许可授权的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`check-photo-reuse-placement` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `open-evidence-shelf` | `clock` |
| 2 | `register-audience` | `epoch` |
| 3 | `stage-photo-rights-edition` | `accepted`、`rejected` |
| 4 | `stage-photo-rights-edition` | `replayed` |
| 5 | `publish-photo-rights-edition` | `generation` |
| 6 | `check-photo-reuse-placement` | `decision`、`edition` |
| 7 | `open-photo-placement-file` | `turn`、`decision` |
| 8 | `prepare-evidence-copy` | `status` |
| 9 | `issue-evidence-copy` | `status` |
| 10 | `stage-photo-rights-edition` | `accepted` |
| 11 | `check-photo-reuse-placement` | `decision`、`generation` |
| 12 | `publish-photo-rights-edition` | `generation` |
| 13 | `read-current-evidence` | `changed`、`decision` |
| 14 | `issue-evidence-copy` | HTTP 410 |
| 15 | `refine-evidence-question` | `turn` |
| 16 | `revoke-audience` | `epoch` |
| 17 | `read-current-evidence` | HTTP 403 |

## 定时换版（撤稿预录与跨生效点交接）

对新库运行 `python3 -m service --db state/rotation.sqlite3 demo --scenario fixtures/rotation.json`，
20 个步骤逐步校验。场景中档案员先发布旧许可版次 `morning-edition`（generation 1，时钟 10），
再把 N48-12 撤稿草案 `retraction-edition` 登记为时钟 20 生效；柜台在生效前打开问题、备好
待签卷宗 `pending-retraction`，并提前签发另一卷宗 `issued-before-effect`。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1–4 | 开架、授权、录入并发布 `morning-edition` | `generation=1` |
| 5–6 | 录入撤稿草案并 `schedule-photo-rights-edition`（`effective_clock=20`） | `status=scheduled`、`generation=1` |
| 7–11 | 生效前检索、开卷、备两份卷宗并签发 `issued-before-effect` | `placement_reusable`、`status=issued`、`edition=morning-edition` |
| 12 | `advance-evidence-clock` 10→15 | `changed=true`、`rotations=[]` |
| 13 | 同一问题再检索（时钟 15） | 仍为 `morning-edition` / `placement_reusable` |
| 14 | `advance-evidence-clock` 15→20 | `rotations[0]` 为 `retraction-edition`、`generation=2`；对账 `pending-retraction` 为 `blocked/placement_withdrawn` |
| 15 | 同一问题检索 | `edition=retraction-edition`、`decision.state=placement_withdrawn` |
| 16 | `read-current-evidence` 回合 1 | `changed=true`、`original_edition=morning-edition` |
| 17 | `reconcile-evidence-copies` | 未签卷宗决定可复查、留痕 |
| 18 | `issue-evidence-copy` `pending-retraction` | HTTP 410 `copy_stale`，`error.details.reprepare=false`，卷宗仍为 `pending` |
| 19 | `verify-evidence-copy` `issued-before-effect` | `verified=true`、回执与签发时一致、`issued_edition=morning-edition`、`rotated=true` |
| 20 | 换版后不带幂等键重试签发旧卷宗 | HTTP 410 `copy_stale`（新版权版次下旧签发不重新生效；编号核验仍有效） |

需要验证“系统决定重备”的正向路径时：换版草案只更正来源原文/摘要而不改变可出具结论，
时钟到点后对账把 `pending` 卷宗改绑新证明（`reprepared`），随后 `issue-evidence-copy`
即可在新版次签发成功。带 `Idempotency-Key`（或 CLI `--request-id`）重试
`issue-evidence-copy` 时，首次成功响应会被原样重放（`replayed=true`），不会产生第二条签发记录。
也可用 `rotate-scheduled-editions` 在不移动时钟的情况下执行调度节拍。
