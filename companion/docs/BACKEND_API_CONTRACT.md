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
- 服务端仅依据 `device-access.json` 解析出唯一 `user_key`，客户端无法通过 query 或 body 越权访问其他用户资源（跨用户访问返回 `404`）。

## 2. 启动方式

```powershell
# 启动 HTTP Control API（默认监听 127.0.0.1:8080，支持 --cors-origin 配置前端域名）
./scripts/run.ps1 api --db data/development.db --access-file data/device-access.json --port 8080
```

注意：同一 SQLite 数据库在同一时刻只允许一个持有 `WriterLease` 的活动 `CompanionCore` 进程。

## 3. HTTP REST 接口清单

### 3.1 健康检查
- `GET /api/v1/health`
- 响应 `200`：`{"status": "ok", "mode": "development", "version": "0.2.0"}`

### 3.2 会话状态、5 维情绪与逐轮审计 Trace 读取
- `GET /api/v1/sessions/current`
  - 返回当前已认证用户的活跃会话与最近一轮 `TurnPolicyFrame`（含 `emotions` 5 维结构化情绪解析、`active_boundaries`、`allowed_action_ids`）；若无活跃会话则返回 `{"session": null, "latest_policy": null}`。
- `GET /api/v1/sessions/{session_id}`
  - 返回指定会话状态、`latest_policy` 及最近 30 条 `turns` 明细。
- `GET /api/v1/sessions/{session_id}/trace`
  - 返回当前认证用户自有会话的完整逐轮审计 Trace（非当前用户或不存在时返回 `404`）：
    - `session`：会话状态快照（已结束会话包含 `ended_at`、`end_reason`、`final_turn_id`、`summary`）
    - `preferences`：该用户当前的持久化陪伴偏好（`listen_only_default`、`max_questions_per_turn`）
    - `turns`：按 `turn_id` 升序排列的逐轮记录，每条包含 `turn_id`、`role`、`input_kind`、`text`、`stage`、`mode`、`card`、`risk_level`、`emotions`、`active_boundaries`、`policy_frame`、`deliberation`（`jobs`、`plans`、`strategy_selection`、`critic_reviews`）、`outputs` 与 `events`。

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
  - 行为：将该记忆置为 `blocked`，写入 `memory_corrections` 屏障，并创建持久化 `interaction_boundary(boundary_rule="no_memory_mention")` 阻止后续主动提及。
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
    - `max_questions_per_turn`：`null | 0 | 1`；为 `0` 时强制 `question_budget = 0` 并由 `OutputRail` 拦截带问号输出。传 `null` 可恢复默认。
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
