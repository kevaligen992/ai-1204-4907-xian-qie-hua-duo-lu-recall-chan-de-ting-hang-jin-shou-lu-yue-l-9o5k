# 架构与核心设计 · flower_cold_recall · 鲜切花多路召回与产地停航禁售履约联动

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）
- **核心机制**：实现鲜切花多路时点召回（BM25 / 花期语义 / 复购协同）、单调缩放不变的经验分位数与 RRF 秩融合、极值平移 LogSumExp/Softmax、冷链航空停航显式优先级与半开时段裁决、SQLite WAL 瓶插衰败禁售版本重叠拦截、指纹联动缓存失效、IPS 位置纠偏重排以及精确守恒折损台账。
- **业务场景**：生鲜花卉供应链检索与推荐工程师在昆明/玉溪/大理/广州多产地冷链场景下，联调多路召回、停航禁售联动更新与异常退化守恒核验。

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| `花材多路时点召回` | 按查询时点过滤未来批次与未来复购并执行三路召回 | `src/flower_cold_recall/floral_query_matcher/channel_retriever.py` `src/flower_cold_recall/floral_query_matcher/contracts.py` `src/flower_cold_recall/floral_query_matcher/service.py` | `tests/test_floral_query_matcher.py` |
| `异构分数校准与秩融合` | 执行分位数校准、RRF 秩融合与稳定 LogSumExp 后验计算 | `src/flower_cold_recall/hybrid_flower_fusion/rank_calibrator.py` `src/flower_cold_recall/hybrid_flower_fusion/contracts.py` `src/flower_cold_recall/hybrid_flower_fusion/service.py` | `tests/test_hybrid_flower_fusion.py` |
| `冷链航线停航仲裁门控` | 持久化冷链停航延误规则并按显式优先级与半开时段裁决 | `src/flower_cold_recall/flight_route_gate/route_arbiter.py` `src/flower_cold_recall/flight_route_gate/contracts.py` `src/flower_cold_recall/flight_route_gate/service.py` | `tests/test_flight_route_gate.py` |
| `瓶插衰败禁售版本表` | 在 SQLite WAL 发布禁售批次、拦截重叠窗并轮换指纹 | `src/flower_cold_recall/vase_life_embargo/embargo_registry.py` `src/flower_cold_recall/vase_life_embargo/contracts.py` `src/flower_cold_recall/vase_life_embargo/service.py` | `tests/test_vase_life_embargo.py` |
| `装箱运力配额与退化度量` | 校验冷藏箱数/货重配额并计算零可履约安全评估指标 | `src/flower_cold_recall/packing_quota_filter/quota_evaluator.py` `src/flower_cold_recall/packing_quota_filter/contracts.py` `src/flower_cold_recall/packing_quota_filter/service.py` | `tests/test_packing_quota_filter.py` |
| `可履约融合重排与缓存联动` | 结合停航/禁售/配额执行 IPS 位置纠偏重排与指纹缓存失效 | `src/flower_cold_recall/bouquet_recall_ranker/fulfillment_ranker.py` `src/flower_cold_recall/bouquet_recall_ranker/contracts.py` `src/flower_cold_recall/bouquet_recall_ranker/service.py` | `tests/test_bouquet_recall_ranker.py` |
| `召回折损归因与守恒台账` | 落盘逐批次折损原因、校验召回守恒并原子导出 JSON | `src/flower_cold_recall/floral_drop_ledger/conservation_store.py` `src/flower_cold_recall/floral_drop_ledger/contracts.py` `src/flower_cold_recall/floral_drop_ledger/service.py` | `tests/test_floral_drop_ledger.py` |
| `早市查花版本与晚到补录仲裁` | 以不可变版本冻结查花花单与门控事实，裁定晚到补录为旧单修订或新一期结果，并保证同版重跑幂等 | `src/flower_cold_recall/morning_market_sourcing/version_store.py` `src/flower_cold_recall/morning_market_sourcing/contracts.py` `src/flower_cold_recall/morning_market_sourcing/service.py` | `tests/test_morning_market_sourcing.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | 同一航线时段同时命中停航令、除冰延误与包机规则：显式按 `(priority DESC, severity DESC, rule_id ASC)` 排序裁决并输出冲突报告 | `src/flower_cold_recall/flight_route_gate/route_arbiter.py:64` | `tests/test_flight_route_gate.py::TestFlightRouteGate::test_multi_rule_priority_order_invariance_and_conflict_report` |
| INV-02 | 早班停航 `[06:00, 12:00)` 与午班限箱 `[12:00, 18:00)` 相邻切换：统一归一 UTC 纪元秒后严格执行半开区间 `start <= ts < end` 归属 | `src/flower_cold_recall/flight_route_gate/route_arbiter.py:51` | `tests/test_flight_route_gate.py::TestFlightRouteGate::test_half_open_window_boundary_exact_partition` |
| INV-03 | 对同一鲜花批次提交生效时间窗重叠的新禁售版本草稿：发布前校验 `[effective_from, effective_to)` 交集，检出重叠即拒绝激活并落冲突表 | `src/flower_cold_recall/vase_life_embargo/embargo_registry.py:110` | `tests/test_vase_life_embargo.py::TestVaseLifeEmbargo::test_overlapping_embargo_version_window_detected_and_blocked` |
| INV-04 | 多路融合后验或极端对数几率达 `±500`：减去局部最大值再做指数归约的 `stable_logsumexp` 与 `stable_softmax`，对齐高精度参考基线 | `src/flower_cold_recall/hybrid_flower_fusion/rank_calibrator.py:18` | `tests/test_hybrid_flower_fusion.py::TestHybridFlowerFusion::test_extreme_logits_logsumexp_softmax_stability` |
| INV-05 | 语料或历史复购表中混入 `harvest_ts >= query_ts` 或未来订单：严格按 `record_ts < query_ts` 裁剪候选批次与订单并在历史窗口内拟合统计量 | `src/flower_cold_recall/floral_query_matcher/channel_retriever.py:44` | `tests/test_floral_query_matcher.py::TestFloralQueryMatcher::test_future_harvest_and_order_leakage_isolation` |
| INV-06 | 恶劣天气停航或超大订单导致可履约候选归零或相关集为空：显式区分 `ZERO_DELIVERABLE`、`EMPTY_GROUND_TRUTH`、`EMPTY_RECALL_POOL` 状态码与零安全指标 | `src/flower_cold_recall/packing_quota_filter/quota_evaluator.py:167` | `tests/test_packing_quota_filter.py::TestPackingQuotaFilter::test_zero_deliverable_and_empty_ground_truth_safe_metrics` |
| INV-07 | BM25、余弦与复购量纲差异大，且尾部优质花材历史曝光偏低：采用中位秩分位数校准 + RRF 秩融合（单路放大 1000 倍排序不变）叠加 IPS 逆倾向位置纠偏 | `src/flower_cold_recall/hybrid_flower_fusion/rank_calibrator.py:92` | `tests/test_hybrid_flower_fusion.py::TestHybridFlowerFusion::test_channel_constant_scaling_invariance_rrf_and_quantile` |
| INV-08 | 上游禁售表、停航规则或融合超参更新后复用陈旧召回缓存：组合代码版本+查询+策略+禁售指纹+航线指纹+配额摘要作缓存键，变更即失效重算并校验阶段 DAG 无环 | `src/flower_cold_recall/bouquet_recall_ranker/fulfillment_ranker.py:80` | `tests/test_bouquet_recall_ranker.py::TestBouquetRecallRanker::test_cache_invalidation_on_embargo_and_route_fingerprint_change` |
| INV-09 | 晚到补录（`ingested_ts` 晚于原查花发出）若事件时间仍属原查花历史窗口且旧单 `OPEN`：旧版本冻结为 `SUPERSEDED` 并产出 `revision_seq+1` 的修订版（带父版本血缘与补录清单），历史花单与排序永不被悄悄改写 | `src/flower_cold_recall/morning_market_sourcing/service.py` | `tests/test_morning_market_sourcing.py::TestMorningMarketSourcing::test_late_historical_backfills_revise_old_order_and_freeze_prior_version` |
| INV-10 | 晚到补录事件时间不早于原查花时点（未来期），或原单已 `FINALIZED`：裁定为新一期结果，旧版本保持冻结，复购分仅由后续新查花消费，避免历史分永久失真 | `src/flower_cold_recall/morning_market_sourcing/service.py` | `tests/test_morning_market_sourcing.py::TestMorningMarketSourcing::test_late_future_period_backfill_is_new_period_and_keeps_history_frozen` |
| INV-11 | 同一查花版本事实摘要（召回事实+禁售/航线/配额/策略门控指纹）未变即原样返回 `UNCHANGED`；确定性 `run_id`（`SRUN-<lineage>-R<seq>`）使台账按 `run_id` upsert，重跑不新增重复花单或台账记录 | `src/flower_cold_recall/morning_market_sourcing/service.py` | `tests/test_morning_market_sourcing.py::TestMorningMarketSourcing::test_identical_rerun_is_unchanged_and_adds_no_duplicate_ledger` |
| INV-12 | 补录进入结果后，召回事实摘要、禁售航线门控指纹、候选排序与折损归因绑定同一版本（`recall_fact_digest`/`gate_fact_digest`/版本内 `ranked_snapshot` 指纹一致），版本行不可变、仅生命周期状态可迁移 | `src/flower_cold_recall/morning_market_sourcing/version_store.py` | `tests/test_morning_market_sourcing.py::TestMorningMarketSourcing::test_embargo_gate_change_revises_with_one_consistent_fact_version` |
