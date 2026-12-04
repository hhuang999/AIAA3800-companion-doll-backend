# Companion 后端接手说明

## 当前项目

这是 Python 3.10 后端，服务于情感陪伴玩偶课程原型。当前主路径为 v2 Cognition，内容包包含 9 张支持策略卡、3 段短练习、固定危机支持文本与 19 篇学术文献依据（`companion/companion/config/content_manifest.yaml`）。公开网站为 `docs/` 下的旗舰交互展示与在线研究/系统设计说明书，不提供在线聊天 API。

接手先读 [工程入口](ENGINEERING.md)、[本轮 review 与验证](companion/docs/ENGINEERING_REVIEW.md)、[双语系统规格与实测素材包](companion/docs/reference-pack/README.md)，按任务查阅 [架构规格](companion/docs/ARCHITECTURE_V2.md)、[运行手册](companion/docs/V2_OPERATIONS.md) 和 [小智交接](companion/docs/XIAOZHI_HANDOFF.md)。根 README 与公开网站聚焦产品背景、交互功能与多 Agent 架构；完整技术参数与实测基准归口于 `companion/docs/reference-pack/` 与 `companion/docs/evidence/`。

`companion/docs/history/` 归档了已完成的早期设计与过程稿（含 `history/autonomous-upgrade/` 下的 TASK、START、CONTEXT、IMPLEMENTATION_STATUS 及 `history/VALIDATION_V2_20261103.md`、`history/ONLINE_VALIDATION_20261109.md`、`history/V2_IMPLEMENTATION_STATUS.md`）；策略卡引用的原始研究材料保留在 `companion/docs/autonomous-upgrade/research/`。

## 目录与职责

- `companion/companion/core/`：`CompanionCore` 门面（`api.py`）、回合流水线（`turn_pipeline.py`）、风险协调（`risk_coordinator.py`）、用户主权服务（`sovereignty.py`）、Trace 导出（`trace.py`）、双语 NLU（`nlu.py`）、5 维情绪与潜台词/轨迹（`emotion.py`）、状态机（`state_machine.py`）、实时表达与 4 条严重红线护栏（`talker.py` / `output_rail.py`）。
- `companion/companion/cognition/`：任务编排与调度（`orchestrator.py`、`scheduler.py`、`workflows.py`）、4 角色有界协作与 `SurgicalPatch`（`agents.py`、`models.py`）、边界策略投影（`policy.py`）、原生方案校验与四重 CAS 发布（`publisher.py`）、显式交互控制（`interaction.py`）。
- `companion/companion/content/`、`config/`：策略过滤、内容准入、固定音频和配置。
- `companion/companion/memory/`、`store/`：有来源和范围的记忆、SQLite 事务及迁移。
- `companion/companion/adapters/`：CLI、离线剧本及小智语音适配器。
- `companion/tests/`：离线行为回归和显式标记的在线测试。
- `scripts/`、`xiaozhi_patch/`：运行、检查、打包及固定上游接入。
- `data/`、`artifacts/`、`vendor/`：本机运行数据、检查产物和上游环境，均不提交。

## 已验证命令

在仓库根目录用 PowerShell 执行：

```powershell
./scripts/setup.ps1
./scripts/run.ps1 fake --db data/development.db
./scripts/run.ps1 api --db data/development.db --access-file data/device-access.json --port 8080
./scripts/run.ps1 test
./scripts/run.ps1 dashboard --db data/development.db
```

CLI 控制台支持 `/policy`、`/memory`、`/jobs`、`/state`、`/preferences`、`/tap`、`/wait`、`/cry`、`/emotion`、`/end`、`/quit`；HTTP Control API 暴露 `POST /api/v1/sessions`、`POST /api/v1/sessions/{session_id}/turns`、`POST /api/v1/sessions/{session_id}/end`、`GET /api/v1/sessions/{session_id}/trace`、`POST /api/v1/sessions/{session_id}/interrupt`、`/preferences`、`/memories/*` 与 `/risk-events/*`（契约见 `companion/docs/BACKEND_API_CONTRACT.md`）。

优先使用 `.venv/Scripts/python.exe`；依赖由 `companion/pyproject.toml` 与 `companion/requirements.lock` 管理。锁文件基于 Windows / Python 3.10。运行库在 `.python/`，小智有独立 `vendor/xiaozhi-venv`，无需切换全局 Conda 环境。

`scripts/check.py` 统一执行 Ruff、格式检查和离线 pytest。默认排除 `online`、`hardware`；在线验收会使用外部模型额度。打包与隔离 wheel 检查见 V2_OPERATIONS。

## 需要保持的工程约定

- Core 是会话状态和行动执行的权威；模型产物经 schema、来源、许可和最终版本检查后采用。Catalog 与 Core 共同执行 4 项语境硬排除：`exhaustion`（未主动求助时冻结任务提案）、`bedtime`（屏蔽日间任务卡）、`unsafe_relationship`（仅保留自愿 `safe_support`）与 `body_focus_distress`（排除 `breathing_60s`/`bedtime` 并替换为睁眼 `grounding`）。
- 危机检测、实时表达与后台协作使用独立资源；取消以 generation 和实际任务占用为依据。报告与基准口径中的计时边界保持一致：文本输出 `1.06 s`（Core 请求至 Lane 1 过滤后首句文本）、环回语音首包 `2.66 s`（WebSocket 提交至首包 Opus）、危机首包 `187 ms`（WebSocket 提交至危机首包 Opus）、中止控制 `16.0 ms`（abort 往返停止）与轻触让权 `4.6 ms`（扬声器衰减前的进程内 Core 分发）。
- 同一数据库只允许一个活动 Core；离线清除、结束任务重试与迁移遵循 writer lease。通过 `COMPANION_HTTP_API_PORT`（及可选 `COMPANION_HTTP_API_HOST` / `COMPANION_HTTP_CORS_ORIGIN`）在小智网关内同进程共宿 HTTP Control API 时，两者共享同一 `CompanionCore` 与唯一 `WriterLease`。看板独立只读连接，唯一写操作是风险处理标记。
- 数据库 schema 当前为 v2；保留 v1→v2 事务迁移及一致备份。持久化契约与迁移不是可随意删除的旧代码。
- 记忆不再使用长期关键词门槛。End/Memory 候选经完整事实句的来源蕴含核对，复用 `critic_model`，共享原两次调用/20秒预算；会话摘要由 `summary_evidence` 的用户原文生成；8 组双语概念簇（`parent_family`、`exam_grade`、`peer_school`、`future_track`、`sleep_burnout`、`appearance_self`、`time_plan`、`identity_name`）用于局部边界隔离与检索召回。实现和状态见 `companion/docs/GROUNDED_MEMORY.md`。
- 内容或角色提示词变化会影响准入摘要；按 CONTENT 更新对应证据，音频按实测资源单独绑定。
- 小智上游固定于 `92337881a7b6553614b47e137a774d02bf40512f`。provider 源码维护在 `xiaozhi_patch/files/`，补丁检查和应用由 `xiaozhi_patch/apply.py` 完成。
- API key、设备凭据、数据库和实际音频保存在忽略路径；可提交的验证汇总只使用合成数据。

网站内容导出读取指定 Git 提交，命令为 `scripts/build_project_site.py --revision HEAD`；源码修改先提交再导出。公开架构图固定到各自的实现提交，按 `docs/README.md` 重建。当前任务无需重新开展既有研究或重做视觉设计。
