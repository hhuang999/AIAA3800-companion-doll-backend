# 历史设计与过程归档

本目录归档已完成阶段的历史设计与迭代过程文档（保留当时日期、基线与实测口径）：

## 早期架构与基线验收

- [BACKEND_DESIGN_V1_1.md](BACKEND_DESIGN_V1_1.md)：最初的 v1.1 后端设计（原位于仓库根目录）。
- [VALIDATION_V2_20261103.md](VALIDATION_V2_20261103.md)：2026-11-03 v2 原始开发基线与早期 v1 验证记录。
- [V2_IMPLEMENTATION_STATUS.md](V2_IMPLEMENTATION_STATUS.md)：v2 M0–M6 与 V2-01～V2-24 历史验收映射表。
- [ONLINE_VALIDATION_20261109.md](ONLINE_VALIDATION_20261109.md)：2026-11-09 真实模型、120 条风险样本与 10 次动态语音回归记录。

## 研究驱动升级过程稿（`autonomous-upgrade/`）

- [TASK.md](autonomous-upgrade/TASK.md)、[START.md](autonomous-upgrade/START.md)、[CONTEXT.md](autonomous-upgrade/CONTEXT.md)：已完成的研究驱动升级任务规格与交接上下文。
- [STRATEGY_DESIGN.md](autonomous-upgrade/STRATEGY_DESIGN.md)、[DEMO.md](autonomous-upgrade/DEMO.md)：course-1.0 策略设计草稿与演示脚本。
- [IMPLEMENTATION_STATUS.md](autonomous-upgrade/IMPLEMENTATION_STATUS.md)、[QUALITY_REVIEW.md](autonomous-upgrade/QUALITY_REVIEW.md)、[VALIDATION_SUMMARY.json](autonomous-upgrade/VALIDATION_SUMMARY.json)：2026-11-04 至 2026-11-09 阶段状态、逐段质量审读与汇总 JSON。

> 注：策略卡 `cards/*.yaml` 直接引用的原始研究材料保留在原路径 [研究链-v3.md](../autonomous-upgrade/research/研究链-v3.md) 与 [EVIDENCE_REVIEW.md](../autonomous-upgrade/research/EVIDENCE_REVIEW.md)。

当前开发从 [工程入口](../../../ENGINEERING.md)、[v2 架构](../ARCHITECTURE_V2.md)、[后端接口契约](../BACKEND_API_CONTRACT.md) 和 [工程 review](../ENGINEERING_REVIEW.md) 开始。持久化迁移及仍在使用的接口约定以当前代码和运行手册为准。
