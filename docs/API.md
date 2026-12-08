# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`；部分业务拒绝（如换版后未签卷宗被阻断）会在
`error.details` 中携带结构化决定。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key；当前 `issue-evidence-copy`
声明可重放，同一键与同一输入的重试返回首次签发响应且 `replayed=true`，不会重复签发。
业务读取始终重新读取状态或权限；检索动作即使携带幂等键也不缓存旧结论。
新增的定时换版与卷宗核验动作（`schedule-photo-rights-edition`、
`rotate-scheduled-editions`、`verify-evidence-copy`、`reconcile-evidence-copies`
等）与其他动作一样通过 `POST /v1/actions/{action}` 调用，动作清单以
`GET /v1/actions` 为准。审计接口只返回动作、时间和输入摘要。
