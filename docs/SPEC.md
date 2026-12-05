# 接口与算法契约规格 · flower_cold_recall

## 1. 模块边界与依赖图（DAG）

所有模块仅允许通过 `contracts.py`、`service.py` 或 `__init__.py` 跨模块交互：

```text
core.coldchain_db
 ├── vase_life_embargo (M4) ──[fingerprint]──> flight_route_gate (M3)
 ├── floral_query_matcher (M1) ─────────────> hybrid_flower_fusion (M2)
 ├── packing_quota_filter (M5) ─────────────────────────┐
 └── M2 + M3 + M4 + M5 ────> bouquet_recall_ranker (M6) ┼──> floral_drop_ledger (M7)
                                                            │
 morning_market_sourcing (M8) ──编排 M1..M7，并只读其公开门面（DAG 叶节点，不被任何模块反向依赖）
```

> M8 `morning_market_sourcing` 是版本编排层：自身不实现召回/门控算法，仅通过 M1-M7 的 `service.py`
> 门面调用，并把一次查花的召回事实与门控指纹冻结为不可变 `SourcingVersion`，因此依赖方向保持无环。

## 2. 核心数学定义与容限

### 2.1 时点过滤与三路召回（M1）

- 严格时点过滤：仅保留 `parse_iso_utc_epoch(harvest_ts) < parse_iso_utc_epoch(query_ts)` 的批次与 `order_ts < query_ts` 的历史订单，确保历史查询的 IDF 词典与复购权重不受任何未来时刻写入影响。
- BM25 通道：对品种名、编号、颜色、等级及标签分词并构建中文双字 bigram，`IDF(t) = ln(1 + (N - df + 0.5) / (df + 0.5))`。
- 语义花期通道：归一化余弦相似度叠加受限花期裕度修正 `clip(0.12 * (base_vase_hours - min_vase_hours) / max(24, min_vase_hours), -0.25, 0.25)`。
- 复购协同通道：按半衰期 `half_life_days` 指数衰减 `exp(-ln(2) * age / half_life) * ln(1 + stems)`，区分本店直采与全局热度。

### 2.2 经验分位数校准、RRF 秩融合与稳定 LogSumExp（M2）

- 中位秩经验分位数：对同通道按 `(-raw_score, lot_id)` 排序，相同原始分共享平均零基秩 `r_avg`，`q = 1.0 - r_avg / (n - 1)`（单元素时 `q = 1.0`）。因仅依赖偏序秩，对任意常数 `c > 0` 缩放单路分数保持 `|delta| < 1e-12` 严格不变。
- 加权 RRF 与融合分：
  - `RRF(d) = sum_c w_c / (rrf_k + rank_c(d))`
  - `norm_rrf(d) = RRF(d) * (rrf_k + 1.0)`
  - `blended(d) = rrf_blend * norm_rrf(d) + quantile_blend * sum_c (w_c * q_c(d))`
- 极值平移 LogSumExp 与 Softmax：
  - `m = max_i(x_i / tau)`
  - `LSE(x; tau) = m + ln(sum_i exp(x_i / tau - m))`（差值 `<= -745` 时下溢安全截断为 `0.0`）
  - 相对 50 位 `Decimal` 参考实现绝对误差容限 `< 1e-9`。

### 2.3 半开时段归属与显式优先级裁决（M3 / M4）

- 所有时间戳统一归一化至 UTC 纪元秒（兼容 `Z` 与 `+08:00` 偏移）。
- 生效窗口均定义为半开区间 `[effective_from, effective_to)`，满足 `from_epoch <= ts_epoch < to_epoch`。
- M3 航线规则并发冲突按 `(priority DESC, severity DESC, rule_id ASC)` 仲裁，其中动作严重度 `SUSPEND=30 > DELAY_CAP=20 > ALLOW_CHARTER=10`。
- M4 禁售表在发布新版本前检查同 `lot_id` 活跃记录交集 `max(s1, s2) < min(e1, e2)`；若存在交集则拒绝激活并返回 `OVERLAP_CONFLICT` 及重叠起止时间，同时持久化至 `vase_embargo_conflicts`。

### 2.4 IPS 位置纠偏与指纹缓存失效（M6）

- 曝光倾向度：`propensity = max(propensity_floor, min(1.0, 1.0 / (exposure_rank ** ips_eta)))`
- 纠偏增益：`ips_boost = min(max_boost_ratio, 1.0 + debias_weight * (historical_ctr / propensity))`
- 最终可履约分：`final_score = blended_fusion_score * ips_boost * delay_factor`
- 缓存键：`SHA256(code_version, query_digest, policy_fingerprint, embargo_fingerprint, route_fingerprint, quota_fingerprint)[:24]`。任一上游版本表或超参变动即判定 `MISS_INVALIDATED` 并标明精确失效原因。

### 2.5 早市查花版本与晚到补录仲裁（M8）

- 事实录入时刻：花材批次与复购订单均带 `ingested_ts`（缺省回退为事件时刻 `harvest_ts/order_ts`）。晚到补录定义为 `ingested_ts > 上一版查花 run_ts`。
- 版本血缘键：`lineage_key = SHA256(query_id, florist_id, query_ts, dest_hub)[:20]`，同一查花订单的全部修订共用一条血缘，按 `revision_seq` 单调递增。
- 事实摘要：
  - `recall_fact_digest = SHA256(规范化 query + 全量 lots(含 ingested_ts) + 全量 orders)[:20]`
  - `gate_fact_digest = SHA256(embargo_fingerprint, route_fingerprint, quota_fingerprint, policy_fingerprint)[:20]`
  - `fact_digest = SHA256(recall_fact_digest, gate_fact_digest)[:20]`
- 仲裁状态机（系统裁定，不依赖调用方）：
  | 条件 | 裁定 | 旧版本 | 新版本 |
  |---|---|---|---|
  | 血缘内无任何版本 | `INITIAL` | — | 建立 `revision_seq=1`、`OPEN` |
  | `fact_digest` 与头部版本相同 | `UNCHANGED` | 原样返回，不写台账 | 不创建 |
  | 存在晚到且 `event_ts < query_ts` 的历史补录，或门控指纹变化，且头部为 `OPEN` | `REVISION_OLD_ORDER` | 冻结为 `SUPERSEDED`（行不可变） | `revision_seq+1`，`parent_version_id` 指向旧版，附补录清单 |
  | 晚到补录 `event_ts >= query_ts`（未来期），或头部已 `FINALIZED` | `NEW_PERIOD` | 保持冻结不改写 | 不创建；事实仅由后续新查花消费 |
- 不可变性与幂等：除 `OPEN -> SUPERSEDED/FINALIZED` 生命周期迁移外，版本字段永不更新；台账采用确定性 `run_id = SRUN-<lineage_key>-R<seq>`，同版重跑命中 M7 的 `run_id` upsert，花单与折损明细不产生重复行。
- 单版事实一致性：一个 `SourcingVersion` 内召回池、禁售/航线/配额/策略门控、IPS 排序结果与折损归因全部派生自同一版 `recall_fact_digest + gate_fact_digest`，并在 `ranked_snapshot` 内回存 M6 指纹，复核时可逐字段对账。

## 3. 退化状态码与守恒契约（M5 / M7）

| 状态码 | 触发条件 | 指标行为 |
|---|---|---|
| `OK` | 存在可履约候选且相关基准集非空 | 返回精确 `precision@k / recall@k / f1@k / ndcg@k` |
| `ZERO_DELIVERABLE` | 上游有召回但经门控后可履约数为 `0` | 指标安全返回 `0.0` 且 `empty_query_flag=true`，无除零异常 |
| `EMPTY_GROUND_TRUTH` | 基准相关集为空 | 指标置为 `null` 并标明未定义，避免虚假高分 |
| `EMPTY_RECALL_POOL` | 上游召回候选数为 `0` | 指标置为 `null` 并标明空召回池 |

M7 `floral_drop_ledger` 落盘与原子 JSON 导出前强制校验：

```text
recalled_count == deliverable_count
                + dropped_vase_embargo
                + dropped_flight_suspended
                + dropped_packing_quota
```
