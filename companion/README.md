# companion-backend

Python 3.10 情感陪伴玩偶后端。包含独立 CLI、实时 Talker、后台有界多角色协作、确定性许可状态、风险接管、练习计划、四类有来源和范围的 SQLite 关系记忆和 Streamlit 看板。

当前维护与验证见 [工程 review](docs/ENGINEERING_REVIEW.md)。完整仓库的接手入口为根 [AGENTS.md](../AGENTS.md) 与 [ENGINEERING.md](../ENGINEERING.md)；早期设计、基线验收与 `autonomous-upgrade` 迭代过程稿已归档于 [docs/history/](docs/history/README.md)。

```sh
python -m pip install -e '.[test]'
companion --fake
companion --env-file /path/to/.env
companion-dashboard --db data/companion.db
pytest
```

默认 development 启用 9 张分级支持策略卡、3 段 `< 90s` 可中止短练习与固定危机支持文本（关联 19 篇学术文献依据），并强制执行 4 项语境硬排除（`exhaustion` 冻结未请求任务、`bedtime` 屏蔽日间卡、`unsafe_relationship` 仅保留自愿 `safe_support`、`body_focus_distress` 排除呼吸/睡前练习并替换为睁眼 `grounding`）。仅用于合成案例或成年成员课程原型验证；demo 准入另核验来源、逐项回放、摘要与音频。当前系统规格与实测汇总见 [`docs/reference-pack/README.md`](docs/reference-pack/README.md)；内容准入与早期记录见 `docs/CONTENT.md`、`docs/VALIDATION.md`。完整项目的 Windows 安装 / 运行脚本及小智补丁位于此包上层的项目仓库。

## v2 默认路径

核心门面 `CompanionCore`（`core/api.py`）协调 `TurnPipeline`、`RiskCoordinator`、`SovereigntyService`、`export_session_trace`、统一双语 `core/nlu.py`、5 维情绪与潜台词/轨迹（`core/emotion.py`）、`StateMachine` 与精简 4 条严重红线护栏的 `Talker`/`OutputRail`。

后台认知（`cognition/`）执行四角色有限制衡协作，并按 `detect_language` 原生选择 `zh`/`en` 提示词：
- **Affect & Subtext Analyst**（`analysis.j2` → `SituationAssessment`，含 `subtext`、`subtext_cues`、`emotion_trajectory`）解释有限证据；
- **Blind User-Advocate**（`brief.j2` → `ReviewBrief`，盲审原话、规则与边界，输出 `unspoken_need` 与 `anti_annoyance_cues`）在 `deliberation` 期间与 Analyst 并行；
- **Adaptive Strategy Planner**（`planner.j2` → `PlanCandidate`，输出 `ConversationalMicroBrief` 及 L1 共情姿态 / L2 策略候选）；
- **Pragmatic & Boundary Critic**（`critic.j2` → `ReviewResult`，绑定确切候选版本审校，支持通过 `SurgicalPatch` 局部微调免去整轮重规划，必要时最多修订一次并复核；非行动纯倾听/共情且无活跃邀约时走 `fast_path_non_action`）。`Plan-Delta Compatibility Checker`（`delta.j2`）在发布前核对新增轮次。

`routine` 只发布非行动策略。`Core` 冻结含 `subtext_cues`、`affect_trajectory` 与 `micro_brief` 的 `TurnPolicyFrame`，结合控制变化、记忆版本、TTL、Delta 检查与四重版本号 CAS（`cognition/publisher.py` 与 `content/catalog.py` 共享资格校验，原 `core/validator.py` 已移除）决定是否采用。行动邀请由 `Talker` 结合语境自然发出，单步自然口语同意即可进入执行（已移除 `clarify_offer` 与跨轮问号锁）。记忆边界与检索覆盖 8 组双语概念簇（`parent_family`、`exam_grade`、`peer_school`、`future_track`、`sleep_burnout`、`appearance_self`、`time_plan`、`identity_name`）。

CLI 支持 `/policy`、`/memory`、`/jobs`、`/state`、`/preferences`、`/tap` 等交互调试命令；HTTP Control API（[`docs/BACKEND_API_CONTRACT.md`](docs/BACKEND_API_CONTRACT.md)）暴露 `POST /api/v1/sessions`、`POST /api/v1/sessions/{session_id}/turns`、`POST /api/v1/sessions/{session_id}/end`、`GET /api/v1/sessions/{session_id}/trace`、`POST /api/v1/sessions/{session_id}/interrupt`、`/preferences`、`/memories/*` 与 `/risk-events/*`，并可通过 `COMPANION_HTTP_API_PORT`（及可选 `COMPANION_HTTP_API_HOST` / `COMPANION_HTTP_CORS_ORIGIN`）在小智网关内同进程共宿于同一 `WriterLease`。默认配置含各角色模型及调用/token预算。FakeLLM 与 Aihubmix 走同一协议。

关键计时边界以实测口径为准：文本输出 `1.06 s`（Core 请求至 Lane 1 过滤后首句文本）、环回语音首包 `2.66 s`（WebSocket 提交至首包 Opus）、危机首包 `187 ms`（WebSocket 提交至危机首包 Opus）、中止控制 `16.0 ms`（abort 往返停止）与轻触让权 `4.6 ms`（扬声器衰减前的进程内 Core 分发）。

- [中英双语权威系统规格与图表素材包](docs/reference-pack/README.md)
- [运行、迁移、重试、清除与 wheel 验证](docs/V2_OPERATIONS.md)
- [2026-11-21 基准实测汇总（JSON）](docs/evidence/course-2.0-bench.json)
- [小智协议、凭据与联调交接](docs/XIAOZHI_HANDOFF.md)
- [在线互动展示站](https://hhuang999.github.io/AIAA3800-companion-doll-backend/)
- [在线研究与架构说明书](https://hhuang999.github.io/AIAA3800-companion-doll-backend/research-design/)
- [完整安装与运行说明](../ENGINEERING.md)

`python -m companion.tools.migrate --db data/companion.db` 可停服升级。v1→v2 先作 SQLite backup，再事务迁移；未知更高版本拒绝，回退恢复备份到新路径。wheel 包含所有配置、七角色提示词和迁移 SQL。
