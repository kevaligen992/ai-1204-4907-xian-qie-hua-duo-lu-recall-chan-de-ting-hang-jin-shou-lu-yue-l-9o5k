> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# flower_cold_recall · 鲜切花多路召回与产地停航禁售履约联动

面向鲜切花寻源场景的纯 Python 3.11 标准库后端服务，将花店多路召回（品种倒排 BM25、花期语义向量、历史复购协同）与产地冷链航空停航仲裁、采后瓶插期衰败禁售版本管理、冷链装箱运力配额校验以及折损归因台账联动运行，并在其上提供早市查花的不可变版本管理与晚到补录修订/新一期仲裁。

## 核心能力与架构

系统按业务边界拆分为 8 个物理独立子包，模块依赖严格保持有向无环（DAG），仅通过各自 `contracts.py`、`service.py` 与 `__init__.py` 公开门面衔接：

1. `floral_query_matcher`：花材品种/颜色/等级多路召回，严格按 `harvest_ts < query_ts` 与 `order_ts < query_ts` 拟合历史统计量，杜绝未来批次与未来订单穿越。
2. `hybrid_flower_fusion`：多路异构分数经验分位数校准与 RRF 秩融合（单路原始分放大任意正倍数排序完全不变），结合极值平移 LogSumExp/Softmax 稳定计算后验概率。
3. `flight_route_gate`：产地冷链航空干线停航/延误限箱/包机规则 SQLite WAL 持久化存储，执行显式优先级裁决与严格半开时段 `[effective_from, effective_to)` 归属校验。
4. `vase_life_embargo`：采后瓶插期衰败禁售表 SQLite WAL 版本发布，拦截同一批次生效时间窗重叠草稿，并在活跃禁售集合变化时轮换上游指纹并通知下游。
5. `packing_quota_filter`：冷链装箱数量、冷藏货重与单批可售支数配额校验，以及空命中/零可履约候选下的安全退化评估指标计算。
6. `bouquet_recall_ranker`：按 `禁售 -> 停航 -> 配额` 依次门控可履约候选，执行 IPS 曝光位置纠偏重排，并基于上游禁售/航线/策略指纹自动失效陈旧缓存。
7. `floral_drop_ledger`：跨模块召回折损归因台账 SQLite WAL 持久化、精确守恒校验（`recalled == deliverable + dropped_vase_embargo + dropped_flight_suspended + dropped_packing_quota`）与原子 JSON 导出。
8. `morning_market_sourcing`：早市查花版本编排层（M8）。以 `ingested_ts` 识别晚到补录，将每次查花冻结为带血缘的不可变版本；历史窗口内补录且旧单开放时出**旧单修订**（旧版冻结为 `SUPERSEDED`），未来期补录或已封板（`FINALIZED`）时裁定为**新一期结果**；同一事实摘要重跑返回 `UNCHANGED`，确定性 `run_id` 保证花单与台账不新增重复记录，且召回、门控、排序与折损归因绑定同一版事实指纹。

## 目录结构

- `configs/floral_recall_policy.json`：多路权重、RRF 参数、IPS 纠偏与履约配额默认策略
- `sample_data/`：花材批次元数据与历史复购、花店寻源查询、航线停航规则、瓶插衰败禁售批次、退化与对抗测试场景
- `src/flower_cold_recall/`：核心 SQLite WAL 基础层、8 个业务子包、`cli.py` 与 `api.py`
- `tests/`：8 个模块独立 `unittest` 套件 + 1 个全链路端到端集成测试套件
- `docs/SPEC.md`：数据结构契约、数学公式、容限与状态码规格（含 M8 晚到补录仲裁状态机）
- `docs/ARCHITECTURE.md`：子系统边界、关键工程约束与回归测试索引。

## 快速运行（零第三方依赖 · Python 3.11+）

### 1. 运行全量单元测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 2. 运行 CLI 演示与对抗验证

```bash
# 正常花店寻源全链路演示（输出结构化 JSON 并导出守恒台账）
PYTHONPATH=src python3 -m flower_cold_recall.cli demo

# 退化与边界场景演示（1000x 缩放不变、±400 Logits 稳定、防未来穿越、禁售重叠拦截、零可履约退化、指纹缓存失效）
PYTHONPATH=src python3 -m flower_cold_recall.cli degraded

# 单条寻源查询、禁售版本查询与台账核验
PYTHONPATH=src python3 -m flower_cold_recall.cli embargo
PYTHONPATH=src python3 -m flower_cold_recall.cli recall --dest-hub SHA --stems 400 --as-of 2026-12-04T08:30:00Z
PYTHONPATH=src python3 -m flower_cold_recall.cli ledger

# 版本化早市查花（晚到补录自动仲裁为旧单修订/新一期；同版重跑幂等）。--now 指定查花发出时刻用于补录识别
PYTHONPATH=src python3 -m flower_cold_recall.cli sourcing --query-id Q-SH-001 --as-of 2026-12-04T08:30:00Z --now 2026-12-04T09:00:00Z
# 封板查花订单，封板后任何补录都只能形成新一期结果
PYTHONPATH=src python3 -m flower_cold_recall.cli sourcing --query-id Q-SH-001 --finalize
```

### 3. 启动标准库 HTTP JSON 服务

```bash
PYTHONPATH=src FCR_PORT=8000 python3 -m flower_cold_recall.api
```

主要接口：

- `GET /healthz`：健康检查、SQLite WAL 模式与当前禁售/航线指纹
- `GET /routes`：接口路由清单
- `POST /api/recall/match`：多路历史时点召回
- `POST /api/fusion/calibrate`：多路分位数 + RRF 融合或 LogSumExp 稳定性校验
- `GET /api/routes/suspensions`、`POST /api/routes/evaluate`：航线规则查询与时点裁决
- `GET /api/embargo/versions`、`POST /api/embargo/publish`：瓶插期禁售版本查询与发布
- `POST /api/packing/filter`：冷链装箱配额校验与零安全指标计算
- `POST /api/bouquet/rank`：可履约鲜花重排并写入折损台账
- `GET /api/ledger/summary`、`POST /api/ledger/export`：守恒台账汇总与原子 JSON 导出
- `POST /api/sourcing/run`：M8 版本化早市查花，返回裁定（`INITIAL/UNCHANGED/REVISION_OLD_ORDER/NEW_PERIOD`）、版本血缘与补录清单
- `POST /api/sourcing/lineage`：查询某查花订单的全部不可变版本（含冻结的 SUPERSEDED 历史版）
- `POST /api/sourcing/finalize`：封板开放中的查花订单，封板后补录只能形成新一期结果

### 4. Docker Compose 部署

```bash
docker compose up -d --build
curl -s http://127.0.0.1:18207/healthz
docker compose down --remove-orphans
```
