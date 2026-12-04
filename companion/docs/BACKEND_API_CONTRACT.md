# Kindren 后端接口契约（前端与开发板对接）

本契约说明 Kindren 后端暴露给前端应用与 ESP32-S3 开发板的真实受认证接口。所有状态与记忆写入均由 `CompanionCore` 与 `MemoryService` 真实执行，无任何模拟桩。

## 1. 认证与身份隔离

HTTP Control API 与小智 WebSocket 共用同一份设备凭据注册表（默认 `data/device-access.json`，由 `python -m companion.tools.provision_device` 签发）。

除健康检查 `GET /api/v1/health` 外，所有 `/api/v1/*` 请求必须在 HTTP 请求头携带：

```text
device-id: <设备ID>
Authorization: Bearer <该设备私有凭据 token>
```

- 认证失败返回 `401 Unauthorized`：`{"error": "AUTH_FAILED", "detail": "..."}`。
- 请求体缺失、非法 JSON 或 Pydantic 校验失败返回 `400 Bad Request`：`{"error": "INVALID_REQUEST", "detail": "..."}`。
- 服务端仅依据 `device-access.json` 解析出唯一 `user_key`，客户端无法通过 query 或 body 越权访问其他用户资源（资源不存在或跨用户访问统一返回 `404 Not Found`）。
- 常见状态码语义：`200 OK`（查询/轮次/中断/偏好/记忆操作/结束）、`201 Created`（新建会话）、`400 Bad Request`（参数校验失败）、`401 Unauthorized`（设备凭据无效或缺失）、`404 Not Found`（会话/记忆/风险事件不存在或跨用户越权）、`409 Conflict`（指定 `session_id` 已存在或与历史会话冲突）、`503 Service Unavailable`（`persistence` 或 `closing` 相关 `RuntimeError`，返回 `{"error": "CONFLICT", "detail": "..."}`）。

## 2. 启动方式

```powershell
# 方式一：独立启动 HTTP Control API（默认监听 127.0.0.1:8080，支持 --cors-origin 配置前端域名）
./scripts/run.ps1 api --db data/development.db --access-file data/device-access.json --port 8080
```

**与小智 WebSocket 同进程共宿（共享单 `WriterLease`）**：

当通过 `./scripts/run_xiaozhi.ps1` 启动小智网关时，在环境中设置正整数 `COMPANION_HTTP_API_PORT`（例如 `8080`），`companion.adapters.xiaozhi.runtime.get_core()` 会在同一 `CompanionCore` 实例与唯一 `WriterLease` 下以守护线程拉起 HTTP Control API（由 `_close_instances()` 随网关统一优雅关闭）：

```powershell
$env:COMPANION_HTTP_API_PORT = "8080"
$env:COMPANION_HTTP_API_HOST = "127.0.0.1"          # 可选，默认 127.0.0.1
$env:COMPANION_HTTP_CORS_ORIGIN = "http://localhost:5173"  # 可选，CORS 允许来源
./scripts/run_xiaozhi.ps1
```

- 凭据文件路径优先读取小智 LLM provider 配置中的 `access_file`，未配置时回退到 `data/device-access.json`。
- 未设置 `COMPANION_HTTP_API_PORT`（或为空）时，小智网关保持纯 WebSocket 模式，不额外监听 HTTP Control API 端口。
- 注意：同一 SQLite 数据库在同一时刻仍只允许一个持有 `WriterLease` 的活动 `CompanionCore` 进程；独立 `run.ps1 api` 与小智网关不可同时打开同一数据库文件。

## 3. HTTP REST 接口清单

### 3.1 健康检查
- `GET /api/v1/health`
- 响应 `200`：`{"status": "ok", "mode": "development", "version": "0.2.0"}`

### 3.2 会话生命周期（创建 / 发送轮次 / 结束）与状态 Trace 读取
- `POST /api/v1/sessions`
  - 请求体（可选，严格校验禁止多余字段）：
    ```json
    {"session_id": "可选自定义会话ID", "wake": true}
    ```
    - `session_id`：`string | null`（省略或为 `null` 时由服务端生成 32 位 hex UUID）。若该 `session_id` 已存在于内存活跃会话或数据库 `sessions` 表（含其他用户或已结束历史会话），返回 `409 Conflict`：`{"error": "SESSION_CONFLICT"}`。
    - `wake`：`bool`（默认 `true`）；为 `true` 时绑定 `RecordingOutputPort` 后立即执行一次 `kind="wake"` 开场轮次并收集输出事件。
  - 状态码：`201 Created`（成功） / `400`（`INVALID_REQUEST`） / `401`（`AUTH_FAILED`） / `409`（`SESSION_CONFLICT`）。
  - 响应 `201`：
    ```json
    {
      "session": {"session_id": "...", "user_key": "...", "lifecycle": "active", "stage": "opening", "generation": 0, "affect_trajectory": "initial"},
      "latest_policy": {"turn_id": 1, "objective": "attuned_listen", "emotions": [], "subtext_cues": [], "affect_trajectory": "initial", "active_boundaries": [], "allowed_action_ids": [], "micro_brief": null},
      "outputs": [{"output_id": "...", "turn_id": 1, "generation": 0, "purpose": "opening", "text": "..."}]
    }
    ```
- `POST /api/v1/sessions/{session_id}/turns`
  - 请求体（严格校验禁止多余字段）：
    ```json
    {"text": "用户输入文本", "input_id": "可选幂等ID", "emotion": null, "events": []}
    ```
    - `text`：必填非空字符串；`input_id` 可选（默认服务端生成 UUID）；`emotion` 为可选原始声学情绪标签（如 `"SAD"` / `"ANGRY"`）；`events` 为可选事件列表（如 `["Cry"]`）。
  - 行为：校验 `session_id` 在 `core.sessions` 中处于 `active` 且归属当前认证用户（否则返回 `404` `{"error": "SESSION_NOT_FOUND"}`），依次执行 `core.on_input`、`respond` 与 `dispatch`，收集本轮生成的全部 `OutputEvent`。
    - **情境化策略/练习邀约与单步自然口语同意**：当状态机发出 `action_offer` / `exercise_offer`（或 `offer_expired`）指令时，`TurnPipeline` 通过 `Talker` 结合 `offer_intent` 流式生成贴合当前语境的轻声邀请（失败或触发回退时使用本地化静态邀请模板）。在 `permission` 阶段，统一双语 NLU（`core/nlu.py` `matches_transition("agree", ...)`）支持中英文自然口语同意（如 `"Yeah, tell me what to try"`、`"Okay let's do that"`、`"好啊那具体怎么做"`、`"可以，帮我拆一下"`）单步直达 `Stage.action` 或 `mode="exercise"`（无中间 `clarify_offer` 二次追问），同时拦截双重否定与委婉拒绝（如 `"not that I don't want to, I'm just tired"`、`"倒不是不想试，只是太累了"`）。
  - 状态码：`200 OK` / `400`（`INVALID_REQUEST`） / `401`（`AUTH_FAILED`） / `404`（`SESSION_NOT_FOUND`） / `409`（`CONFLICT`） / `503`（`CONFLICT`，`persistence`/`closing` 相关 `RuntimeError`）。
  - 响应 `200`：
    ```json
    {
      "turn_id": 2,
      "outputs": [{"output_id": "...", "turn_id": 2, "generation": 0, "purpose": "reply", "text": "..."}],
      "session": {"session_id": "...", "stage": "explore", "generation": 0, "affect_trajectory": "initial"},
      "latest_policy": {"turn_id": 2, "objective": "attuned_listen", "emotions": [...], "subtext_cues": [...], "affect_trajectory": "initial", "active_boundaries": [...], "micro_brief": {...}}
    }
    ```
- `POST /api/v1/sessions/{session_id}/end`
  - 请求体（可选，严格校验禁止多余字段）：
    ```json
    {"reason": "user_exit"}
    ```
    - `reason` 允许值：`"user_exit"` | `"disconnect"` | `"idle_timeout"`（默认 `"user_exit"`）。
  - 行为：校验 `session_id` 归属于当前认证用户（内存活跃会话或数据库 `sessions` 表，否则返回 `404` `{"error": "SESSION_NOT_FOUND"}`），调用 `core.on_session_end(session_id, reason)` 触发收尾与异步记忆归并。
  - 状态码：`200 OK` / `400`（`INVALID_REQUEST`） / `401`（`AUTH_FAILED`） / `404`（`SESSION_NOT_FOUND`） / `409`（`CONFLICT`） / `503`（`CONFLICT`，`persistence`/`closing` 相关 `RuntimeError`）。
  - 响应 `200`：`{"ended": true, "session_id": "..."}`。
- `GET /api/v1/sessions/current`
  - 返回当前已认证用户的活跃会话与最近一轮 `TurnPolicyFrame`（含 `emotions` 5 维结构化情绪解析、`subtext_cues`、`affect_trajectory`、`active_boundaries`、`allowed_action_ids`、`micro_brief`）；若无活跃会话则返回 `{"session": null, "latest_policy": null}`。
- `GET /api/v1/sessions/{session_id}`
  - 返回指定会话状态、`latest_policy` 及最近 30 条 `turns` 明细（不存在或跨用户返回 `404` `{"error": "SESSION_NOT_FOUND"}`）。
- `GET /api/v1/sessions/{session_id}/trace`
  - 返回当前认证用户自有会话的完整逐轮审计 Trace（由 `core/trace.py` `export_session_trace` 组装；非当前用户或不存在时返回 `404` `{"error": "SESSION_NOT_FOUND"}`）：
    - `session`：会话状态快照（含 `affect_trajectory`；已结束会话包含 `ended_at`、`end_reason`、`final_turn_id`、`summary`）
    - `preferences`：该用户当前的持久化陪伴偏好（`listen_only_default`、`max_questions_per_turn`）
    - `turns`：按 `turn_id` 升序排列的逐轮记录，每条包含：
      - 基础与状态：`turn_id`、`role`、`input_kind`、`text`、`signals`、`stage`、`mode`、`card`、`risk_level`、`created_at`
      - 情绪与边界：`emotions`（5 维 `EmotionRecord`）、`subtext_cues`（`ironic_minimization` / `rest_guilt` / `burden_withdrawal` / `mixed_affect`）、`affect_trajectory`（`initial` / `escalating` / `stuck` / `relieving`）、`active_boundaries`、`policy_frame`（含 `subtext_cues`、`affect_trajectory`、`micro_brief`）
      - 多 Agent 协同明细 `deliberation`：`jobs`、`plans`、`strategy_selection`、`critic_reviews`、`analyst_assessment`（`analysis` 角色最新已完成结果）、`user_advocate`（`brief` 角色最新已完成结果，含 `unspoken_need`、`anti_annoyance_cues`、`concerns`）、`micro_brief`（来自当轮已发布计划或 `policy_frame` 的 `ConversationalMicroBrief`）
      - 执行与事件：`outputs` 与 `events`。

### 3.3 Tap-to-Stop 物理/UI 中断与退出引导
- `POST /api/v1/sessions/{session_id}/interrupt`
- 请求体（可选，默认 `touch_tap`）：
  ```json
  {"reason": "touch_tap"}
  ```
  `reason` 允许值：`"touch_tap"` | `"user_stop"` | `"device_abort"`。
- 行为：立即递增 `generation` 与 `policy_revision`，取消在途输出与后台认知任务；若处于 `permission`、`action` 或 `exercise` 引导中，立即退出引导并回到 `explore`（`touch_tap` / `user_stop` 同时清零短练习续接进度）。
- 响应 `200`：更新后的 `{session, latest_policy}`。

### 3.4 长期记忆主动控制（查看 / 编辑 / 屏蔽 / 单条删除 / 全量删除）
- `GET /api/v1/memories`（可选 `?include_inactive=true`）
  - 返回 `{"user_key": "...", "items": [...]}`。每条 `item` 包含 `memory_id`、`kind`（`fact_preference` / `episodic_event` / `interaction_boundary` / `support_experience`）、`key`、`value`、`scope`、`status`（`active` / `superseded` / `invalidated` / `expired` / `blocked`）、`version`、`supersedes_id`、`source_refs`（含原话引用）、`recorded_at`。
- `PATCH /api/v1/memories/{memory_id}`
  - 请求体：`{"value": "新内容", "key": "可选", "scope": "可选", "mention_policy": "可选"}`
  - 行为：保留审计版本链（旧记录置 `superseded`，生成 `version + 1` 新记录并设置 `supersedes_id`），递增 `memory_revision` 并使旧规划失效。
  - 响应 `200`：`{"item": <新版本 MemoryItem>}`。
- `POST /api/v1/memories/{memory_id}/block`
  - 请求体（可选）：`{"reason": "不想再被提起"}`
  - 行为：将该记忆置为 `blocked`，写入 `memory_corrections` 屏障，并创建持久化 `interaction_boundary(boundary_rule="no_memory_mention")` 阻止后续主动提及。若该记忆不存在或属于其他用户，返回 `404 Not Found`：`{"error": "MEMORY_NOT_FOUND"}`。
  - 响应 `200`：`{"item": <已屏蔽 MemoryItem>, "boundary": <生成的边界条目或 null>}`。
- `DELETE /api/v1/memories/{memory_id}`
  - 行为：将该记忆置为 `invalidated` 并写入 `memory_corrections` 屏障（阻止后台旧任务回写），递增 `memory_revision`。
  - 响应 `200`：`{"item": <已失效 MemoryItem>}`。
- `POST /api/v1/memories/purge`
  - 请求体（必须显式二次确认）：`{"confirm": "DELETE_ALL"}`
  - 行为：调用 `CompanionCore.purge_user(user_key)`，先取消该用户在途后台任务并等待落盘，再事务删除其全部会话、记忆、事件与画像数据。
  - 响应 `200`：`{"purged": true, "user_key": "..."}`。

### 3.5 跨会话陪伴偏好（默认仅倾听 / 每轮提问上限）
- `GET /api/v1/preferences`
  - 返回当前认证用户的持久化陪伴偏好（在首轮对话前即可读取，存储于 `profile` 表 `field="companionship_preferences"`，随 `purge` 一并删除）：
    ```json
    {"user_key": "...", "preferences": {"listen_only_default": false, "max_questions_per_turn": null}}
    ```
- `PATCH /api/v1/preferences`
  - 请求体（Pydantic 严格校验，至少提供一项，禁止多余字段）：
    ```json
    {"listen_only_default": true, "max_questions_per_turn": 0}
    ```
    - `listen_only_default`：`bool`（不得为 `null`）；为 `true` 时阻止未请求的主动策略/练习邀约（`Q2`），仍响应用户显式求助（`ask` / `exercise_ask`）。
    - `max_questions_per_turn`：`null | 0 | 1`；默认 `null` 时由 `compute_question_budget` 允许每轮最多 1 个自然提问（已移除跨轮问号锁），并在 `quiet`、`low_energy_companionship`、`no_topic_probe`、显式停问信号或倦怠休息轮自动压为 `0`；设为 `0` 时强制每轮 `question_budget = 0` 并由 `OutputRail` 拦截带问号输出。传 `null` 可恢复默认。
  - 变更时立即失效当前活跃规划、递增 `policy_revision` 并取消在途认知任务；响应 `200`：`{"user_key": "...", "preferences": {...}}`。

### 3.6 风险事件与外部告警状态
- `GET /api/v1/risk-events`
  - 返回当前用户的风险事件列表（含 `level`、`category`、`source`、`notification_status`、`handled`、`handled_at`）。
- `POST /api/v1/risk-events/{event_id}/ack`
  - 标记指定风险事件为已处理（`handled=1`），返回更新后的事件对象。

## 4. 危机外部告警 Webhook 负载契约

当 `settings.yaml` 配置了 `alert_webhook` 时，后端会在检出 `watch` / `high` 风险后由独立后台线程池发送 HTTP `POST`（最多 2 次有界尝试，单次超时 3s），并将投递结果回写至 `risk_events.notification_status`（`sent` / `failed`）：

```json
{
  "event_id": 12,
  "session_id": "...",
  "user_key": "...",
  "level": "high",
  "category": "suicide",
  "source": "lexicon",
  "reason": "...",
  "created_at": "2026-11-21T15:00:00+00:00"
}
```

## 5. ESP32-S3 开发板触控中断 WebSocket 契约

在已认证的小智 WebSocket 链路（`ws://<host>:8000/xiaozhi/v1/`）上，开发板在检测到轻拍/触控停止时可发送以下任一 JSON 帧：

```json
{"type": "touch", "action": "tap"}
```
或
```json
{"type": "abort", "reason": "touch_tap"}
```

服务端将立即清空下行音频队列、下发 `{"type":"tts","state":"stop","session_id":"..."}`，并同步退出当前策略卡/练习引导回到倾听状态。
