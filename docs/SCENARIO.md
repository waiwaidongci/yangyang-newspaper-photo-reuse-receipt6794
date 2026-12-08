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
