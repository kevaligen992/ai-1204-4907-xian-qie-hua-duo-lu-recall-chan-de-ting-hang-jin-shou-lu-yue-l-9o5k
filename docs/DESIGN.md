# 系统设计文档 · 鲜切花多路召回与产地停航禁售履约联动（`flower_cold_recall`）

## 1. 系统定位与架构概览

- 领域：AI/ML - 搜索与推荐
- 核心机制：实现鲜切花多路时点召回（BM25 / 花期语义 / 复购协同）、单调缩放不变的经验分位数与 RRF 秩融合、极值平移 LogSumExp/Softmax、冷链航空停航显式优先级与半开时段裁决、SQLite WAL 瓶插衰败禁售版本重叠拦截、指纹联动缓存失效、IPS 位置纠偏重排以及精确守恒折损台账。
- 使用者与场景：生鲜花卉供应链检索与推荐工程师在昆明/玉溪/大理/广州多产地冷链场景下，联调多路召回、停航禁售联动更新与异常退化守恒核验。
- **业务对象与输出**：对象：花店鲜花寻源查询与冷链干线运力/花期禁售表；结果：校准多路融合候选花单与停航衰败批次拦截记录
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| 花材多路时点召回 | 按查询时点过滤未来批次与未来复购并执行三路召回 | `POST /api/recall/match` | `src/flower_cold_recall/floral_query_matcher/channel_retriever.py` `src/flower_cold_recall/floral_query_matcher/contracts.py` `src/flower_cold_recall/floral_query_matcher/service.py` | `tests/test_floral_query_matcher.py` |
| 异构分数校准与秩融合 | 执行分位数校准、RRF 秩融合与稳定 LogSumExp 后验计算 | `POST /api/fusion/calibrate` | `src/flower_cold_recall/hybrid_flower_fusion/rank_calibrator.py` `src/flower_cold_recall/hybrid_flower_fusion/contracts.py` `src/flower_cold_recall/hybrid_flower_fusion/service.py` | `tests/test_hybrid_flower_fusion.py` |
| 冷链航线停航仲裁门控 | 持久化冷链停航延误规则并按显式优先级与半开时段裁决 | `POST /api/routes/evaluate` | `src/flower_cold_recall/flight_route_gate/route_arbiter.py` `src/flower_cold_recall/flight_route_gate/contracts.py` `src/flower_cold_recall/flight_route_gate/service.py` | `tests/test_flight_route_gate.py` |
| 瓶插衰败禁售版本表 | 在 SQLite WAL 发布禁售批次、拦截重叠窗并轮换指纹 | `POST /api/embargo/publish` | `src/flower_cold_recall/vase_life_embargo/embargo_registry.py` `src/flower_cold_recall/vase_life_embargo/contracts.py` `src/flower_cold_recall/vase_life_embargo/service.py` | `tests/test_vase_life_embargo.py` |
| 装箱运力配额与退化度量 | 校验冷藏箱数/货重配额并计算零可履约安全评估指标 | `POST /api/packing/filter` | `src/flower_cold_recall/packing_quota_filter/quota_evaluator.py` `src/flower_cold_recall/packing_quota_filter/contracts.py` `src/flower_cold_recall/packing_quota_filter/service.py` | `tests/test_packing_quota_filter.py` |
| 可履约融合重排与缓存联动 | 结合停航/禁售/配额执行 IPS 位置纠偏重排与指纹缓存失效 | `POST /api/bouquet/rank` | `src/flower_cold_recall/bouquet_recall_ranker/fulfillment_ranker.py` `src/flower_cold_recall/bouquet_recall_ranker/contracts.py` `src/flower_cold_recall/bouquet_recall_ranker/service.py` | `tests/test_bouquet_recall_ranker.py` |
| 召回折损归因与守恒台账 | 落盘逐批次折损原因、校验召回守恒并原子导出 JSON | `POST /api/ledger/export` | `src/flower_cold_recall/floral_drop_ledger/conservation_store.py` `src/flower_cold_recall/floral_drop_ledger/contracts.py` `src/flower_cold_recall/floral_drop_ledger/service.py` | `tests/test_floral_drop_ledger.py` |
| 早市查花版本与晚到补录仲裁 | 冻结不可变查花版本、裁定补录为旧单修订或新一期结果、同版重跑幂等 | `POST /api/sourcing/run` `/api/sourcing/lineage` `/api/sourcing/finalize` | `src/flower_cold_recall/morning_market_sourcing/version_store.py` `src/flower_cold_recall/morning_market_sourcing/contracts.py` `src/flower_cold_recall/morning_market_sourcing/service.py` | `tests/test_morning_market_sourcing.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 规则优先级冲突仲裁 | 同一航线时段同时命中停航令、除冰延误与包机规则；直觉处理易导致：按输入遍历顺序覆盖，打乱规则顺序导致停航放行反转 | 显式按 `(priority DESC, severity DESC, rule_id ASC)` 排序裁决并输出冲突报告 | `src/flower_cold_recall/flight_route_gate/route_arbiter.py:64` | `tests/test_flight_route_gate.py::TestFlightRouteGate::test_multi_rule_priority_order_invariance_and_conflict_report` |
| 半开时间与数值区间边界 | 早班停航 `[06:00, 12:00)` 与午班限箱 `[12:00, 18:00)` 相邻切换；直觉处理易导致：闭区间判断导致 `12:00:00Z` 同时命中两条规则或重复计数 | 统一归一 UTC 纪元秒后严格执行半开区间 `start <= ts < end` 归属 | `src/flower_cold_recall/flight_route_gate/route_arbiter.py:51` | `tests/test_flight_route_gate.py::TestFlightRouteGate::test_half_open_window_boundary_exact_partition` |
| 版本生效时间窗重叠控制 | 对同一鲜花批次提交生效时间窗重叠的新禁售版本草稿；直觉处理易导致：两条活跃禁售并存，查询结果依赖数据库扫描顺序 | 发布前校验 `[effective_from, effective_to)` 交集，检出重叠即拒绝激活并落冲突表 | `src/flower_cold_recall/vase_life_embargo/embargo_registry.py:110` | `tests/test_vase_life_embargo.py::TestVaseLifeEmbargo::test_overlapping_embargo_version_window_detected_and_blocked` |
| 极端得分数值溢出稳定性 | 多路融合后验或极端对数几率达 `±500`；直觉处理易导致：直接 `math.exp(x)` 抛出溢出或得 `0/0` NaN | 减去局部最大值再做指数归约的 `stable_logsumexp` 与 `stable_softmax`，对齐高精度参考基线 | `src/flower_cold_recall/hybrid_flower_fusion/rank_calibrator.py:18` | `tests/test_hybrid_flower_fusion.py::TestHybridFlowerFusion::test_extreme_logits_logsumexp_softmax_stability` |
| 时序防穿越与折外隔离 (语料或历史复购表中混入 `harvest_ts >= query_ts` 或未来订单) | 全量拟合 IDF 与复购权值导致未来信息穿越污染历史查询分 | 严格按 `record_ts < query_ts` 裁剪候选批次与订单并在历史窗口内拟合统计量 | `src/flower_cold_recall/floral_query_matcher/channel_retriever.py:44` | `tests/test_floral_query_matcher.py::TestFloralQueryMatcher::test_future_harvest_and_order_leakage_isolation` |
| 空集与零正样本安全评测 | 恶劣天气停航或超大订单导致可履约候选归零或相关集为空；直觉处理易导致：直接算 Precision/Recall/F1/NDCG 抛出除零异常或报虚假 `1.0` | 显式区分 `ZERO_DELIVERABLE`、`EMPTY_GROUND_TRUTH`、`EMPTY_RECALL_POOL` 状态码与零安全指标 | `src/flower_cold_recall/packing_quota_filter/quota_evaluator.py:167` | `tests/test_packing_quota_filter.py::TestPackingQuotaFilter::test_zero_deliverable_and_empty_ground_truth_safe_metrics` |
| 多路异构分数融合与位置纠偏 | BM25、余弦与复购量纲差异大，且尾部优质花材历史曝光偏低；直觉处理易导致：原始分直接相加被高量纲路垄断，且尾部优质品种难以翻身 | 采用中位秩分位数校准 + RRF 秩融合（单路放大 1000 倍排序不变）叠加 IPS 逆倾向位置纠偏 | `src/flower_cold_recall/hybrid_flower_fusion/rank_calibrator.py:92` | `tests/test_hybrid_flower_fusion.py::TestHybridFlowerFusion::test_channel_constant_scaling_invariance_rrf_and_quantile` |
| 版本与参数变更缓存自动失效 | 上游禁售表、停航规则或融合超参更新后复用陈旧召回缓存；直觉处理易导致：已禁售/已停航花材继续留在缓存推荐单中且无法发现计算图成环 | 组合代码版本+查询+策略+禁售指纹+航线指纹+配额摘要作缓存键，变更即失效重算并校验阶段 DAG 无环 | `src/flower_cold_recall/bouquet_recall_ranker/fulfillment_ranker.py:80` | `tests/test_bouquet_recall_ranker.py::TestBouquetRecallRanker::test_cache_invalidation_on_embargo_and_route_fingerprint_change` |
| 晚到补录的修订/新一期裁定 | 早市查花发出后补录批次或复购订单才入库；直觉处理易导致：回头核对时旧花单候选与排序被悄悄改写，或新查花始终看不到补录使历史复购分失真 | 以 `ingested_ts` 识别晚到事实：历史窗口内且旧单开放则冻结旧版（SUPERSEDED）并出修订版（带血缘与补录清单）；未来期或已封板则裁定新一期、旧版不动；同事实摘要重跑返回 UNCHANGED 且确定性 run_id 保证台账幂等 | `src/flower_cold_recall/morning_market_sourcing/service.py` | `tests/test_morning_market_sourcing.py` |

## 4. 核心不变式与一致性约束

- 数量守恒不变量：每次重排运行及台账落盘均强制验证 `recalled_count == deliverable_count + dropped_vase_embargo + dropped_flight_suspended + dropped_packing_quota`，违背即抛 `ConservationAuditError`。
- 缩放与顺序不变量：将任意单路正向原始分乘以任意常数 `c > 0` 后，融合排序与融合分差值 `< 1e-12`；打乱同航线多条并发规则顺序后，胜出规则与被遮蔽规则清单完全一致。
- 数值精度不变量：`±500` 极端 Logits 下的 `stable_logsumexp` 相对 50 位 `Decimal` 参考基线绝对误差 `< 1e-9`，且 Softmax 概率和满足 `|sum(p) - 1.0| < 1e-9`。
- 跨模块指纹传播不变量：`vase_life_embargo` 发布或撤销版本后自动同步 `flight_route_gate` 绑定指纹，并在下次 `bouquet_recall_ranker` 检索时触发 `MISS_INVALIDATED` 重算与 `floral_drop_ledger` 更新落账。
- 查花版本不可变与补录可复核不变量：任一 `SourcingVersion` 一经写入，除生命周期 `OPEN -> SUPERSEDED/FINALIZED` 外字段不可变；晚到补录只能生成带 `parent_version_id` 的新修订版或被裁定为新一期，绝不原地改写历史候选与排序；同一 `fact_digest` 重跑返回同一版本且台账按确定性 `run_id` 幂等，召回、门控、排序与折损归因共享同一版事实指纹。

## 5. 运行边界与非目标范围

- 不包含实时民航 ADS-B 航班动态抓取、冷库温湿度传感器 IoT 硬件接入或外部支付网关集成。
